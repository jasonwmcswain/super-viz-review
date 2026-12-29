"""CLI entry point and hybrid foreground/detached-worker orchestrator for vizreview."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from vizreview import __version__
from vizreview.errors import (
    EXIT_OK,
    EXIT_PENDING_STRICT,
    EXIT_RUNTIME,
    EXIT_VALIDATION,
    PayloadInputError,
    SchemaValidationError,
    VizReviewError,
    WorkerStartupError,
)
from vizreview.storage import (
    feedback_path_for,
    find_prev_round,
    is_pid_alive,
    read_json_strict,
    read_runtime_state,
    reap_stale_runtimes,
    runtime_log_path,
    scan_sessions,
)

if TYPE_CHECKING:
    import argparse

    from vizreview.types import RuntimeState, ServerMode

WORKER_START_TIMEOUT_S = 3.0
READY_POLL_INTERVAL_S = 0.005
FEEDBACK_POLL_INTERVAL_S = 0.1


def _print_json(data: Any) -> None:
    sys.stdout.write(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
    sys.stdout.flush()


def _http_call(
    port: int,
    method: str,
    path: str,
    *,
    token: str | None = None,
    timeout: float = 1.0,
) -> tuple[int, dict[str, Any]] | None:
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        headers: dict[str, str] = {"Host": f"127.0.0.1:{port}"}
        if token is not None:
            headers["X-VizReview-Token"] = token
        body = b"{}" if method == "POST" else None
        if body is not None:
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(body))
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        data = json.loads(raw.decode("utf-8")) if raw else {}
        return resp.status, data if isinstance(data, dict) else {}
    except Exception:
        return None
    finally:
        conn.close()


def _check_live_worker(state: RuntimeState, expected_mode: ServerMode) -> bool:
    if state.mode != expected_mode:
        return False
    if not is_pid_alive(state.pid):
        return False
    res = _http_call(state.port, "GET", "/api/health", timeout=0.5)
    if res is None:
        return False
    status, data = res
    return status == 200 and data.get("pid") == state.pid


def _spawn_worker(
    payload_path: Path,
    *,
    prev_path: Path | None,
    mode: ServerMode,
    idle_ttl: float,
    detached: bool,
    notify: bool,
    clipboard: bool,
) -> RuntimeState:
    import subprocess

    resolved = payload_path.resolve()
    cmd = [
        sys.executable,
        "-c",
        "from vizreview.cli import main; raise SystemExit(main())",
        "_serve",
        "--payload",
        str(resolved),
        "--display-payload",
        str(payload_path),
        "--mode",
        mode,
        "--idle-ttl",
        str(idle_ttl),
        "--parent-pid",
        str(os.getpid()),
        "--prevalidated",
    ]
    if prev_path is not None:
        cmd.extend(["--prev", str(prev_path.resolve())])
    if detached:
        cmd.append("--detached")
    if not notify:
        cmd.append("--no-notify")
    if not clipboard:
        cmd.append("--no-clipboard")

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )

    deadline = time.monotonic() + WORKER_START_TIMEOUT_S
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise WorkerStartupError(
                f"Background worker exited unexpectedly with code {proc.returncode}"
            )
        state = read_runtime_state(resolved)
        if state is not None and state.pid == proc.pid and _check_live_worker(state, mode):
            return state
        time.sleep(READY_POLL_INTERVAL_S)

    raise WorkerStartupError("Timed out waiting for background vizreview worker to start")


def _load_and_validate_payload(payload_path: Path, prev_arg: str | None) -> tuple[Path | None, str]:
    from vizreview.schema import validate_payload

    data = read_json_strict(payload_path)
    prev_path: Path | None = None
    if prev_arg is not None:
        prev_path = Path(prev_arg)
    else:
        auto_prev, _ = find_prev_round(payload_path)
        prev_path = auto_prev

    prev_data: dict[str, Any] | None = None
    if prev_path is not None:
        raw_prev = read_json_strict(prev_path)
        if not isinstance(raw_prev, dict):
            raise PayloadInputError(f"Previous payload '{prev_path}' must be a JSON object")
        prev_data = raw_prev

    parsed = validate_payload(data, prev_payload=prev_data)
    return prev_path, parsed.stage


def _cmd_validate(args: argparse.Namespace) -> int:
    payload_path = Path(args.payload)
    try:
        _, stage = _load_and_validate_payload(payload_path, args.prev)
    except SchemaValidationError as exc:
        _print_json(
            {
                "valid": False,
                "payload_path": str(payload_path),
                "errors": exc.to_list(),
            }
        )
        return EXIT_VALIDATION
    except PayloadInputError as exc:
        _print_json(
            {
                "valid": False,
                "payload_path": str(payload_path),
                "errors": [{"path": "$", "code": "input_error", "message": str(exc)}],
            }
        )
        return EXIT_VALIDATION

    _print_json({"valid": True, "payload_path": str(payload_path), "stage": stage})
    return EXIT_OK


def _cmd_open(args: argparse.Namespace) -> int:
    reap_stale_runtimes()
    payload_path = Path(args.payload)
    fb_path = feedback_path_for(payload_path)

    if fb_path.is_file():
        print(
            f"Feedback already exists at '{fb_path}'. "
            "Rounds are immutable; use `vizreview view` to inspect or create the next round.",
            file=sys.stderr,
        )
        return EXIT_VALIDATION

    prev_path, _ = _load_and_validate_payload(payload_path, args.prev)

    timeout_s = float(args.timeout)
    idle_ttl = float(args.idle_ttl)
    if timeout_s < 0 or idle_ttl <= 0:
        print("--timeout must be >= 0 and --idle-ttl must be > 0", file=sys.stderr)
        return EXIT_VALIDATION

    resolved = payload_path.resolve()
    existing = read_runtime_state(resolved)
    if existing is not None and _check_live_worker(existing, "live"):
        state = existing
        _http_call(state.port, "POST", "/api/heartbeat", token=state.token, timeout=0.5)
        refreshed = read_runtime_state(resolved)
        if refreshed is not None:
            state = refreshed
    else:
        if existing is not None and _check_live_worker(existing, "view"):
            import contextlib
            import signal

            with contextlib.suppress(OSError):
                os.kill(existing.pid, signal.SIGTERM)
            wait_end = time.monotonic() + 0.5
            while time.monotonic() < wait_end and is_pid_alive(existing.pid):
                time.sleep(0.01)
        state = _spawn_worker(
            payload_path,
            prev_path=prev_path,
            mode="live",
            idle_ttl=idle_ttl,
            detached=(timeout_s == 0),
            notify=not args.no_notify,
            clipboard=not args.no_clipboard,
        )

    if not args.no_open:
        from vizreview.platform_hooks import open_browser

        open_browser(state.url, log_path=runtime_log_path(resolved))

    def _emit_submitted() -> int:
        feedback = read_json_strict(fb_path)
        _print_json(
            {
                "status": "submitted",
                "payload_path": str(payload_path),
                "feedback_path": str(fb_path),
                "feedback": feedback,
            }
        )
        return EXIT_OK

    if timeout_s > 0:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if fb_path.is_file():
                return _emit_submitted()
            if not is_pid_alive(state.pid):
                if fb_path.is_file():
                    return _emit_submitted()
                raise WorkerStartupError("Review worker exited before feedback was submitted")
            time.sleep(min(FEEDBACK_POLL_INTERVAL_S, max(0.0, deadline - time.monotonic())))

    if fb_path.is_file():
        return _emit_submitted()

    # Timeout elapsed (or --timeout 0): ensure worker knows it is detached
    detach_res = _http_call(state.port, "POST", "/api/detach", token=state.token, timeout=0.5)
    if (detach_res is not None and detach_res[1].get("status") == "submitted") or fb_path.is_file():
        return _emit_submitted()

    latest = read_runtime_state(resolved) or state
    _print_json(
        {
            "status": "pending",
            "url": latest.url,
            "payload_path": str(payload_path),
            "feedback_path": str(fb_path),
            "expires_at": latest.expires_at,
            "resume_instruction": (
                "Wait for the user to submit in the browser, then read feedback_path."
            ),
        }
    )
    return EXIT_PENDING_STRICT if args.strict_exit else EXIT_OK


def _cmd_view(args: argparse.Namespace) -> int:
    reap_stale_runtimes()
    payload_path = Path(args.payload)
    fb_path = feedback_path_for(payload_path)
    prev_path, _ = _load_and_validate_payload(payload_path, args.prev)

    idle_ttl = float(args.idle_ttl)
    if idle_ttl <= 0:
        print("--idle-ttl must be > 0", file=sys.stderr)
        return EXIT_VALIDATION

    resolved = payload_path.resolve()
    existing = read_runtime_state(resolved)
    if existing is not None and _check_live_worker(existing, "view"):
        state = existing
        _http_call(state.port, "POST", "/api/heartbeat", token=state.token, timeout=0.5)
        refreshed = read_runtime_state(resolved)
        if refreshed is not None:
            state = refreshed
    else:
        state = _spawn_worker(
            payload_path,
            prev_path=prev_path,
            mode="view",
            idle_ttl=idle_ttl,
            detached=True,
            notify=False,
            clipboard=False,
        )

    if not args.no_open:
        from vizreview.platform_hooks import open_browser

        open_browser(state.url, log_path=runtime_log_path(resolved))

    _print_json(
        {
            "status": "viewing",
            "url": state.url,
            "payload_path": str(payload_path),
            "feedback_path": str(fb_path) if fb_path.is_file() else None,
            "expires_at": state.expires_at,
        }
    )
    return EXIT_OK


def _cmd_status(args: argparse.Namespace) -> int:
    reap_stale_runtimes()
    payload_path = Path(args.payload)
    if not payload_path.is_file():
        print(f"Payload file not found: {payload_path}", file=sys.stderr)
        return EXIT_VALIDATION

    fb_path = feedback_path_for(payload_path)
    if fb_path.is_file():
        feedback = read_json_strict(fb_path)
        _print_json(
            {
                "status": "submitted",
                "payload_path": str(payload_path),
                "feedback_path": str(fb_path),
                "feedback": feedback,
            }
        )
        return EXIT_OK

    resolved = payload_path.resolve()
    rt = read_runtime_state(resolved)
    if rt is not None and (_check_live_worker(rt, "live") or _check_live_worker(rt, "view")):
        _print_json(
            {
                "status": "pending",
                "mode": rt.mode,
                "url": rt.url,
                "pid": rt.pid,
                "payload_path": str(payload_path),
                "feedback_path": str(fb_path),
                "expires_at": rt.expires_at,
            }
        )
        return EXIT_OK

    _print_json(
        {
            "status": "not_started",
            "payload_path": str(payload_path),
            "feedback_path": str(fb_path),
        }
    )
    return EXIT_OK


def _cmd_ls(args: argparse.Namespace) -> int:
    reap_stale_runtimes()
    reviews_dir = Path(args.path)
    sessions = scan_sessions(reviews_dir)
    if args.format == "table":
        if not sessions:
            print("No review sessions found.")
            return EXIT_OK
        headers = ("SESSION", "ROUND", "STAGE", "STATUS", "TITLE")
        rows = [(s.review_id, f"r{s.latest_round}", s.stage, s.status, s.title) for s in sessions]
        widths = [max(len(headers[i]), *(len(r[i]) for r in rows)) for i in range(len(headers))]
        fmt = "  ".join(f"{{:<{w}}}" for w in widths)
        print(fmt.format(*headers))
        print("  ".join("-" * w for w in widths))
        for row in rows:
            print(fmt.format(*row))
        return EXIT_OK

    _print_json([s.to_dict() for s in sessions])
    return EXIT_OK


def _fast_serve(raw_args: list[str]) -> int:
    """Fast-path parser for internal `_serve` command (avoids argparse import latency)."""
    from vizreview.server import ServerConfig, run_worker

    payload: str | None = None
    display_payload: str | None = None
    prev: str | None = None
    mode: ServerMode = "live"
    idle_ttl = 1800.0
    parent_pid: int | None = None
    detached = False
    notify = True
    clipboard = True
    prevalidated = False

    i = 0
    n = len(raw_args)
    while i < n:
        flag = raw_args[i]
        if flag == "--payload" and i + 1 < n:
            payload = raw_args[i + 1]
            i += 2
        elif flag == "--display-payload" and i + 1 < n:
            display_payload = raw_args[i + 1]
            i += 2
        elif flag == "--prev" and i + 1 < n:
            prev = raw_args[i + 1]
            i += 2
        elif flag == "--mode" and i + 1 < n:
            val = raw_args[i + 1]
            if val not in ("live", "view"):
                return EXIT_VALIDATION
            mode = cast("ServerMode", val)
            i += 2
        elif flag == "--idle-ttl" and i + 1 < n:
            idle_ttl = float(raw_args[i + 1])
            i += 2
        elif flag == "--parent-pid" and i + 1 < n:
            parent_pid = int(raw_args[i + 1])
            i += 2
        elif flag == "--detached":
            detached = True
            i += 1
        elif flag == "--no-notify":
            notify = False
            i += 1
        elif flag == "--no-clipboard":
            clipboard = False
            i += 1
        elif flag == "--prevalidated":
            prevalidated = True
            i += 1
        else:
            return EXIT_VALIDATION

    if payload is None:
        return EXIT_VALIDATION

    cfg = ServerConfig(
        payload_path=Path(payload),
        display_payload_path=Path(display_payload) if display_payload else None,
        prev_payload_path=Path(prev) if prev else None,
        mode=mode,
        idle_ttl=idle_ttl,
        parent_pid=parent_pid,
        detached=detached,
        notify=notify,
        clipboard=clipboard,
        prevalidated=prevalidated,
    )
    return run_worker(cfg)


def build_parser() -> argparse.ArgumentParser:
    import argparse

    parser = argparse.ArgumentParser(
        prog="vizreview",
        description="Zero-dependency ephemeral CLI for interactive visual agent reviews.",
    )
    parser.add_argument(
        "--version",
        action="store_true",
        help="Print vizreview version and exit",
    )

    sub = parser.add_subparsers(dest="command")

    p_open = sub.add_parser("open", help="Open a review payload in the browser and wait")
    p_open.add_argument("payload", help="Path to r<N>.payload.json")
    p_open.add_argument("--timeout", type=float, default=180.0, help="Blocking timeout in seconds")
    p_open.add_argument(
        "--idle-ttl", type=float, default=1800.0, help="Detached server idle TTL in seconds"
    )
    p_open.add_argument("--prev", default=None, help="Explicit previous round payload path")
    p_open.add_argument("--no-open", action="store_true", help="Do not launch browser")
    p_open.add_argument(
        "--no-notify", action="store_true", help="Disable desktop notification on async submit"
    )
    p_open.add_argument(
        "--no-clipboard", action="store_true", help="Disable clipboard copy on async submit"
    )
    p_open.add_argument(
        "--strict-exit",
        action="store_true",
        help="Exit 2 instead of 0 when pending timeout is reached",
    )

    p_val = sub.add_parser("validate", help="Validate a payload JSON file against v1 schema")
    p_val.add_argument("payload", help="Path to payload JSON file")
    p_val.add_argument("--prev", default=None, help="Optional previous round payload path")

    p_status = sub.add_parser("status", help="Check review feedback or active server status")
    p_status.add_argument("payload", help="Path to payload JSON file")

    p_view = sub.add_parser("view", help="Open a review in read-only mode")
    p_view.add_argument("payload", help="Path to payload JSON file")
    p_view.add_argument("--prev", default=None, help="Optional previous round payload path")
    p_view.add_argument(
        "--idle-ttl", type=float, default=1800.0, help="Viewer server idle TTL in seconds"
    )
    p_view.add_argument("--no-open", action="store_true", help="Do not launch browser")

    p_ls = sub.add_parser("ls", help="List review sessions in docs/reviews")
    p_ls.add_argument("path", nargs="?", default="docs/reviews", help="Reviews root directory")
    p_ls.add_argument("--format", choices=("json", "table"), default="json", help="Output format")

    p_serve = sub.add_parser("_serve", help=argparse.SUPPRESS)
    p_serve.add_argument("--payload", required=True)
    p_serve.add_argument("--display-payload", default=None)
    p_serve.add_argument("--prev", default=None)
    p_serve.add_argument("--mode", choices=("live", "view"), default="live")
    p_serve.add_argument("--idle-ttl", type=float, default=1800.0)
    p_serve.add_argument("--parent-pid", type=int, default=None)
    p_serve.add_argument("--detached", action="store_true")
    p_serve.add_argument("--no-notify", action="store_true")
    p_serve.add_argument("--no-clipboard", action="store_true")
    p_serve.add_argument("--prevalidated", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    raw_argv = sys.argv[1:] if argv is None else argv
    if raw_argv and raw_argv[0] == "_serve":
        try:
            return _fast_serve(raw_argv[1:])
        except VizReviewError as exc:
            print(str(exc), file=sys.stderr)
            return exc.exit_code
        except Exception as exc:
            print(f"Unexpected error: {exc}", file=sys.stderr)
            return EXIT_RUNTIME

    parser = build_parser()
    try:
        args = parser.parse_args(raw_argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else EXIT_VALIDATION
        return EXIT_OK if code == 0 else EXIT_VALIDATION

    if args.version:
        print(f"vizreview {__version__}")
        return EXIT_OK

    if not args.command:
        parser.print_help(sys.stderr)
        return EXIT_VALIDATION

    try:
        if args.command == "validate":
            return _cmd_validate(args)
        if args.command == "open":
            return _cmd_open(args)
        if args.command == "view":
            return _cmd_view(args)
        if args.command == "status":
            return _cmd_status(args)
        if args.command == "ls":
            return _cmd_ls(args)
    except VizReviewError as exc:
        print(str(exc), file=sys.stderr)
        return exc.exit_code
    except Exception as exc:
        print(f"Unexpected error: {exc}", file=sys.stderr)
        return EXIT_RUNTIME

    return EXIT_VALIDATION


if __name__ == "__main__":
    raise SystemExit(main())
