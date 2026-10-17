"""The Bridge host process announces its port, serves it, and stops with its server."""

import json
import os
import subprocess
import sys
from pathlib import Path

import httpx

# A server that stops at once, the way a handled SIGINT or a failed startup leaves it, while its
# parent keeps the other end of the pipe open. The host must still exit by itself: PPMA's supervisor
# waits only five seconds for it before killing it.
STOPPED_SERVER = """
import asyncio

import uvicorn

from ppma_bridge import cli


async def serve(self, sockets=None):
    await asyncio.sleep(0.5)  # Long enough for the parent-stdin watcher to block on the pipe.
    self.should_exit = True


uvicorn.Server.serve = serve
raise SystemExit(cli.main())
"""


def test_the_host_exits_when_its_server_stops(tmp_path: Path) -> None:
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            STOPPED_SERVER,
            "serve",
            "--port",
            "0",
            "--data-dir",
            str(tmp_path / "bridge"),
            "--parent-stdin",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**os.environ, "PPMA_BRIDGE_TOKEN": "p" * 32, "PYTHONUTF8": "1"},
    )
    try:
        code = child.wait(timeout=20)
        errors = child.stderr.read() if child.stderr is not None else b""
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
    assert code == 0, errors.decode("utf-8", errors="replace")


def test_the_host_announces_the_port_it_bound(tmp_path: Path) -> None:
    """The supervisor learns the port from the child, over a pipe only the supervisor can read."""
    token = "announce-" + "t" * 16
    child = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "ppma_bridge.cli",
            "serve",
            "--port",
            "0",
            "--data-dir",
            str(tmp_path / "bridge"),
            "--parent-stdin",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={
            **os.environ,
            "PPMA_BRIDGE_TOKEN": "p" * 32,
            "PPMA_BRIDGE_ANNOUNCE": token,
            "PYTHONUTF8": "1",
        },
    )
    assert child.stdout is not None
    assert child.stdin is not None
    try:
        said = json.loads(child.stdout.readline())
        assert said["protocol"] == 1
        assert said["announce"] == token, "the announcement echoes the token of this start"
        with httpx.Client(trust_env=False, timeout=20) as client:
            health = client.get(
                f"http://127.0.0.1:{said['port']}/health",
                headers={"Authorization": "Bearer " + "p" * 32},
            )
        assert health.status_code == 200, "the announced port is the port the host serves"
        assert health.json() == {"protocol": 1}
        # The supervisor's own end: closing the pipe ends the host.
        child.stdin.close()
        assert child.wait(timeout=20) == 0
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
