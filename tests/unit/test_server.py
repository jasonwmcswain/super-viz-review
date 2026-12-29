"""Unit tests for vizreview.server HTTP security, API routes, and TTL watchdog."""

from __future__ import annotations

import http.client
import json
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from vizreview.server import ReviewServer, ServerConfig
from vizreview.storage import read_runtime_state

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def _request(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        hdrs = dict(headers or {})
        conn.putrequest(method, path, skip_host="Host" in hdrs)
        for k, v in hdrs.items():
            conn.putheader(k, v)
        if body is not None and "Content-Length" not in hdrs:
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body)
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, data
    finally:
        conn.close()


def _make_session(tmp_path: Path) -> Path:
    dest = tmp_path / "2026-12-29-auth-refactor"
    shutil.copytree(FIXTURES / "session/2026-12-29-auth-refactor", dest)
    return dest / "r2.payload.json"


def _valid_r2_feedback() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "review_id": "2026-12-29-auth-refactor",
        "round": 2,
        "decision": "approve",
        "submitted_at": "2026-12-29T08:00:00Z",
        "selections": {},
        "question_answers": {},
        "annotations": [
            {"block_id": "comp-session-store", "status": "approve", "comment": "Looks great"}
        ],
        "global_comment": "Approved!",
    }


def test_server_security_guards_and_happy_path_submit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    payload_path = _make_session(tmp_path)
    cfg = ServerConfig(
        payload_path=payload_path,
        mode="live",
        idle_ttl=30.0,
        notify=False,
        clipboard=False,
        shutdown_delay=0.3,
    )
    server = ReviewServer(cfg)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.port
        token = server.token

        # 1. Bad Host header rejected with 403 (DNS rebinding guard)
        status, _, _ = _request(port, "GET", "/api/health", headers={"Host": "evil.example:80"})
        assert status == 403

        # 2. Valid health check works without CSRF token
        status, hdrs, body = _request(port, "GET", "/api/health")
        assert status == 200
        assert hdrs["cache-control"] == "no-store"
        health = json.loads(body)
        assert health["mode"] == "live"

        # 3. GET / requires valid query token in live mode
        status, _, _ = _request(port, "GET", "/")
        assert status == 403
        status, hdrs, body = _request(port, "GET", f"/?token={token}")
        assert status == 200
        csp = hdrs["content-security-policy"]
        assert f"'nonce-{server.csp_nonce}'" in csp
        assert "frame-ancestors 'none'" in csp
        assert server.csp_nonce.encode("utf-8") in body

        # 4. GET /api/review requires CSRF token and returns r1/r2 + meta
        status, _, _ = _request(port, "GET", "/api/review")
        assert status == 403
        status, _, body = _request(port, "GET", "/api/review", headers={"X-VizReview-Token": token})
        assert status == 200
        review_data = json.loads(body)
        assert review_data["mode"] == "live"
        assert review_data["payload"]["round"] == 2
        assert review_data["prev_payload"]["round"] == 1
        assert review_data["prev_feedback"]["round"] == 1
        assert review_data["session_meta"]["slug"] == "2026-12-29-auth-refactor"

        # 5. POST /api/heartbeat extends expires_at
        old_exp = server.expires_at
        time.sleep(0.05)
        status, _, _ = _request(
            port,
            "POST",
            "/api/heartbeat",
            headers={"X-VizReview-Token": token, "Content-Type": "application/json"},
            body=b"{}",
        )
        assert status == 200
        assert server.expires_at >= old_exp

        # 6. POST /api/submit rejects bad Origin (403) and invalid feedback (422)
        status, _, _ = _request(
            port,
            "POST",
            "/api/submit",
            headers={
                "X-VizReview-Token": token,
                "Origin": "https://attacker.example",
                "Content-Type": "application/json",
            },
            body=b"{}",
        )
        assert status == 403

        status, _, body = _request(
            port,
            "POST",
            "/api/submit",
            headers={"X-VizReview-Token": token, "Content-Type": "application/json"},
            body=json.dumps({"bad": "payload"}).encode("utf-8"),
        )
        assert status == 422
        assert "errors" in json.loads(body)

        # 7. Valid POST /api/submit writes feedback atomically; second submit returns 409
        valid_body = json.dumps(_valid_r2_feedback()).encode("utf-8")
        status, _, body = _request(
            port,
            "POST",
            "/api/submit",
            headers={
                "X-VizReview-Token": token,
                "Origin": f"http://127.0.0.1:{port}",
                "Content-Type": "application/json",
            },
            body=valid_body,
        )
        assert status == 200
        resp = json.loads(body)
        assert resp["status"] == "submitted"
        fb_file = payload_path.with_name("r2.feedback.json")
        assert fb_file.is_file()
        assert json.loads(fb_file.read_text(encoding="utf-8"))["decision"] == "approve"

        status2, _, _ = _request(
            port,
            "POST",
            "/api/submit",
            headers={"X-VizReview-Token": token, "Content-Type": "application/json"},
            body=valid_body,
        )
        assert status2 == 409
    finally:
        server.shutdown_cleanly()
        thread.join(timeout=3)
    assert read_runtime_state(payload_path) is None


