"""Surface growth cohorts (#953): size per day, created/changed per level, trims, the trigger."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.core.surface.size import SIZE_KEY, complete_record
from ppma.runtime.observe.surface import SurfaceGrowth
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma.storage.adapters.sqlite import SqliteStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange, StateStore

NOW = datetime(2026, 10, 21, 12, tzinfo=UTC)
BASE = 1000


class Clock:
    def __init__(self) -> None:
        self.at = NOW

    def __call__(self) -> datetime:
        return self.at


async def put(state: StateStore, key: str, value: dict[str, Any]) -> None:
    provenance = CommitProvenance(actor="test", trigger="t", decision_id=None, basis=(), at=NOW)
    await state.commit("me", [StateChange(key=key, value=value)], provenance)


async def decide(state: StateStore, decision_id: str, *refs: Any) -> None:
    basis = [
        ref if isinstance(ref, dict) else {"kind": "size", "ref": ref, "note": ""} for ref in refs
    ]
    basis.append({"kind": "memory", "ref": "entry-1", "note": ""})
    await put(state, f"decisions/{decision_id}", {"kind": "update_state", "basis": basis})


def growth(
    before: int,
    level: int,
    after: int,
    created: int,
    changed: int,
    *,
    model_created: int | None = None,
    new_reason: int = 0,
) -> str:
    """A creating framing's ``size`` ref; ``model_created`` defaults to ``created``."""
    model = created if model_created is None else model_created
    return (
        f"before={before} level={level} after={after} created={created} changed={changed} "
        f"model_created={model} new_reason={new_reason}"
    )


@pytest.mark.anyio
async def test_daily_size_levels_trims_and_trigger() -> None:
    clock = Clock()
    state = InMemoryStateStore(clock=clock)
    clock.at = NOW - timedelta(days=5)  # before the window: only the latest size reads it
    await decide(state, "d0", growth(100, 0, 200, 3, 0))
    clock.at = NOW - timedelta(days=1, hours=2)
    await decide(state, "d1", growth(200, 0, 400, 2, 1))
    clock.at = NOW - timedelta(days=1, hours=1)
    await decide(state, "d2", growth(400, 0, 600, 1, 1))
    clock.at = NOW - timedelta(hours=3)
    await decide(state, "d3", growth(600, 1, 1100, 1, 3))
    clock.at = NOW - timedelta(hours=2)
    await decide(state, "d4", "before=1100 after=700 threshold=1000")
    await put(state, SIZE_KEY, complete_record(700, clock.at))
    clock.at = NOW - timedelta(hours=1)
    await decide(state, "d5", growth(700, 1, 750, 0, 2))
    clock.at = NOW + timedelta(hours=1)  # after ``now``: not yet seen
    await decide(state, "d6", growth(750, 1, 9000, 9, 0))

    report = await SurfaceGrowth(state, clock=lambda: NOW, base=BASE).snapshot("me", days=3)

    assert [day["date"] for day in report["daily"]] == ["2026-10-19", "2026-10-20", "2026-10-21"]
    empty, yesterday, today = report["daily"]
    assert empty["last_size"] is None
    assert empty["proposals"] == 0
    assert empty["add_share"] is None
    assert (yesterday["last_size"], yesterday["max_size"]) == (600, 600)
    assert (yesterday["created"], yesterday["changed"]) == (3, 2)
    assert yesterday["levels"] == [
        {
            "level": 0,
            "proposals": 2,
            "created": 3,
            "changed": 2,
            "model_created": 3,
            "new_reason": 0,
            "add_share": 0.6,
            "new_share": 0.0,
        }
    ]
    assert (today["last_size"], today["max_size"]) == (750, 1100)
    assert report["daily"][1]["trims"] == []
    assert today["levels"] == [
        {
            "level": 1,
            "proposals": 2,
            "created": 1,
            "changed": 5,
            "model_created": 1,
            "new_reason": 0,
            "add_share": 1 / 6,
            "new_share": 0.0,
        }
    ]
    assert today["trims"] == [
        {
            "at": (NOW - timedelta(hours=2)).isoformat(),
            "before": 1100,
            "after": 700,
            "threshold": 1000,
        }
    ]
    totals = report["totals"]
    assert (totals["created"], totals["changed"], totals["proposals"]) == (4, 7, 4)
    assert (totals["model_created"], totals["new_reason"], totals["new_share"]) == (4, 0, 0.0)
    assert [row["level"] for row in totals["levels"]] == [0, 1]
    assert (totals["last_size"], totals["max_size"], len(totals["trims"])) == (750, 1100, 1)
    current = report["current"]
    assert current["size"] == 750
    assert current["level"] == 1  # 750 passed 50% of the base, not 100%
    assert current["sticks"] == [500, 1000]
    assert current["last_trim_after"] == 700
    assert current["trigger"] == 1400  # #1279: twice what the trim left, over the base
    assert report["malformed"] == 0
    assert "entry-1" not in str(report)


