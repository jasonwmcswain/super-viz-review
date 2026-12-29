"""Unit tests for vizreview.cli subcommands and exit codes."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import tempfile
from pathlib import Path

import pytest

from vizreview import __version__, cli
from vizreview.errors import EXIT_OK, EXIT_PENDING_STRICT, EXIT_VALIDATION
from vizreview.storage import read_runtime_state

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def test_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["--version"])
    assert rc == EXIT_OK
    out = capsys.readouterr().out.strip()
    assert __version__ in out


def test_validate_valid_and_invalid_payloads(capsys: pytest.CaptureFixture[str]) -> None:
    valid_path = str(FIXTURES / "valid/brainstorm.payload.json")
    rc = cli.main(["validate", valid_path])
    assert rc == EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["valid"] is True
    assert out["stage"] == "brainstorm"

    invalid_path = str(FIXTURES / "invalid/cyclic_depends_on.payload.json")
    rc = cli.main(["validate", invalid_path])
    assert rc == EXIT_VALIDATION
    out = json.loads(capsys.readouterr().out)
    assert out["valid"] is False
    assert any(err["code"] == "dependency_cycle" for err in out["errors"])


def test_ls_json_and_table(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    reviews = tmp_path / "docs/reviews"
    shutil.copytree(
        FIXTURES / "session/2026-12-29-auth-refactor",
        reviews / "2026-12-29-auth-refactor",
    )

    rc = cli.main(["ls", str(reviews)])
    assert rc == EXIT_OK
    items = json.loads(capsys.readouterr().out)
    assert len(items) == 1
    assert items[0]["review_id"] == "2026-12-29-auth-refactor"

    rc = cli.main(["ls", str(reviews), "--format", "table"])
    assert rc == EXIT_OK
    table_out = capsys.readouterr().out
    assert "2026-12-29-auth-refactor" in table_out


def test_status_not_started_and_submitted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dest = tmp_path / "2026-12-29-auth-refactor"
    shutil.copytree(FIXTURES / "session/2026-12-29-auth-refactor", dest)

    rc = cli.main(["status", str(dest / "r2.payload.json")])
    assert rc == EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "not_started"

    rc = cli.main(["status", str(dest / "r1.payload.json")])
    assert rc == EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "submitted"
    assert out["feedback"]["decision"] == "revise"


def test_open_rejects_already_submitted_round(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dest = tmp_path / "2026-12-29-auth-refactor"
    shutil.copytree(FIXTURES / "session/2026-12-29-auth-refactor", dest)

    rc = cli.main(["open", str(dest / "r1.payload.json"), "--no-open", "--timeout", "0"])
    assert rc == EXIT_VALIDATION
    err_out = capsys.readouterr().err
    assert "already exists" in err_out.lower()


def test_open_timeout_zero_detaches_and_strict_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    # Ensure child subprocess can import vizreview from src/.
    src_dir = str(Path(__file__).resolve().parents[2] / "src")
    monkeypatch.setenv("PYTHONPATH", src_dir)

    dest = tmp_path / "2026-12-29-auth-refactor"
    shutil.copytree(FIXTURES / "session/2026-12-29-auth-refactor", dest)
    r2 = dest / "r2.payload.json"

    try:
        rc = cli.main(
            [
                "open",
                str(r2),
                "--timeout",
                "0",
                "--idle-ttl",
                "30",
                "--no-open",
                "--no-notify",
                "--no-clipboard",
            ]
        )
        assert rc == EXIT_OK
        env = json.loads(capsys.readouterr().out)
        assert env["status"] == "pending"
        assert env["url"].startswith("http://127.0.0.1:")

        # Re-open with --strict-exit reuses same worker and exits 2
        rt_first = read_runtime_state(r2)
        assert rt_first is not None
        rc2 = cli.main(
            [
                "open",
                str(r2),
                "--timeout",
                "0",
                "--strict-exit",
                "--no-open",
                "--no-notify",
                "--no-clipboard",
            ]
        )
        assert rc2 == EXIT_PENDING_STRICT
        env2 = json.loads(capsys.readouterr().out)
        assert env2["url"] == env["url"]
        rt_second = read_runtime_state(r2)
        assert rt_second is not None
        assert rt_second.pid == rt_first.pid
    finally:
        rt = read_runtime_state(r2)
        if rt is not None:
            with contextlib.suppress(OSError):
                os.kill(rt.pid, signal.SIGTERM)


def test_open_supersedes_existing_view_worker_without_clobbering_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import time

    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    src_dir = str(Path(__file__).resolve().parents[2] / "src")
    monkeypatch.setenv("PYTHONPATH", src_dir)

    dest = tmp_path / "2026-12-29-auth-refactor"
    shutil.copytree(FIXTURES / "session/2026-12-29-auth-refactor", dest)
    r2 = dest / "r2.payload.json"

    view_pid: int | None = None
    live_pid: int | None = None
    try:
        rc_view = cli.main(["view", str(r2), "--idle-ttl", "30", "--no-open"])
        assert rc_view == EXIT_OK
        capsys.readouterr()
        rt_view = read_runtime_state(r2)
        assert rt_view is not None
        view_pid = rt_view.pid

        rc_open = cli.main(
            [
                "open",
                str(r2),
                "--timeout",
                "0",
                "--idle-ttl",
                "30",
                "--no-open",
                "--no-notify",
                "--no-clipboard",
            ]
        )
        assert rc_open == EXIT_OK
        capsys.readouterr()
        # Give superseded view worker time to exit and run its finally cleanup
        time.sleep(0.3)
        rt_live = read_runtime_state(r2)
        assert rt_live is not None
        assert rt_live.mode == "live"
        assert rt_live.pid != view_pid
        live_pid = rt_live.pid
        # Superseded view worker should have been terminated cleanly
        with pytest.raises(ProcessLookupError):
            os.kill(view_pid, 0)
    finally:
        for pid in (view_pid, live_pid):
            if pid is not None:
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGTERM)
