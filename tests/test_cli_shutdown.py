"""``ppma serve`` exits on SIGTERM even while an app holds its ``/stream`` open.

The desktop shell stops its sidecar with SIGTERM. Linked apps keep server-sent-event connections
open, and uvicorn waited for them forever, so the orphaned server kept the data directory's lock.
"""

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _serve(data_dir: Path, port: int) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            "ppma.cli",
            "serve",
            "--data-dir",
            str(data_dir),
            "--backup-dir",
            "none",
            "--agent",
            "fake",
            "--port",
            str(port),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={**os.environ, "PPMA_OWNER_TOKEN": "test-owner"},
    )


def _wait_ready(base: str, proc: subprocess.Popen[bytes]) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        assert proc.poll() is None, "the server exited during startup"
        try:
            httpx.get(f"{base}/app/", timeout=1)
            return
        except httpx.TransportError:
            time.sleep(0.1)
    pytest.fail("the server did not start")


def test_sigterm_exits_while_a_stream_is_open(tmp_path: Path) -> None:
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    proc = _serve(tmp_path / "data", port)
    try:
        _wait_ready(base, proc)
        with (
            httpx.Client(timeout=httpx.Timeout(5, read=None)) as client,
            client.stream(
                "GET",
                f"{base}/v0/spaces/me/stream",
                params={"app": "calendar"},
                headers={"Authorization": "Bearer dev"},
            ) as response,
        ):
            assert response.status_code == 200
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                pytest.fail("ppma serve kept running with an open /stream after SIGTERM")
        # Uvicorn re-raises the captured signal once it has shut down.
        assert proc.returncode in (0, -signal.SIGTERM)
        # The lock is released: a new server starts on the same data directory.
        again = _serve(tmp_path / "data", port)
        try:
            _wait_ready(base, again)
        finally:
            again.terminate()
            again.wait(timeout=15)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
