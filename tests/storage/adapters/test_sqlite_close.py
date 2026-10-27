"""SQLite close must drain completed work even before its callbacks run (#825)."""

import asyncio
import gc
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from ppma.storage.adapters.sqlite import SqliteStateStore
from ppma.storage.ports.write import ConflictError


def test_close_drains_completed_future_before_its_discard_callback() -> None:
    # An event-loop timeout cannot stop the old non-yielding loop; bound it externally.
    script = """
import asyncio
import sqlite3
from ppma.storage.adapters.sqlite import SqliteEventLedger, SqliteStateStore

async def scenario():
    loop = asyncio.get_running_loop()
    for store in (SqliteEventLedger(), SqliteStateStore()):
        future = loop.create_future()
        future.set_result(None)
        store._inflight.add(future)
        # Queue the discard behind the cleanup task, as with a completion race.
        loop.call_soon(lambda s=store, f=future: loop.call_soon(s._inflight.discard, f))
        await store.close()
        assert not store._inflight
        try:
            store._conn.execute("SELECT 1")
        except sqlite3.ProgrammingError:
            pass
        else:
            raise AssertionError("connection not closed")

asyncio.run(scenario())
"""
    source = Path(__file__).resolve().parents[3] / "src"
    subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "PYTHONPATH": str(source)},
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.anyio
async def test_cancelled_caller_does_not_leave_the_worker_error_unretrieved() -> None:
    # A caller cancelled mid-write (a lane stopping) left the worker's ConflictError
    # unretrieved; the loop then reported it and failed an unrelated test (#1614).
    loop = asyncio.get_running_loop()
    reported: list[dict[str, Any]] = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: reported.append(context))
    store = SqliteStateStore()
    started, release = threading.Event(), threading.Event()

    def conflicting(_conn: Any) -> None:
        started.set()
        release.wait(5)
        raise ConflictError(expected=1, actual=2)

    try:
        caller = asyncio.create_task(store._run(conflicting))
        await asyncio.to_thread(started.wait, 5)
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller
        release.set()
        while store._inflight:
            await asyncio.sleep(0)
        await store.close()
        gc.collect()
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(previous)
    assert reported == []
