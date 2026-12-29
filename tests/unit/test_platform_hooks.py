"""Unit tests for vizreview.platform_hooks cross-platform helpers."""

from __future__ import annotations

import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from vizreview import platform_hooks


def test_format_resume_prompt() -> None:
    p = Path("docs/reviews/2026-12-29-auth/r1.feedback.json")
    assert platform_hooks.format_resume_prompt(p) == (
        "vizreview feedback ready: docs/reviews/2026-12-29-auth/r1.feedback.json"
    )


def test_open_browser_success_and_error_swallowing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: list[str] = []

    def _fake_open(url: str) -> bool:
        called.append(url)
        return True

    monkeypatch.setattr(webbrowser, "open", _fake_open)
    assert platform_hooks.open_browser("http://127.0.0.1:9999/?token=abc") is True
    assert called == ["http://127.0.0.1:9999/?token=abc"]

    def _boom(_url: str) -> bool:
        raise RuntimeError("no display")

    log_path = tmp_path / "hook.log"
    monkeypatch.setattr(webbrowser, "open", _boom)
    assert platform_hooks.open_browser("http://127.0.0.1:9999", log_path=log_path) is False
    assert "no display" in log_path.read_text(encoding="utf-8")


def test_copy_to_clipboard_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(shutil, "which", lambda cmd: f"/usr/bin/{cmd}")
    run_mock = MagicMock(return_value=subprocess.CompletedProcess(["pbcopy"], 0))
    monkeypatch.setattr(subprocess, "run", run_mock)

    assert platform_hooks.copy_to_clipboard("hello") is True
    args, kwargs = run_mock.call_args
    assert args[0] == ["pbcopy"]
    assert kwargs["input"] == b"hello"
    assert kwargs["timeout"] == platform_hooks.DEFAULT_HOOK_TIMEOUT


def test_copy_to_clipboard_linux_fallback_and_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(
        shutil,
        "which",
        lambda cmd: "/usr/bin/xclip" if cmd == "xclip" else None,
    )
    run_mock = MagicMock(return_value=subprocess.CompletedProcess(["xclip"], 0))
    monkeypatch.setattr(subprocess, "run", run_mock)

    assert platform_hooks.copy_to_clipboard("resume token") is True
    assert run_mock.call_args[0][0] == ["xclip", "-selection", "clipboard"]

    # Simulate timeout — must not raise, returns False and writes log.
    def _timeout(*_a: object, **_k: object) -> subprocess.CompletedProcess[bytes]:
        raise subprocess.TimeoutExpired(cmd="xclip", timeout=2.0)

    log_path = tmp_path / "clip.log"
    monkeypatch.setattr(subprocess, "run", _timeout)
    assert platform_hooks.copy_to_clipboard("resume", log_path=log_path) is False
    assert log_path.exists()


def test_send_notification_macos_and_linux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Linux notify-send
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(
        shutil,
        "which",
        lambda cmd: "/usr/bin/notify-send" if cmd == "notify-send" else None,
    )
    run_mock = MagicMock(return_value=subprocess.CompletedProcess(["notify-send"], 0))
    monkeypatch.setattr(subprocess, "run", run_mock)
    assert platform_hooks.send_notification("vizreview", "Submitted!") is True
    assert run_mock.call_args[0][0] == ["notify-send", "vizreview", "Submitted!"]

    # macOS osascript
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(
        shutil,
        "which",
        lambda cmd: "/usr/bin/osascript" if cmd == "osascript" else None,
    )
    assert platform_hooks.send_notification("vizreview", 'Done "ok"') is True
    cmd = run_mock.call_args[0][0]
    assert cmd[0] == "osascript"

    # Missing binaries return False gracefully without raising.
    monkeypatch.setattr(shutil, "which", lambda _cmd: None)
    log_path = tmp_path / "notify.log"
    assert platform_hooks.send_notification("vizreview", "Msg", log_path=log_path) is False
