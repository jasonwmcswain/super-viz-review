"""Localhost ThreadingHTTPServer worker with CSP/CSRF guards, atomic submit, and idle TTL."""

from __future__ import annotations

import hmac
import json
import os
import secrets
import signal
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlparse

from vizreview.errors import (
    PayloadInputError,
    SchemaValidationError,
    StorageError,
    parse_strict_json,
)
from vizreview.storage import (
    feedback_path_for,
    find_prev_round,
    is_pid_alive,
    load_session_meta,
    read_json_strict,
    remove_runtime_state,
    runtime_log_path,
    write_json_atomic,
    write_runtime_dict,
)

if TYPE_CHECKING:
    from vizreview.types import ServerMode

MAX_BODY_BYTES = 2 * 1024 * 1024
MERMAID_SCRIPT_URL = "https://cdn.jsdelivr.net/npm/mermaid@11.4.1/dist/mermaid.min.js"
AUTH_COOKIE_NAME = "vizreview_auth"


def _utc_iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class ServerConfig:
    __slots__ = (
        "clipboard",
        "detached",
        "display_payload_path",
        "idle_ttl",
        "mode",
        "notify",
        "parent_pid",
        "payload_path",
        "prev_payload_path",
        "prevalidated",
        "shutdown_delay",
        "watchdog_interval",
    )

    def __init__(
        self,
        payload_path: Path,
        *,
        display_payload_path: Path | None = None,
        prev_payload_path: Path | None = None,
        mode: ServerMode = "live",
        idle_ttl: float = 1800.0,
        parent_pid: int | None = None,
        detached: bool = False,
        notify: bool = True,
        clipboard: bool = True,
        shutdown_delay: float = 0.4,
        watchdog_interval: float = 1.0,
        prevalidated: bool = False,
    ) -> None:
        self.payload_path = payload_path
        self.display_payload_path = display_payload_path
        self.prev_payload_path = prev_payload_path
        self.mode = mode
        self.idle_ttl = idle_ttl
        self.parent_pid = parent_pid
        self.detached = detached
        self.notify = notify
        self.clipboard = clipboard
        self.shutdown_delay = shutdown_delay
        self.watchdog_interval = watchdog_interval
        self.prevalidated = prevalidated


def _load_ui_html() -> str:
    local_path = Path(__file__).resolve().parent / "ui" / "index.html"
    if local_path.is_file():
        return local_path.read_text(encoding="utf-8")
    import importlib.resources

    return (
        importlib.resources.files("vizreview.ui").joinpath("index.html").read_text(encoding="utf-8")
    )


class _VizThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, review_server: ReviewServer) -> None:
        self.review_server = review_server
        super().__init__(("127.0.0.1", 0), _ReviewRequestHandler)


