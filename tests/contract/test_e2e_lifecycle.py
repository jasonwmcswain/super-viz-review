"""Language-agnostic black-box CLI contract tests (Python v1 and Go v2 parity)."""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import shlex
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def _bin_cmd() -> list[str]:
    raw = os.environ.get("VIZREVIEW_BIN", "vizreview")
    return shlex.split(raw)


def _env_with_tmpdir(tmp_path: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["TMPDIR"] = str(tmp_path)
    return env


def _parse_url(url: str) -> tuple[int, str]:
    parsed = urlparse(url)
    assert parsed.hostname == "127.0.0.1"
    assert parsed.port is not None
    token = parse_qs(parsed.query).get("token", [""])[0]
    assert token
    return parsed.port, token


def _post_json(
    port: int, path: str, token: str, payload: dict[str, Any]
) -> tuple[int, dict[str, Any]]:
    body = json.dumps(payload).encode("utf-8")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(
            "POST",
            path,
            body=body,
            headers={
                "Host": f"127.0.0.1:{port}",
                "Origin": f"http://127.0.0.1:{port}",
                "X-VizReview-Token": token,
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
            },
        )
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, json.loads(raw.decode("utf-8")) if raw else {}
    finally:
        conn.close()


def _valid_r2_feedback() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "review_id": "2026-12-29-auth-refactor",
        "round": 2,
        "decision": "approve",
        "submitted_at": "2026-12-29T08:15:00Z",
        "selections": {},
        "question_answers": {},
        "annotations": [
            {"block_id": "comp-session-store", "status": "approve", "comment": "Pool reuse LGTM"}
        ],
        "global_comment": "Ready for planning.",
    }


def _cleanup_runtime_pids(tmp_path: Path) -> None:
    rt_dir = tmp_path / "vizreview"
    if not rt_dir.is_dir():
        return
    for f in rt_dir.glob("*.json"):
        with contextlib.suppress(Exception):
            pid = int(json.loads(f.read_text(encoding="utf-8"))["pid"])
            os.kill(pid, signal.SIGTERM)


