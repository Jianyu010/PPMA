"""The read-only ``workers`` block of ``/_local/status`` (ADR-0041 point 10, #918)."""

import ast
import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import ppma.runtime.observe.workers as module
from ppma.core.workers import (
    MessageKind,
    Partition,
    PendingInput,
    TranscriptMessage,
    WorkerRecord,
    WorkerStatus,
    track_key,
    worker_delta,
)
from ppma.core.workers.stats import STATS_KEY
from ppma.runtime.observe.workers import WorkersReport
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance, StateRecord
from ppma.storage.ports.write import StateChange
from ppma_contracts.flow import Sensitivity

NOW = datetime(2026, 10, 21, 8, 0, tzinfo=UTC)
SPACE = "me"


def _worker(key: str, status: WorkerStatus, watermark: int, pending: int = 0) -> WorkerRecord:
    return WorkerRecord(
        key=key,
        partition=Partition(space=SPACE, labels=(Sensitivity.GENERAL,), engine="roster"),
        transcript=(TranscriptMessage(kind=MessageKind.BASE, text="base"),),
        watermark=watermark,
        created_at=NOW,
        last_input_at=NOW,
        status=status,
        running="d1" if status is not WorkerStatus.IDLE else None,
        pending=tuple(
            PendingInput(decision_id=f"dec{i}", request={}, at=NOW) for i in range(pending)
        ),
    )


def test_the_block_is_zeros_with_no_worker() -> None:
    async def scenario() -> None:
        report = WorkersReport(InMemoryStateStore(clock=lambda: NOW), enabled=True)
        block = await report.snapshot(SPACE, None)
        assert block["enabled"] is True
        assert block["live"] == {"idle": 0, "running": 0, "pending": 0}
        assert block["pending_inputs"] == 0
        assert block["retired_today"] == block["archived_today"] == 0
        assert block["compactions"] == {"size": 0, "revival": 0}
        assert block["resets"] == {
            "model": 0,
            "trust": 0,
            "clearance": 0,
            "partition": 0,
            "drift": 0,
        }
        assert block["routing"] == {"app_id": 0, "link": 0, "fresh": 0, "conflict": 0}
        assert block["track"] == {"length": 0, "tokens": 0}
        assert block["oldest_watermark"] == {"behind": 0, "age_s": None}
        assert block["mission_cache"] == {
            "read_tokens": 0,
            "write_tokens": 0,
            "unreported": {"read": 0, "write": 0},
        }
        off = await WorkersReport(InMemoryStateStore(), enabled=False).snapshot(SPACE, None)
        assert off["enabled"] is False

    asyncio.run(scenario())


def test_the_block_counts_workers_stats_the_track_and_mission_cache_tokens() -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=lambda: NOW)
        changes = [
            worker_delta(_worker("code://a/1", WorkerStatus.IDLE, 2)),
            worker_delta(_worker("code://a/2", WorkerStatus.PENDING, 3, pending=2)),
        ]
        values = {delta.key: delta.value for delta in changes}
        values[track_key(3)] = {"text": "x" * 40, "sources": []}
        values[STATS_KEY] = {
            "routing": {"app_id": 2, "fresh": 1},
            "resets": {"drift": 1, "model": 4, "trust": 2},
            "compactions": {"size": 2},
            "retired": {NOW.date().isoformat(): 1, "2026-10-01": 4},
            "archived": {NOW.date().isoformat(): 3},
        }
        for _ in range(5):
            await state.commit(
                SPACE,
                tuple(StateChange(key, value) for key, value in values.items()),
                CommitProvenance(actor="test", trigger="t", decision_id=None, basis=(), at=NOW),
            )
        tally = {
            "tasks": {
                "mission.run": {
                    "cache_read_tokens": 900,
                    "cache_write_tokens": 100,
                    "cache_read_unreported": 1,
                    "cache_write_unreported": 2,
                }
            }
        }
        report = WorkersReport(state, enabled=True, clock=lambda: NOW + timedelta(seconds=30))
        block = await report.snapshot(SPACE, tally)
        assert block["live"] == {"idle": 1, "running": 0, "pending": 1}
        assert block["pending_inputs"] == 2
        assert block["routing"] == {"app_id": 2, "link": 0, "fresh": 1, "conflict": 0}
        assert block["resets"]["drift"] == 1
        assert block["resets"]["model"] == 4, "a model reset is counted (#1006)"
        assert block["resets"]["trust"] == 2, "a trust reset is counted (#1006)"
        assert block["compactions"]["size"] == 2
        assert (block["retired_today"], block["archived_today"]) == (1, 3)
        assert block["track"] == {"length": 1, "tokens": 10}
        assert block["oldest_watermark"] == {"behind": 3, "age_s": 30.0}
        assert block["mission_cache"] == {
            "read_tokens": 900,
            "write_tokens": 100,
            "unreported": {"read": 1, "write": 2},
        }

    asyncio.run(scenario())


def test_the_report_has_no_write_port() -> None:
    tree = ast.parse(Path(module.__file__).read_text())
    imported = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    } | {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert not any(
        name.startswith(("ppma.storage.ports.write", "ppma.core.commit")) for name in imported
    )


def test_a_poll_at_an_unchanged_version_reads_no_state_again() -> None:
    class Counting(InMemoryStateStore):
        lists = 0

        async def list(self, space: str, *, prefix: str = "") -> Sequence[StateRecord]:
            Counting.lists += 1
            return await super().list(space, prefix=prefix)

    async def scenario() -> None:
        state = Counting(clock=lambda: NOW)
        report = WorkersReport(state, enabled=True)
        await report.snapshot(SPACE, None)
        reads = Counting.lists
        await report.snapshot(SPACE, None)
        assert Counting.lists == reads

    asyncio.run(scenario())


def test_only_the_newest_spaces_scans_are_kept() -> None:
    from ppma.runtime.observe.workers import SCANS_KEPT

    async def scenario() -> None:
        report = WorkersReport(InMemoryStateStore(clock=lambda: NOW), enabled=True)
        for n in range(SCANS_KEPT + 5):
            await report.snapshot(f"space{n}", None)
        assert len(report._scans) == SCANS_KEPT
        assert f"space{SCANS_KEPT + 4}" in report._scans

    asyncio.run(scenario())
