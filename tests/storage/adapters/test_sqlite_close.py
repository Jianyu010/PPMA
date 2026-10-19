"""SQLite close must drain completed work even before its callbacks run (#825)."""

import os
import subprocess
import sys
from pathlib import Path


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
        if store._inflight:
            raise AssertionError("inflight work was not drained")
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