class _ReviewRequestHandler(BaseHTTPRequestHandler):
    server: _VizThreadingHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        # Suppress default stderr logging so detached daemon stays silent.
        return

    def _expected_host(self) -> str:
        return f"127.0.0.1:{self.server.review_server.port}"

    def _check_host(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        return host == self._expected_host()

    def _check_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        return origin.strip().lower() == f"http://{self._expected_host()}"

    def _check_csrf_header(self) -> bool:
        provided = self.headers.get("X-VizReview-Token") or ""
        return hmac.compare_digest(provided, self.server.review_server.token)

    def _send_security_headers(self, *, csp: str | None = None) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        if csp is not None:
            self.send_header("Content-Security-Policy", csp)

    def _send_json(self, status: int, data: dict[str, Any]) -> None:
        raw = (json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(raw)

    def _check_auth_cookie(self) -> bool:
        raw_cookie = self.headers.get("Cookie") or ""
        for part in raw_cookie.split(";"):
            name, sep, value = part.strip().partition("=")
            if sep and name == AUTH_COOKIE_NAME:
                return hmac.compare_digest(value.strip(), self.server.review_server.token)
        return False

    def _send_html(
        self,
        status: int,
        html: str,
        *,
        csp: str | None = None,
        set_cookie: str | None = None,
    ) -> None:
        raw = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        if set_cookie is not None:
            self.send_header("Set-Cookie", set_cookie)
        self._send_security_headers(csp=csp)
        self.end_headers()
        self.wfile.write(raw)

    def _read_body(self) -> bytes | None:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return b""
        try:
            length = int(raw_len)
        except ValueError:
            self._send_json(400, {"error": "Invalid Content-Length header"})
            return None
        if length < 0:
            self._send_json(400, {"error": "Negative Content-Length"})
            return None
        if length > MAX_BODY_BYTES:
            self._send_json(413, {"error": "Request body exceeds 2 MB limit"})
            return None
        return self.rfile.read(length)

    def do_GET(self) -> None:
        if not self._check_host():
            self._send_json(403, {"error": "Forbidden host header"})
            return

        rs = self.server.review_server
        parsed = urlparse(self.path)

        if parsed.path == "/api/health":
            self._send_json(200, rs.health_payload())
            return

        if parsed.path == "/":
            qs = parse_qs(parsed.query)
            q_token = qs.get("token", [""])[0]
            token_ok = bool(q_token) and hmac.compare_digest(q_token, rs.token)
            cookie_ok = self._check_auth_cookie()
            if not (token_ok or cookie_ok):
                self._send_json(403, {"error": "Missing or invalid review token"})
                return
            html, csp = rs.rendered_index()
            cookie_hdr = (
                f"{AUTH_COOKIE_NAME}={rs.token}; HttpOnly; SameSite=Strict; Path=/"
                if token_ok
                else None
            )
            self._send_html(200, html, csp=csp, set_cookie=cookie_hdr)
            return

        if parsed.path == "/api/review":
            if not self._check_csrf_header():
                self._send_json(403, {"error": "Invalid or missing X-VizReview-Token"})
                return
            self._send_json(200, rs.review_bundle())
            return

        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        if not self._check_host():
            self._send_json(403, {"error": "Forbidden host header"})
            return
        if not self._check_origin():
            self._send_json(403, {"error": "Forbidden origin header"})
            return
        if not self._check_csrf_header():
            self._send_json(403, {"error": "Invalid or missing X-VizReview-Token"})
            return

        rs = self.server.review_server
        parsed = urlparse(self.path)

        if parsed.path == "/api/heartbeat":
            if self._read_body() is None:
                return
            expires_at = rs.touch_heartbeat()
            self._send_json(200, {"status": "ok", "expires_at": expires_at})
            return

        if parsed.path == "/api/detach":
            if self._read_body() is None:
                return
            status_str = rs.mark_detached()
            self._send_json(200, {"status": status_str})
            return

        if parsed.path == "/api/submit":
            if rs.config.mode != "live":
                self._send_json(403, {"error": "Read-only mode: submission is disabled"})
                return
            body = self._read_body()
            if body is None:
                return
            try:
                raw_text = body.decode("utf-8")
                fb_data = parse_strict_json(raw_text)
            except (UnicodeDecodeError, PayloadInputError) as exc:
                self._send_json(400, {"error": str(exc)})
                return

            try:
                from vizreview.schema import validate_feedback

                validate_feedback(fb_data, payload=rs.payload_data)
            except SchemaValidationError as exc:
                self._send_json(422, {"error": "Validation failed", "errors": exc.to_list()})
                return

            status_code, resp = rs.handle_submit(fb_data)
            self._send_json(status_code, resp)
            return

        self._send_json(404, {"error": "Not found"})


class ReviewServer:
    """Self-contained localhost HTTP server for a single vizreview session round."""

    def __init__(self, config: ServerConfig) -> None:
        self.config = config
        self.payload_path = config.payload_path.resolve()
        self.display_payload_path = config.display_payload_path or config.payload_path
        self.feedback_path = feedback_path_for(self.payload_path)
        self.display_feedback_path = feedback_path_for(self.display_payload_path)
        self.log_path = runtime_log_path(self.payload_path)

        self.payload_data: dict[str, Any] = self._load_dict(self.payload_path)
        self.prev_payload_data: dict[str, Any] | None = None
        self.prev_feedback_data: dict[str, Any] | None = None
        self.existing_feedback_data: dict[str, Any] | None = None
        self.session_meta: dict[str, Any] | None = load_session_meta(self.payload_path)

        prev_p, prev_f = find_prev_round(self.payload_path)
        if config.prev_payload_path is not None:
            prev_p = config.prev_payload_path.resolve()
            candidate_fb = feedback_path_for(prev_p)
            prev_f = candidate_fb if candidate_fb.is_file() else None

        if prev_p is not None:
            self.prev_payload_data = self._load_dict(prev_p)
        if prev_f is not None:
            self.prev_feedback_data = self._load_dict(prev_f)

        if not config.prevalidated:
            from vizreview.schema import validate_payload

            validate_payload(self.payload_data, prev_payload=self.prev_payload_data)

        if self.feedback_path.is_file():
            self.existing_feedback_data = self._load_dict(self.feedback_path)

        self.token = secrets.token_urlsafe(16)
        self.csp_nonce = secrets.token_urlsafe(16)
        self._html_template: str | None = None

        self._lock = threading.Lock()
        self._submit_lock = threading.Lock()
        self._submitted = self.existing_feedback_data is not None
        self._detached = config.detached
        self._shutdown_started = False
        self._stop_event = threading.Event()
        self._hooks_thread: threading.Thread | None = None

        now = datetime.now(UTC)
        self.started_at = _utc_iso(now)
        self._deadline = time.monotonic() + config.idle_ttl
        self.expires_at = _utc_iso(now + timedelta(seconds=config.idle_ttl))

        self._httpd = _VizThreadingHTTPServer(self)
        self.port: int = int(self._httpd.server_address[1])
        self.url = f"http://127.0.0.1:{self.port}/?token={self.token}"

        self._persist_runtime()

    @staticmethod
    def _load_dict(path: Path) -> dict[str, Any]:
        data = read_json_strict(path)
        if not isinstance(data, dict):
            raise PayloadInputError(f"Expected JSON object in '{path}'")
        return data

    def _persist_runtime(self) -> None:
        write_runtime_dict(
            self.payload_path,
            {
                "pid": os.getpid(),
                "port": self.port,
                "token": self.token,
                "url": self.url,
                "payload_path": str(self.payload_path),
                "feedback_path": str(self.feedback_path),
                "mode": self.config.mode,
                "started_at": self.started_at,
                "expires_at": self.expires_at,
                "detached": self._detached,
            },
        )

    def health_payload(self) -> dict[str, Any]:
        with self._lock:
            exp = self.expires_at
        return {
            "pid": os.getpid(),
            "payload_path": str(self.payload_path),
            "mode": self.config.mode,
            "expires_at": exp,
        }

    def rendered_index(self) -> tuple[str, str]:
        with self._lock:
            if self._html_template is None:
                self._html_template = _load_ui_html()
            template = self._html_template
        html = template.replace("__CSP_NONCE__", self.csp_nonce)
        csp = (
            "default-src 'none'; "
            f"script-src 'nonce-{self.csp_nonce}' {MERMAID_SCRIPT_URL}; "
            "style-src 'unsafe-inline'; "
            "img-src 'self' data: blob:; "
            "font-src 'self' data:; "
            "connect-src 'self'; "
            "frame-ancestors 'none'; "
            "base-uri 'none'; "
            "form-action 'none'"
        )
        return html, csp

    def review_bundle(self) -> dict[str, Any]:
        return {
            "mode": self.config.mode,
            "payload": self.payload_data,
            "prev_payload": self.prev_payload_data,
            "prev_feedback": self.prev_feedback_data,
            "existing_feedback": self.existing_feedback_data,
            "session_meta": self.session_meta,
        }

    def touch_heartbeat(self) -> str:
        with self._lock:
            self._deadline = time.monotonic() + self.config.idle_ttl
            self.expires_at = _utc_iso(datetime.now(UTC) + timedelta(seconds=self.config.idle_ttl))
            exp = self.expires_at
            self._persist_runtime()
        return exp

    def mark_detached(self) -> str:
        with self._submit_lock:
            if self._submitted or self.feedback_path.exists():
                return "submitted"
            with self._lock:
                self._detached = True
                self._persist_runtime()
            return "detached"

    def _is_detached_now(self) -> bool:
        with self._lock:
            if self._detached:
                return True
        return bool(self.config.parent_pid is not None and not is_pid_alive(self.config.parent_pid))

    def handle_submit(self, feedback_data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with self._submit_lock:
            if self._submitted or self.feedback_path.exists():
                return 409, {"error": "Feedback already submitted for this round"}
            try:
                write_json_atomic(self.feedback_path, feedback_data)
            except StorageError as exc:
                return 500, {"error": str(exc)}
            self._submitted = True
            self.existing_feedback_data = feedback_data

        if self._is_detached_now():
            hooks_thread = threading.Thread(target=self._run_async_hooks, daemon=True)
            with self._lock:
                self._hooks_thread = hooks_thread
            hooks_thread.start()

        threading.Thread(target=self._delayed_shutdown, daemon=True).start()
        return 200, {
            "status": "submitted",
            "feedback_path": str(self.display_feedback_path),
        }

    def _run_async_hooks(self) -> None:
        from vizreview.platform_hooks import (
            copy_to_clipboard,
            format_resume_prompt,
            send_notification,
        )

        prompt = format_resume_prompt(self.display_feedback_path)
        copied = False
        if self.config.clipboard:
            copied = copy_to_clipboard(prompt, log_path=self.log_path)
        if self.config.notify:
            msg = (
                "Feedback saved; resume prompt copied to clipboard."
                if copied
                else f"Feedback saved to {self.display_feedback_path}"
            )
            send_notification("vizreview", msg, log_path=self.log_path)

    def _delayed_shutdown(self) -> None:
        time.sleep(self.config.shutdown_delay)
        self.shutdown_cleanly()

    def _watchdog_loop(self) -> None:
        while not self._stop_event.wait(self.config.watchdog_interval):
            with self._lock:
                expired = time.monotonic() >= self._deadline
            if expired:
                self.shutdown_cleanly()
                return

    def shutdown_cleanly(self) -> None:
        with self._lock:
            if self._shutdown_started:
                return
            self._shutdown_started = True
        self._stop_event.set()
        self._httpd.shutdown()

    def serve_forever(self) -> None:
        watchdog = threading.Thread(target=self._watchdog_loop, daemon=True)
        watchdog.start()
        try:
            self._httpd.serve_forever(poll_interval=0.1)
        finally:
            self._stop_event.set()
            self._httpd.server_close()
            remove_runtime_state(self.payload_path, expected_pid=os.getpid())
            with self._lock:
                hooks_thread = self._hooks_thread
            if hooks_thread is not None and hooks_thread.is_alive():
                hooks_thread.join(timeout=5.0)


def run_worker(config: ServerConfig) -> int:
    """Entry point for the detached `_serve` worker process with signal handling."""
    server = ReviewServer(config)

    def _on_signal(_signum: int, _frame: Any) -> None:
        threading.Thread(target=server.shutdown_cleanly, daemon=True).start()

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, _on_signal)
        signal.signal(signal.SIGINT, _on_signal)

    server.serve_forever()
    return 0
