"""Cold history must not turn every hot prefix query into a full-space SQLite scan (#294)."""

import sqlite3

import pytest

from ppma.storage.adapters.sqlite import SqliteStateStore
from ppma.storage.ports.write import StateChange
from tests.storage.adapters.test_sqlite import _provenance


@pytest.mark.anyio
async def test_hot_prefix_uses_both_primary_key_bounds() -> None:
    connection = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
    queries: list[str] = []
    try:
        async with SqliteStateStore(connection=connection) as state:
            await state.commit(
                "s",
                [
                    StateChange("surface/entries/e1", {"hot": True}),
                    *(
                        StateChange(f"surface/evidence/e1/{i:05}", {"event_id": i})
                        for i in range(1000)
                    ),
                ],
                _provenance(),
            )
            connection.set_trace_callback(queries.append)
            rows = await state.list("s", prefix="surface/entries/")
            connection.set_trace_callback(None)
            assert [row.key for row in rows] == ["surface/entries/e1"]
            query = next(query for query in queries if query.startswith("SELECT key,"))
            plan = connection.execute(f"EXPLAIN QUERY PLAN {query}").fetchall()
            detail = " ".join(str(row[3]) for row in plan)
            assert "key>?" in detail
            assert "key<?" in detail
    finally:
        connection.close()


@pytest.mark.anyio
@pytest.mark.parametrize("prefix", ["a%_", "a\\", "a\U0010ffff", "\U0010ffff", "a\ud7ff"])
async def test_prefix_remains_literal_across_wildcards_and_unicode(prefix: str) -> None:
    keys = ("before", prefix, prefix + "/child", prefix + "suffix", "z-after")
    async with SqliteStateStore() as state:
        await state.commit("s", [StateChange(key, {}) for key in keys], _provenance())
        found = await state.list("s", prefix=prefix)
        assert [row.key for row in found] == sorted(key for key in keys if key.startswith(prefix))