def test_server_readonly_view_mode_blocks_submit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    dest = tmp_path / "2026-12-29-auth-refactor"
    shutil.copytree(FIXTURES / "session/2026-12-29-auth-refactor", dest)
    payload_path = dest / "r1.payload.json"

    server = ReviewServer(
        ServerConfig(
            payload_path=payload_path,
            mode="view",
            idle_ttl=30.0,
            notify=False,
            clipboard=False,
        )
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, _, body = _request(
            server.port,
            "GET",
            "/api/review",
            headers={"X-VizReview-Token": server.token},
        )
        assert status == 200
        data = json.loads(body)
        assert data["mode"] == "view"
        assert data["existing_feedback"]["decision"] == "revise"

        status, _, _ = _request(
            server.port,
            "POST",
            "/api/submit",
            headers={"X-VizReview-Token": server.token, "Content-Type": "application/json"},
            body=b"{}",
        )
        assert status == 403
    finally:
        server.shutdown_cleanly()
        thread.join(timeout=3)


def test_server_idle_ttl_shuts_down_and_cleans_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    payload_path = _make_session(tmp_path)
    server = ReviewServer(
        ServerConfig(
            payload_path=payload_path,
            mode="live",
            idle_ttl=0.25,
            notify=False,
            clipboard=False,
            watchdog_interval=0.05,
        )
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    thread.join(timeout=3.0)
    assert not thread.is_alive()
    assert read_runtime_state(payload_path) is None


def test_reload_cookie_auth_works_in_live_and_view_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    for mode in ("live", "view"):
        payload_path = _make_session(tmp_path / mode)
        server = ReviewServer(
            ServerConfig(
                payload_path=payload_path,
                mode=mode,
                idle_ttl=30.0,
                notify=False,
                clipboard=False,
            )
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # Bare GET / without token or cookie must fail in BOTH live and view modes
            status, _, _ = _request(server.port, "GET", "/")
            assert status == 403

            # Initial GET /?token=... sets HttpOnly SameSite=Strict cookie
            status, hdrs, body = _request(server.port, "GET", f"/?token={server.token}")
            assert status == 200
            cookie_hdr = hdrs.get("set-cookie", "")
            assert f"vizreview_auth={server.token}" in cookie_hdr
            assert "HttpOnly" in cookie_hdr
            assert "SameSite=Strict" in cookie_hdr

            # Verify exact pinned Mermaid CDN URL in CSP and real SRI in HTML
            csp = hdrs["content-security-policy"]
            assert "https://cdn.jsdelivr.net/npm/mermaid@11.4.1/dist/mermaid.min.js" in csp
            assert (
                b"sha384-rbtjAdnIQE/aQJGEgXrVUlMibdfTSa4PQju4HDhN3sR2PmaKFzhEafuePsl9H/9I" in body
            )

            # Reload (GET / with Cookie header, no ?token=) succeeds
            status_reload, _, _ = _request(
                server.port,
                "GET",
                "/",
                headers={"Cookie": f"vizreview_auth={server.token}"},
            )
            assert status_reload == 200
        finally:
            server.shutdown_cleanly()
            thread.join(timeout=3)


def test_detached_hooks_complete_before_server_exits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from vizreview import platform_hooks

    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    events: list[str] = []

    def _slow_clip(text: str, **_kw: Any) -> bool:
        time.sleep(0.35)
        events.append(f"clip:{text}")
        return True

    def _slow_notify(title: str, msg: str, **_kw: Any) -> bool:
        time.sleep(0.25)
        events.append(f"notify:{title}")
        return True

    monkeypatch.setattr(platform_hooks, "copy_to_clipboard", _slow_clip)
    monkeypatch.setattr(platform_hooks, "send_notification", _slow_notify)

    payload_path = _make_session(tmp_path)
    server = ReviewServer(
        ServerConfig(
            payload_path=payload_path,
            mode="live",
            idle_ttl=30.0,
            detached=True,
            notify=True,
            clipboard=True,
            shutdown_delay=0.05,
        )
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, _, _ = _request(
            server.port,
            "POST",
            "/api/submit",
            headers={
                "X-VizReview-Token": server.token,
                "Origin": f"http://127.0.0.1:{server.port}",
                "Content-Type": "application/json",
            },
            body=json.dumps(_valid_r2_feedback()).encode("utf-8"),
        )
        assert status == 200
        thread.join(timeout=4.0)
        assert not thread.is_alive()
        assert len(events) == 2
        assert events[0].startswith("clip:")
        assert events[1] == "notify:vizreview"
    finally:
        server.shutdown_cleanly()
        thread.join(timeout=3)


def test_detach_after_submit_and_bad_content_length(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    payload_path = _make_session(tmp_path)
    server = ReviewServer(
        ServerConfig(
            payload_path=payload_path,
            mode="live",
            idle_ttl=30.0,
            notify=False,
            clipboard=False,
            shutdown_delay=0.5,
        )
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # Bad Content-Length on heartbeat and detach returns single 400 (no double response)
        for endpoint in ("/api/heartbeat", "/api/detach"):
            status, _, data = _request(
                server.port,
                "POST",
                endpoint,
                headers={
                    "X-VizReview-Token": server.token,
                    "Content-Length": "not-a-number",
                },
            )
            assert status == 400
            assert "error" in json.loads(data)

        # Submit then detach must report status=="submitted"
        status, _, _ = _request(
            server.port,
            "POST",
            "/api/submit",
            headers={"X-VizReview-Token": server.token, "Content-Type": "application/json"},
            body=json.dumps(_valid_r2_feedback()).encode("utf-8"),
        )
        assert status == 200

        status_d, _, data_d = _request(
            server.port,
            "POST",
            "/api/detach",
            headers={"X-VizReview-Token": server.token, "Content-Type": "application/json"},
            body=b"{}",
        )
        assert status_d == 200
        assert json.loads(data_d)["status"] == "submitted"
    finally:
        server.shutdown_cleanly()
        thread.join(timeout=3)
