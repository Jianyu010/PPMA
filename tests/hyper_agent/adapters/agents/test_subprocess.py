"""``run_subprocess``: a timeout or a cancelled caller never leaves the child running."""

import asyncio
import os
import time
from pathlib import Path

import pytest

from ppma.hyper_agent.adapters.agents._subprocess import Invocation, run_subprocess

# These integration checks use sh/sleep and POSIX process groups. Native Windows
# behavior is covered by test_windows_subprocess.py and a manual host smoke.
pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX shell/process-group tests")


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


async def _pid_from(pidfile: Path) -> int:
    for _ in range(100):
        if pidfile.exists() and pidfile.read_text().strip():
            return int(pidfile.read_text().strip())
        await asyncio.sleep(0.02)
    raise AssertionError("the child never wrote its pid")


def _sleeper(tmp_path: Path, *, timeout: float) -> tuple[Invocation, Path]:
    pidfile = tmp_path / "pid"
    call = Invocation(
        argv=("sh", "-c", f"echo $$ > {pidfile}; exec sleep 30"),
        stdin=b"",
        timeout=timeout,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        cwd=tmp_path,
    )
    return call, pidfile


@pytest.mark.anyio
async def test_a_timeout_kills_the_child(tmp_path: Path) -> None:
    call, pidfile = _sleeper(tmp_path, timeout=0.3)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        await run_subprocess(call)
    assert time.monotonic() - started < 5
    assert _gone(await _pid_from(pidfile))


@pytest.mark.anyio
async def test_a_cancelled_caller_kills_the_child(tmp_path: Path) -> None:
    call, pidfile = _sleeper(tmp_path, timeout=60)
    task = asyncio.create_task(run_subprocess(call))
    pid = await _pid_from(pidfile)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _gone(pid)


async def _gone_soon(pid: int) -> bool:
    """An orphaned grandchild is reaped by init a moment after it dies."""
    for _ in range(100):
        if _gone(pid):
            return True
        await asyncio.sleep(0.02)
    return False


@pytest.mark.anyio
async def test_a_timeout_kills_what_the_child_started_too(tmp_path: Path) -> None:
    # #164: a tool-using agent's grandchildren die with it (the whole process group is killed).
    pidfile = tmp_path / "pid"
    call = Invocation(
        argv=("sh", "-c", f"sleep 30 & echo $! > {pidfile}; wait"),
        stdin=b"",
        timeout=0.5,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        cwd=tmp_path,
    )
    with pytest.raises(TimeoutError):
        await run_subprocess(call)
    assert await _gone_soon(await _pid_from(pidfile))
