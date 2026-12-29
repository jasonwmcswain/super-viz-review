"""Storage helpers: atomic JSON IO, docs/reviews discovery, and $TMPDIR runtime state."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from vizreview.errors import PayloadInputError, StorageError, parse_strict_json

if TYPE_CHECKING:
    from vizreview.types import RuntimeState, SessionSummary

ROUND_PAYLOAD_RE = re.compile(r"^r([1-9][0-9]*)\.payload\.json\Z")


def parse_round_filename(path: Path) -> int | None:
    """Return round number N if filename matches r<N>.payload.json, else None."""
    match = ROUND_PAYLOAD_RE.match(path.name)
    if not match:
        return None
    return int(match.group(1))


def feedback_path_for(payload_path: Path) -> Path:
    """Derive canonical sibling feedback path for a payload file."""
    name = payload_path.name
    if name.endswith(".payload.json"):
        fb_name = name[: -len(".payload.json")] + ".feedback.json"
    elif name.endswith(".json"):
        fb_name = name[: -len(".json")] + ".feedback.json"
    else:
        fb_name = f"{name}.feedback.json"
    return payload_path.with_name(fb_name)


def find_prev_round(payload_path: Path) -> tuple[Path | None, Path | None]:
    """Auto-detect r<N-1>.payload.json and r<N-1>.feedback.json in the same directory."""
    round_num = parse_round_filename(payload_path)
    if round_num is None or round_num <= 1:
        return (None, None)
    prev_payload = payload_path.with_name(f"r{round_num - 1}.payload.json")
    prev_feedback = payload_path.with_name(f"r{round_num - 1}.feedback.json")
    return (
        prev_payload if prev_payload.is_file() else None,
        prev_feedback if prev_feedback.is_file() else None,
    )


def read_json_strict(path: Path) -> Any:
    """Read UTF-8 JSON file strictly (rejecting NaN/Infinity)."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PayloadInputError(f"Cannot read file '{path}': {exc}") from exc
    return parse_strict_json(raw)


def write_json_atomic(
    path: Path,
    data: Any,
    *,
    file_mode: int | None = None,
    sync: bool = True,
) -> None:
    """Atomically write deterministic UTF-8 JSON (indent=2, trailing newline, fsync + replace)."""
    try:
        serialized = json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    except (TypeError, ValueError) as exc:
        raise StorageError(f"Cannot serialize JSON for '{path}': {exc}") from exc

    parent = path.parent
    tmp_path = parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        parent.mkdir(parents=True, exist_ok=True)
        if file_mode is not None:
            fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, file_mode)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(serialized)
                fh.flush()
                if sync:
                    os.fsync(fh.fileno())
            os.chmod(tmp_path, file_mode)
        else:
            with open(tmp_path, "w", encoding="utf-8") as fh:
                fh.write(serialized)
                fh.flush()
                if sync:
                    os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except OSError as exc:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise StorageError(f"Failed to atomically write '{path}': {exc}") from exc


def load_session_meta(payload_path: Path) -> dict[str, Any] | None:
    """Load sibling meta.json if it exists and is a JSON object."""
    meta_path = payload_path.with_name("meta.json")
    if not meta_path.is_file():
        return None
    data = read_json_strict(meta_path)
    return data if isinstance(data, dict) else None


def runtime_dir() -> Path:
    """Return ephemeral runtime directory outside the git repository."""
    return Path(tempfile.gettempdir()) / "vizreview"


def _ensure_private_runtime_dir() -> Path:
    """Create or verify runtime_dir() as a non-symlink 0o700 directory owned by current UID."""
    rdir = runtime_dir()
    try:
        if rdir.exists() or rdir.is_symlink():
            st = os.lstat(rdir)
            if stat.S_ISLNK(st.st_mode):
                raise StorageError(f"Runtime directory '{rdir}' must not be a symlink")
            if not stat.S_ISDIR(st.st_mode):
                raise StorageError(f"Runtime path '{rdir}' is not a directory")
            if hasattr(os, "getuid") and st.st_uid != os.getuid():
                raise StorageError(f"Runtime directory '{rdir}' is not owned by current user")
            if stat.S_IMODE(st.st_mode) != 0o700:
                os.chmod(rdir, 0o700)
        else:
            os.mkdir(rdir, 0o700)
            os.chmod(rdir, 0o700)
    except StorageError:
        raise
    except OSError as exc:
        raise StorageError(f"Cannot prepare runtime directory '{rdir}': {exc}") from exc
    return rdir


