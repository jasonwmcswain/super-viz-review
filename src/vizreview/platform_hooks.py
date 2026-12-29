"""Best-effort cross-platform browser, clipboard, and desktop notification hooks."""

from __future__ import annotations

import shutil
import subprocess
import sys
import webbrowser
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_HOOK_TIMEOUT = 2.0


def _log_hook_error(log_path: Path | None, hook_name: str, detail: str) -> None:
    if log_path is None:
        return
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"[{ts}] {hook_name}: {detail}\n")
    except OSError:
        pass


def format_resume_prompt(feedback_path: Path) -> str:
    """Return the canonical one-line clipboard resume prompt."""
    return f"vizreview feedback ready: {feedback_path}"


def open_browser(url: str, *, log_path: Path | None = None) -> bool:
    """Open URL in the user's default browser without raising on failure."""
    try:
        return bool(webbrowser.open(url))
    except Exception as exc:
        _log_hook_error(log_path, "open_browser", str(exc))
        return False


def _clipboard_command() -> list[str] | None:
    if sys.platform == "darwin":
        return ["pbcopy"] if shutil.which("pbcopy") else None
    if shutil.which("wl-copy"):
        return ["wl-copy"]
    if shutil.which("xclip"):
        return ["xclip", "-selection", "clipboard"]
    if shutil.which("xsel"):
        return ["xsel", "--clipboard", "--input"]
    return None


def copy_to_clipboard(
    text: str,
    *,
    log_path: Path | None = None,
    timeout: float = DEFAULT_HOOK_TIMEOUT,
) -> bool:
    """Copy text to the OS clipboard with a strict timeout; never raises."""
    cmd = _clipboard_command()
    if cmd is None:
        _log_hook_error(log_path, "copy_to_clipboard", "no clipboard utility found")
        return False
    try:
        result = subprocess.run(
            cmd,
            input=text.encode("utf-8"),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
        if result.returncode != 0:
            _log_hook_error(
                log_path, "copy_to_clipboard", f"{cmd[0]} exited with {result.returncode}"
            )
            return False
        return True
    except Exception as exc:
        _log_hook_error(log_path, "copy_to_clipboard", str(exc))
        return False


def _escape_applescript(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def send_notification(
    title: str,
    message: str,
    *,
    log_path: Path | None = None,
    timeout: float = DEFAULT_HOOK_TIMEOUT,
) -> bool:
    """Send a best-effort native OS desktop notification; never raises."""
    cmd: list[str] | None = None
    if sys.platform == "darwin":
        if shutil.which("osascript"):
            script = (
                f'display notification "{_escape_applescript(message)}" '
                f'with title "{_escape_applescript(title)}"'
            )
            cmd = ["osascript", "-e", script]
    else:
        if shutil.which("notify-send"):
            cmd = ["notify-send", title, message]

    if cmd is None:
        _log_hook_error(log_path, "send_notification", "no notification utility found")
        return False

    try:
        result = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
        if result.returncode != 0:
            _log_hook_error(
                log_path, "send_notification", f"{cmd[0]} exited with {result.returncode}"
            )
            return False
        return True
    except Exception as exc:
        _log_hook_error(log_path, "send_notification", str(exc))
        return False
