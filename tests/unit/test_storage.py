"""Unit tests for vizreview.storage atomic writes, discovery, and runtime state."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from vizreview.errors import PayloadInputError, StorageError
from vizreview.storage import (
    feedback_path_for,
    find_prev_round,
    is_pid_alive,
    load_session_meta,
    parse_round_filename,
    read_json_strict,
    read_runtime_state,
    reap_stale_runtimes,
    remove_runtime_state,
    runtime_state_path,
    scan_sessions,
    write_json_atomic,
    write_runtime_state,
)
from vizreview.types import RuntimeState

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def test_parse_round_filename() -> None:
    assert parse_round_filename(Path("r1.payload.json")) == 1
    assert parse_round_filename(Path("r12.payload.json")) == 12
    assert parse_round_filename(Path("r0.payload.json")) is None
    assert parse_round_filename(Path("spec.json")) is None


def test_feedback_path_for() -> None:
    assert feedback_path_for(Path("/a/r2.payload.json")) == Path("/a/r2.feedback.json")
    assert feedback_path_for(Path("/a/spec.json")) == Path("/a/spec.feedback.json")


def test_find_prev_round_and_meta() -> None:
    session_dir = FIXTURES / "session/2026-12-29-auth-refactor"
    r2 = session_dir / "r2.payload.json"
    prev_payload, prev_feedback = find_prev_round(r2)
    assert prev_payload == session_dir / "r1.payload.json"
    assert prev_feedback == session_dir / "r1.feedback.json"

    r1 = session_dir / "r1.payload.json"
    assert find_prev_round(r1) == (None, None)

    meta = load_session_meta(r2)
    assert meta is not None
    assert meta["slug"] == "2026-12-29-auth-refactor"


def test_write_json_atomic_deterministic_formatting(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "r1.feedback.json"
    data = {"b": 2, "a": 1}
    write_json_atomic(target, data)

    raw = target.read_text(encoding="utf-8")
    assert raw.endswith("\n")
    assert json.loads(raw) == data
    assert list(target.parent.glob("*.tmp")) == []


def test_write_json_atomic_rejects_nan_and_leaves_no_tmp(tmp_path: Path) -> None:
    target = tmp_path / "bad.json"
    with pytest.raises(StorageError):
        write_json_atomic(target, {"x": float("nan")})
    assert not target.exists()
    assert list(tmp_path.glob("*.tmp")) == []


def test_read_json_strict_missing_file(tmp_path: Path) -> None:
    with pytest.raises(PayloadInputError):
        read_json_strict(tmp_path / "nope.json")


def test_runtime_state_crud_and_reaper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    # Ensure tempfile picks up TMPDIR override cleanly.
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    payload = tmp_path / "r1.payload.json"
    payload.write_text("{}", encoding="utf-8")
    state = RuntimeState(
        pid=os.getpid(),
        port=43210,
        token="tok123",
        url="http://127.0.0.1:43210/?token=tok123",
        payload_path=str(payload.resolve()),
        feedback_path=str((tmp_path / "r1.feedback.json").resolve()),
        mode="live",
        started_at="2026-12-29T07:00:00Z",
        expires_at="2026-12-29T07:30:00Z",
    )
    path = write_runtime_state(state)
    assert path == runtime_state_path(payload)
    loaded = read_runtime_state(payload)
    assert loaded == state
    assert is_pid_alive(os.getpid()) is True

    # Write a stale runtime file for a dead PID and a corrupt JSON file.
    stale_file = path.parent / "stale_dead.json"
    stale_file.write_text(json.dumps({**state.to_dict(), "pid": 999999999}), encoding="utf-8")
    corrupt_file = path.parent / "corrupt.json"
    corrupt_file.write_text("{corrupt", encoding="utf-8")

    reaped = reap_stale_runtimes()
    assert reaped == 2
    assert not stale_file.exists()
    assert not corrupt_file.exists()
    assert path.exists()

    remove_runtime_state(payload)
    assert read_runtime_state(payload) is None


def test_scan_sessions(tmp_path: Path) -> None:
    reviews_root = tmp_path / "docs/reviews"
    dest = reviews_root / "2026-12-29-auth-refactor"
    shutil.copytree(FIXTURES / "session/2026-12-29-auth-refactor", dest)

    sessions = scan_sessions(reviews_root)
    assert len(sessions) == 1
    s = sessions[0]
    assert s.review_id == "2026-12-29-auth-refactor"
    assert s.latest_round == 2
    assert s.stage == "architecture"
    assert s.status == "not_started"
    assert s.feedback_path is None

    # Adding r2.feedback.json updates status to approved.
    fb = json.loads((dest / "r1.feedback.json").read_text(encoding="utf-8"))
    fb["round"] = 2
    fb["decision"] = "approve"
    write_json_atomic(dest / "r2.feedback.json", fb)

    sessions_after = scan_sessions(reviews_root)
    assert sessions_after[0].status == "approved"
    assert sessions_after[0].feedback_path is not None


def test_runtime_dir_and_files_have_strict_permissions_and_reject_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import stat
    import tempfile

    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    payload = tmp_path / "r1.payload.json"
    payload.write_text("{}", encoding="utf-8")
    state = RuntimeState(
        pid=os.getpid(),
        port=43211,
        token="secret-tok",
        url="http://127.0.0.1:43211/?token=secret-tok",
        payload_path=str(payload.resolve()),
        feedback_path=str((tmp_path / "r1.feedback.json").resolve()),
        mode="live",
        started_at="2026-12-29T07:00:00Z",
        expires_at="2026-12-29T07:30:00Z",
    )
    rt_path = write_runtime_state(state)
    dir_mode = stat.S_IMODE(rt_path.parent.stat().st_mode)
    file_mode = stat.S_IMODE(rt_path.stat().st_mode)
    assert dir_mode == 0o700
    assert file_mode == 0o600

    # Symlinked runtime directory must be rejected
    sym_tmp = tmp_path / "sym_tmp"
    sym_tmp.mkdir()
    real_target = tmp_path / "other"
    real_target.mkdir()
    (sym_tmp / "vizreview").symlink_to(real_target)
    monkeypatch.setattr(tempfile, "tempdir", str(sym_tmp))
    with pytest.raises(StorageError, match=r"symlink"):
        write_runtime_state(state)


def test_remove_runtime_state_checks_expected_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tempfile

    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    payload = tmp_path / "r1.payload.json"
    payload.write_text("{}", encoding="utf-8")
    state = RuntimeState(
        pid=os.getpid(),
        port=43212,
        token="tok",
        url="http://127.0.0.1:43212/?token=tok",
        payload_path=str(payload.resolve()),
        feedback_path=str((tmp_path / "r1.feedback.json").resolve()),
        mode="live",
        started_at="2026-12-29T07:00:00Z",
        expires_at="2026-12-29T07:30:00Z",
    )
    write_runtime_state(state)
    remove_runtime_state(payload, expected_pid=os.getpid() + 999)
    assert read_runtime_state(payload) is not None
    remove_runtime_state(payload, expected_pid=os.getpid())
    assert read_runtime_state(payload) is None


def test_parse_round_filename_rejects_trailing_newline() -> None:
    assert parse_round_filename(Path("r1.payload.json\n")) is None
