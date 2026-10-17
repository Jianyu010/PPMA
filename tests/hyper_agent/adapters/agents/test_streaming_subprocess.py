"""Bounded stdout consumption with real local Python children; no model or CLI login."""

import asyncio
import os
import sys
import tracemalloc
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents import _subprocess as process
from ppma.hyper_agent.adapters.agents.claude_code import _Transcript


@pytest.fixture(autouse=True)
def reaped_children(monkeypatch: pytest.MonkeyPatch) -> list[asyncio.subprocess.Process]:
    children: list[asyncio.subprocess.Process] = []
    launch = asyncio.create_subprocess_exec

    async def tracked(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        child = await launch(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", tracked)
    return children


def _call(tmp_path: Path, script: str, feed: Callable[[bytes], None]) -> process.Invocation:
    return process.Invocation(
        argv=(sys.executable, "-c", script),
        stdin=b"input",
        timeout=20,
        env=dict(os.environ),
        cwd=tmp_path,
        stdout_line=feed,
    )


@pytest.mark.anyio
async def test_large_lines_and_stderr_are_drained_with_bounded_tails(tmp_path: Path) -> None:
    sizes: list[int] = []
    call = _call(
        tmp_path,
        """
import sys
assert sys.stdin.buffer.read() == b'input'
sys.stderr.buffer.write(b'e' * 200000)
sys.stderr.flush()
sys.stdout.buffer.write(b'x' * 200000 + b'\\nlast')
""",
        lambda line: sizes.append(len(line)),
    )
    result = await process.run_subprocess(call)
    assert sizes == [200000, 4]
    assert result.stdout == (b"x" * (process.OUTPUT_TAIL - 5) + b"\nlast")
    assert result.stderr == b"e" * process.OUTPUT_TAIL
    assert result.returncode == 0


@pytest.mark.anyio
async def test_an_event_past_the_cap_is_dropped_and_the_stream_carries_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#514 review: an event past the cap is one the stream skips, not one that ends the ask.
    The child is not killed over it, and the events on either side still arrive (#372)."""
    monkeypatch.setattr(process, "MAX_STDOUT_LINE", 1024)
    lines: list[bytes] = []
    call = _call(
        tmp_path,
        """
import sys
sys.stdout.buffer.write(b'first\\n')
sys.stdout.buffer.write(b'x' * 2000 + b'\\n')
sys.stdout.buffer.flush()
sys.stdout.buffer.write(b'after\\n')
""",
        lines.append,
    )
    result = await asyncio.wait_for(process.run_subprocess(call), timeout=8)
    assert lines == [b"first", b"after"], (
        result.returncode,
        result.stdout[:100],
        result.stderr[:500],
    )
    assert result.dropped_events == 1
    assert len(result.stdout) <= process.OUTPUT_TAIL


@pytest.mark.anyio
async def test_an_oversized_event_that_ends_the_stream_is_dropped_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An event past the cap with no newline after it is dropped at exit, not delivered."""
    monkeypatch.setattr(process, "MAX_STDOUT_LINE", 1024)
    lines: list[bytes] = []
    call = _call(
        tmp_path,
        """
import sys
sys.stdout.buffer.write(b'first\\n')
sys.stdout.buffer.write(b'y' * 2000)
sys.stdout.buffer.flush()
""",
        lines.append,
    )
    result = await asyncio.wait_for(process.run_subprocess(call), timeout=8)
    assert lines == [b"first"]
    assert result.dropped_events == 1


@pytest.mark.anyio
async def test_a_dropped_event_is_never_buffered_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cap is what bounds the stream, so a dropped event must pass through, not accumulate:
    a 4 MiB event under a 64 KiB cap cannot show a peak that a retained copy would."""
    monkeypatch.setattr(process, "MAX_STDOUT_LINE", 64 * 1024)
    lines: list[bytes] = []
    call = _call(
        tmp_path,
        """
import sys
sys.stdout.buffer.write(b'first\\n')
sys.stdout.buffer.write(b'x' * (4 * 1024 * 1024) + b'\\n')
sys.stdout.buffer.flush()
sys.stdout.buffer.write(b'after\\n')
""",
        lines.append,
    )
    tracemalloc.start()
    try:
        result = await asyncio.wait_for(process.run_subprocess(call), timeout=15)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert lines == [b"first", b"after"]
    assert result.dropped_events == 1
    assert peak < 2 * 1024 * 1024, f"the dropped 4 MiB event was held: peak {peak}"


@pytest.mark.anyio
async def test_callback_failure_reaps_child(
    tmp_path: Path, reaped_children: list[asyncio.subprocess.Process]
) -> None:
    def fail(line: bytes) -> None:
        raise ValueError("parser failed")

    call = _call(
        tmp_path,
        """
import time
print('event', flush=True)
time.sleep(30)
""",
        fail,
    )
    with pytest.raises(ValueError, match="parser failed"):
        await asyncio.wait_for(process.run_subprocess(call), timeout=8)
    assert all(child.returncode is not None for child in reaped_children)


@pytest.mark.anyio
@pytest.mark.parametrize("cancel", [False, True])
async def test_streaming_timeout_and_cancellation_reap_child(
    tmp_path: Path, reaped_children: list[asyncio.subprocess.Process], cancel: bool
) -> None:
    from dataclasses import replace

    arrived = asyncio.Event()
    call = _call(
        tmp_path,
        """
import time
print('started', flush=True)
time.sleep(30)
""",
        lambda line: arrived.set(),
    )
    task = asyncio.create_task(process.run_subprocess(replace(call, timeout=2)))
    await asyncio.wait_for(arrived.wait(), timeout=5)
    if cancel:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        with pytest.raises(TimeoutError):
            await task
    assert all(child.returncode is not None for child in reaped_children)


@pytest.mark.anyio
async def test_peak_memory_does_not_grow_with_attachment_transcript(tmp_path: Path) -> None:
    async def peak(count: int) -> int:
        transcript = _Transcript()
        script = """
import json, sys
print(json.dumps({'type': 'assistant', 'message': {'content': [
    {'type': 'tool_use', 'id': 'read', 'name': 'Read', 'input': {'file_path': '/photo'}}]}}))
line = json.dumps({'type': 'user', 'message': {'content': [
    {'type': 'tool_result', 'tool_use_id': 'read', 'content': 'x' * (20 * 1024 * 1024)}]}})
for _ in range(COUNT):
    print(line)
print(json.dumps({'type': 'result', 'result': 'seen'}))
""".replace("COUNT", str(count))
        tracemalloc.start()
        try:
            result = await process.run_subprocess(_call(tmp_path, script, transcript.feed))
            measured = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert transcript.result == {"type": "result", "result": "seen"}
        assert transcript.opened == frozenset({"/photo"})
        assert len(result.stdout) <= process.OUTPUT_TAIL
        return measured

    one = await peak(1)
    four = await peak(4)
    assert four < one + 8 * 1024 * 1024
