"""Black-box performance budget contract tests (cold start <80ms, RSS <25MB)."""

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

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"

COLD_START_BUDGET_MS = 80.0
RSS_BUDGET_MB = 25.0


def _bin_cmd() -> list[str]:
    return shlex.split(os.environ.get("VIZREVIEW_BIN", "vizreview"))


def _read_rss_mb(pid: int) -> float:
    proc_status = Path(f"/proc/{pid}/status")
    if proc_status.is_file():
        for line in proc_status.read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                kb = int(line.split()[1])
                return kb / 1024.0
    out = subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)], text=True).strip()
    return int(out) / 1024.0


def test_worker_cold_start_and_rss_budgets(tmp_path: Path) -> None:
    payload = tmp_path / "r1.payload.json"
    shutil.copy(FIXTURES / "valid/architecture.payload.json", payload)

    env = dict(os.environ)
    env["TMPDIR"] = str(tmp_path)
    rt_dir = tmp_path / "vizreview"

    samples_ms: list[float] = []
    rss_samples_mb: list[float] = []

    for _ in range(3):
        # Clear any leftover runtime files between samples
        if rt_dir.is_dir():
            for f in rt_dir.glob("*.json"):
                f.unlink()

        t0 = time.perf_counter()
        proc = subprocess.Popen(
            [
                *_bin_cmd(),
                "_serve",
                "--payload",
                str(payload),
                "--idle-ttl",
                "15",
                "--no-notify",
                "--no-clipboard",
                "--prevalidated",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
        )
        try:
            deadline = time.monotonic() + 3.0
            ready = False
            while time.monotonic() < deadline:
                files = list(rt_dir.glob("*.json")) if rt_dir.is_dir() else []
                if files:
                    try:
                        rt = json.loads(files[0].read_text(encoding="utf-8"))
                        port = int(rt["port"])
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=0.5)
                        conn.request("GET", "/api/health", headers={"Host": f"127.0.0.1:{port}"})
                        resp = conn.getresponse()
                        resp.read()
                        conn.close()
                        if resp.status == 200:
                            ready = True
                            break
                    except Exception:
                        pass
                time.sleep(0.001)

            assert ready, "Worker failed to reach /api/health within 3s"
            samples_ms.append((time.perf_counter() - t0) * 1000.0)
            rss_samples_mb.append(_read_rss_mb(proc.pid))
        finally:
            with contextlib.suppress(OSError):
                os.kill(proc.pid, signal.SIGTERM)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=3.0)

    median_ms = sorted(samples_ms)[len(samples_ms) // 2]
    max_rss_mb = max(rss_samples_mb)
    assert median_ms < COLD_START_BUDGET_MS, (
        f"Median cold start {median_ms:.1f}ms exceeded {COLD_START_BUDGET_MS}ms "
        f"(samples={samples_ms})"
    )
    assert max_rss_mb < RSS_BUDGET_MB, (
        f"Worker RSS {max_rss_mb:.2f}MB exceeded {RSS_BUDGET_MB}MB (samples={rss_samples_mb})"
    )
