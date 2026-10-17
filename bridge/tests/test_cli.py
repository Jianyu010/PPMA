"""The Bridge host process finishes on its own once its server stops."""

import os
import subprocess
import sys
from pathlib import Path

# A server that stops at once, the way a handled SIGINT or a failed startup leaves it, while its
# parent keeps the other end of the pipe open. The host must still exit by itself: PPMA's supervisor
# waits only five seconds for it before killing it.
STOPPED_SERVER = """
import asyncio

import uvicorn

from ppma_bridge import cli


async def serve(self):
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