@pytest.mark.anyio
async def test_the_new_reason_share_per_level_and_in_the_totals() -> None:
    """#697: of the entries a model created, the share justified with ``new:`` per level."""
    clock = Clock()
    state = InMemoryStateStore(clock=clock)
    clock.at = NOW - timedelta(hours=2)
    await decide(state, "d1", growth(0, 2, 300, 3, 1, new_reason=2))
    clock.at = NOW - timedelta(hours=1)
    await decide(state, "d2", "before=300 level=2 after=400 created=2 changed=0")  # legacy ref
    clock.at = NOW
    await decide(state, "d3", growth(400, 1, 600, 4, 0, model_created=1, new_reason=1))

    report = await SurfaceGrowth(state, clock=lambda: NOW, base=BASE).snapshot("me", days=1)
    (today,) = report["daily"]
    assert (today["model_created"], today["new_reason"], today["new_share"]) == (4, 3, 3 / 4)
    rows = {row["level"]: row for row in today["levels"]}
    assert rows[1]["new_share"] == 1.0
    assert rows[2]["new_share"] == 2 / 3
    assert report["totals"]["new_share"] == 3 / 4


@pytest.mark.anyio
async def test_a_ref_without_the_admission_counts_reports_no_share_not_zero() -> None:
    clock = Clock()
    state = InMemoryStateStore(clock=clock)
    await decide(state, "d1", "before=0 level=1 after=200 created=1 changed=0")
    # Half the pair is not the measure: a ref carrying one count counts neither.
    clock.at = NOW
    await decide(state, "d2", "before=200 level=1 after=300 created=1 changed=0 model_created=1")
    report = await SurfaceGrowth(state, clock=lambda: NOW, base=BASE).snapshot("me", days=1)
    (today,) = report["daily"]
    assert (today["proposals"], today["created"]) == (2, 2)
    assert (today["model_created"], today["new_reason"]) == (0, 0)
    assert today["new_share"] is None
    assert today["levels"][0]["new_share"] is None


@pytest.mark.anyio
async def test_trigger_moves_and_skipped_trim() -> None:
    clock = Clock()
    state = InMemoryStateStore(clock=clock)
    await decide(state, "d1", "before=2000 threshold=1000")  # a trim that changed nothing
    await put(state, SIZE_KEY, complete_record(2000, NOW))
    report = await SurfaceGrowth(state, clock=lambda: NOW, base=BASE).snapshot("me", days=1)
    (today,) = report["daily"]
    assert today["trims"] == [
        {"at": NOW.isoformat(), "before": 2000, "after": None, "threshold": 1000}
    ]
    # The skipped trim left the surface at what it measured.
    assert (today["last_size"], today["max_size"]) == (2000, 2000)
    assert report["current"]["trigger"] == 4000  # #1279: twice what the trim left
    assert report["current"]["size"] == 2000
    assert report["current"]["level"] == 2


@pytest.mark.anyio
async def test_malformed_refs_are_counted_not_raised() -> None:
    clock = Clock()
    state = InMemoryStateStore(clock=clock)
    await decide(
        state,
        "d1",
        "before=1 level=x after=2 created=0 changed=0",
        "before=1 after=2",
        "garbage",
        "before=\u00b2 level=0 after=2 created=0 changed=0",
        "before=1 before=2 level=0 after=2 created=0 changed=0",
        {"kind": "size", "ref": 7},
        growth(10, 0, 20, 1, 0),
    )
    await put(state, "decisions/d2", {"kind": "noop", "basis": "not a list"})
    await put(state, SIZE_KEY, {"after": "big"})
    report = await SurfaceGrowth(state, clock=lambda: NOW, base=BASE).snapshot("me", days=1)
    assert report["malformed"] == 6
    assert report["totals"]["created"] == 1
    assert report["current"]["trigger"] == BASE
    assert report["current"]["last_trim_after"] is None


@pytest.mark.anyio
async def test_days_bounds_and_empty_space() -> None:
    growth_report = SurfaceGrowth(InMemoryStateStore(), clock=lambda: NOW)
    for days in (0, 367):
        with pytest.raises(ValueError, match="days"):
            await growth_report.snapshot("me", days=days)
    report = await growth_report.snapshot("me")
    assert len(report["daily"]) == 7
    assert report["current"]["size"] is None
    assert report["current"]["level"] is None
    assert report["current"]["trigger"] == report["current"]["base"]


@pytest.mark.anyio
async def test_sqlite_reopen_and_utc_boundary(tmp_path: Path) -> None:
    path = tmp_path / "growth.sqlite"
    clock = Clock()
    clock.at = NOW.replace(hour=0) - timedelta(microseconds=1)
    state = SqliteStateStore(path, clock=clock)
    await decide(state, "d1", growth(0, 0, 100, 4, 0))
    await state.close()
    clock.at = NOW
    state = SqliteStateStore(path, clock=clock)
    try:
        await decide(state, "d2", growth(100, 0, 150, 0, 2))
        report = await SurfaceGrowth(state, clock=lambda: NOW, base=BASE).snapshot("me", days=2)
        assert [day["last_size"] for day in report["daily"]] == [100, 150]
        assert [day["created"] for day in report["daily"]] == [4, 0]
        assert report["current"]["size"] == 150
    finally:
        await state.close()


@pytest.mark.anyio
async def test_trim_before_is_the_peak() -> None:
    clock = Clock()
    state = InMemoryStateStore(clock=clock)
    clock.at = NOW - timedelta(hours=2)
    await decide(state, "d1", growth(100, 0, 300, 2, 0))
    clock.at = NOW - timedelta(hours=1)  # grew through commits that record no size, then trimmed
    await decide(state, "d2", "before=1500 after=400 threshold=1000")
    report = await SurfaceGrowth(state, clock=lambda: NOW, base=BASE).snapshot("me", days=1)
    (today,) = report["daily"]
    assert (today["last_size"], today["max_size"]) == (400, 1500)