def runtime_key(payload_path: Path) -> str:
    """Deterministic SHA-256 key for a resolved payload path."""
    real = os.path.realpath(payload_path)
    return hashlib.sha256(real.encode("utf-8")).hexdigest()


def runtime_state_path(payload_path: Path) -> Path:
    return runtime_dir() / f"{runtime_key(payload_path)}.json"


def runtime_log_path(payload_path: Path) -> Path:
    return runtime_dir() / f"{runtime_key(payload_path)}.log"


def write_runtime_dict(payload_path: Path, data: dict[str, Any]) -> Path:
    _ensure_private_runtime_dir()
    target = runtime_state_path(payload_path)
    write_json_atomic(target, data, file_mode=0o600, sync=False)
    return target


def write_runtime_state(state: RuntimeState) -> Path:
    return write_runtime_dict(Path(state.payload_path), state.to_dict())


def read_runtime_state(payload_path: Path) -> RuntimeState | None:
    target = runtime_state_path(payload_path)
    if not target.is_file():
        return None
    try:
        data = read_json_strict(target)
        if not isinstance(data, dict):
            return None
        from vizreview.types import RuntimeState

        return RuntimeState.from_dict(data)
    except (PayloadInputError, KeyError, TypeError, ValueError):
        return None


def remove_runtime_state(payload_path: Path, *, expected_pid: int | None = None) -> None:
    target = runtime_state_path(payload_path)
    if expected_pid is not None:
        current = read_runtime_state(payload_path)
        if current is None or current.pid != expected_pid:
            return
    try:
        target.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def is_pid_alive(pid: int) -> bool:
    """Return True if a process with the given PID exists."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def reap_stale_runtimes() -> int:
    """Delete runtime metadata files whose worker PID is dead or corrupt."""
    rdir = runtime_dir()
    if not rdir.is_dir():
        return 0
    reaped = 0
    for entry in rdir.glob("*.json"):
        try:
            raw = entry.read_text(encoding="utf-8")
            data = json.loads(raw)
            pid = int(data["pid"])
            alive = is_pid_alive(pid)
        except Exception:
            alive = False
        if not alive:
            try:
                entry.unlink()
                reaped += 1
            except OSError:
                pass
    return reaped


def _decision_to_status(decision: str) -> str:
    if decision == "approve":
        return "approved"
    if decision in ("revise", "reject"):
        return decision
    return "submitted"


def scan_sessions(reviews_dir: Path) -> list[SessionSummary]:
    """Scan docs/reviews/ subdirectories and summarize each review session."""
    if not reviews_dir.is_dir():
        return []

    from vizreview.types import SessionSummary

    summaries: list[SessionSummary] = []
    for child in sorted(reviews_dir.iterdir()):
        if not child.is_dir():
            continue
        rounds: list[tuple[int, Path]] = []
        for f in child.iterdir():
            if not f.is_file():
                continue
            rnum = parse_round_filename(f)
            if rnum is not None:
                rounds.append((rnum, f))
        if not rounds:
            continue
        rounds.sort(key=lambda pair: pair[0])
        latest_round, latest_payload = rounds[-1]
        stage = "unknown"
        title = child.name
        try:
            pdata = read_json_strict(latest_payload)
            if isinstance(pdata, dict):
                stage = str(pdata.get("stage", "unknown"))
                title = str(pdata.get("title", child.name))
        except PayloadInputError:
            pass

        fb_path = feedback_path_for(latest_payload)
        fb_str: str | None = None
        status = "not_started"
        if fb_path.is_file():
            fb_str = str(fb_path)
            status = "submitted"
            try:
                fb_data = read_json_strict(fb_path)
                if isinstance(fb_data, dict) and isinstance(fb_data.get("decision"), str):
                    status = _decision_to_status(fb_data["decision"])
            except PayloadInputError:
                pass
        else:
            rt = read_runtime_state(latest_payload)
            if rt is not None and is_pid_alive(rt.pid):
                status = "pending"

        summaries.append(
            SessionSummary(
                review_id=child.name,
                directory=str(child),
                latest_round=latest_round,
                stage=stage,
                title=title,
                status=status,
                payload_path=str(latest_payload),
                feedback_path=fb_str,
            )
        )
    return summaries