def test_blocking_open_receives_feedback_and_exits_zero(tmp_path: Path) -> None:
    sess = tmp_path / "docs/reviews/2026-12-29-auth-refactor"
    shutil.copytree(FIXTURES / "session/2026-12-29-auth-refactor", sess)
    r2 = sess / "r2.payload.json"
    env = _env_with_tmpdir(tmp_path)

    proc = subprocess.Popen(
        [
            *_bin_cmd(),
            "open",
            str(r2),
            "--timeout",
            "10",
            "--idle-ttl",
            "30",
            "--no-open",
            "--no-notify",
            "--no-clipboard",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        # Wait until background worker runtime metadata appears
        rt_dir = tmp_path / "vizreview"
        deadline = time.monotonic() + 5.0
        rt_data: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            files = list(rt_dir.glob("*.json")) if rt_dir.is_dir() else []
            if files:
                rt_data = json.loads(files[0].read_text(encoding="utf-8"))
                break
            time.sleep(0.02)
        assert rt_data is not None, "Worker runtime metadata never appeared"

        status, resp = _post_json(
            int(rt_data["port"]), "/api/submit", str(rt_data["token"]), _valid_r2_feedback()
        )
        assert status == 200
        assert resp["status"] == "submitted"

        stdout, stderr = proc.communicate(timeout=5.0)
        assert proc.returncode == 0, stderr
        envelope = json.loads(stdout)
        assert envelope["status"] == "submitted"
        assert envelope["feedback"]["decision"] == "approve"
        assert (sess / "r2.feedback.json").is_file()
    finally:
        if proc.poll() is None:
            proc.kill()
        _cleanup_runtime_pids(tmp_path)


def test_hybrid_timeout_detaches_with_closed_stdout_and_accepts_later_submit(
    tmp_path: Path,
) -> None:
    sess = tmp_path / "docs/reviews/2026-12-29-auth-refactor"
    shutil.copytree(FIXTURES / "session/2026-12-29-auth-refactor", sess)
    r2 = sess / "r2.payload.json"
    env = _env_with_tmpdir(tmp_path)

    try:
        t0 = time.monotonic()
        res = subprocess.run(
            [
                *_bin_cmd(),
                "open",
                str(r2),
                "--timeout",
                "1",
                "--idle-ttl",
                "30",
                "--no-open",
                "--no-notify",
                "--no-clipboard",
            ],
            capture_output=True,
            text=True,
            timeout=3.0,
            env=env,
            check=False,
        )
        elapsed = time.monotonic() - t0
        assert res.returncode == 0, res.stderr
        assert elapsed < 1.8, f"Expected clean detach under 1.8s, took {elapsed:.2f}s"

        env_json = json.loads(res.stdout)
        assert env_json["status"] == "pending"
        port, token = _parse_url(env_json["url"])

        # Duplicate open while live must reuse the same worker PID and URL
        rt_before = json.loads(next((tmp_path / "vizreview").glob("*.json")).read_text())
        res_dup = subprocess.run(
            [
                *_bin_cmd(),
                "open",
                str(r2),
                "--timeout",
                "0",
                "--strict-exit",
                "--no-open",
                "--no-notify",
                "--no-clipboard",
            ],
            capture_output=True,
            text=True,
            timeout=3.0,
            env=env,
            check=False,
        )
        assert res_dup.returncode == 2
        dup_json = json.loads(res_dup.stdout)
        assert dup_json["url"] == env_json["url"]
        rt_after = json.loads(next((tmp_path / "vizreview").glob("*.json")).read_text())
        assert rt_after["pid"] == rt_before["pid"]

        # Detached worker still accepts POST /api/submit and writes r2.feedback.json
        status, resp = _post_json(port, "/api/submit", token, _valid_r2_feedback())
        assert status == 200
        assert resp["status"] == "submitted"
        fb_file = sess / "r2.feedback.json"
        assert fb_file.is_file()
        assert json.loads(fb_file.read_text(encoding="utf-8"))["decision"] == "approve"
    finally:
        _cleanup_runtime_pids(tmp_path)


def test_subcommands_status_view_ls_validate_and_exit_codes(tmp_path: Path) -> None:
    reviews_root = tmp_path / "docs/reviews"
    sess = reviews_root / "2026-12-29-auth-refactor"
    shutil.copytree(FIXTURES / "session/2026-12-29-auth-refactor", sess)
    r1 = sess / "r1.payload.json"
    r2 = sess / "r2.payload.json"
    env = _env_with_tmpdir(tmp_path)

    try:
        # Exit 0: validate valid
        v_ok = subprocess.run(
            [*_bin_cmd(), "validate", str(r2)], capture_output=True, text=True, env=env, check=False
        )
        assert v_ok.returncode == 0
        assert json.loads(v_ok.stdout)["valid"] is True

        # Exit 1: validate invalid
        v_bad = subprocess.run(
            [*_bin_cmd(), "validate", str(FIXTURES / "invalid/bad_id.payload.json")],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert v_bad.returncode == 1
        assert json.loads(v_bad.stdout)["valid"] is False

        # status on r1 (submitted) and r2 (not_started)
        st1 = subprocess.run(
            [*_bin_cmd(), "status", str(r1)], capture_output=True, text=True, env=env, check=False
        )
        assert st1.returncode == 0
        assert json.loads(st1.stdout)["status"] == "submitted"

        st2 = subprocess.run(
            [*_bin_cmd(), "status", str(r2)], capture_output=True, text=True, env=env, check=False
        )
        assert st2.returncode == 0
        assert json.loads(st2.stdout)["status"] == "not_started"

        # view opens read-only mode
        vw = subprocess.run(
            [*_bin_cmd(), "view", str(r1), "--idle-ttl", "30", "--no-open"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert vw.returncode == 0
        vw_json = json.loads(vw.stdout)
        assert vw_json["status"] == "viewing"
        v_port, v_token = _parse_url(vw_json["url"])
        submit_code, _ = _post_json(v_port, "/api/submit", v_token, _valid_r2_feedback())
        assert submit_code == 403

        # ls lists session
        ls_res = subprocess.run(
            [*_bin_cmd(), "ls", str(reviews_root)],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert ls_res.returncode == 0
        ls_items = json.loads(ls_res.stdout)
        assert len(ls_items) == 1
        assert ls_items[0]["latest_round"] == 2

        # Exit 3: runtime error when $TMPDIR/vizreview cannot be created as a directory
        bad_tmp = tmp_path / "blocked_tmp"
        bad_tmp.mkdir()
        (bad_tmp / "vizreview").write_text("not a directory", encoding="utf-8")
        bad_env = dict(os.environ)
        bad_env["TMPDIR"] = str(bad_tmp)
        err_res = subprocess.run(
            [*_bin_cmd(), "open", str(r2), "--timeout", "0", "--no-open"],
            capture_output=True,
            text=True,
            env=bad_env,
            check=False,
        )
        assert err_res.returncode == 3
    finally:
        _cleanup_runtime_pids(tmp_path)
