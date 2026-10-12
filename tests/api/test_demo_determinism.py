"""Two identical takes of a multi-event scenario record identical demo ledgers (PPMA#54)."""

import itertools
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import anyio
import pytest

from ppma_contracts.envelope import Kind, Message, Source
from tests.api.test_demo import DEMO, _ingest, _ledger, _post_clock, running_demo
from tests.api.test_demo_scenarios import register


async def quiesce(app: Any) -> None:
    """Wait until the take has no queued, running or unparked work."""
    generation = app.state.demo.current
    quiet = 0
    with anyio.fail_after(5):
        while quiet < 5:
            await anyio.sleep(0.005)
            busy = generation.runtime.busy(generation.clock.parked)
            quiet = 0 if busy else quiet + 1


class Director:
    """Plays beats with author-fixed message ids, waiting for quiescence after each one."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self._ids: Callable[[], int] = itertools.count(1).__next__

    def message(
        self,
        app_name: str,
        type_: str,
        at: str,
        payload: dict[str, Any],
        cause: str | None = None,
        *,
        number: int | None = None,
    ) -> Message:
        """An app event with an author-fixed id (``number`` pins it regardless of call order)."""
        return Message(
            id=f"01JY{number:022d}" if number is not None else f"01JZ{self._ids():022d}",
            kind=Kind.EVENT,
            type=type_,
            space=DEMO,
            source=Source(app=app_name, app_version="0.1.0"),
            occurred_at=datetime.fromisoformat(at),
            payload=payload,
            causation_id=cause,
        )

    async def send(
        self, app_name: str, type_: str, at: str, payload: dict[str, Any], cause: str | None = None
    ) -> None:
        message = self.message(app_name, type_, at, payload, cause)
        assert (await _ingest(self.app, DEMO, message)).status == 202
        await quiesce(self.app)

    async def clock(self, now: str) -> None:
        assert (await _post_clock(self.app, {"now": now})).status == 200
        await quiesce(self.app)

    async def command(self, type_: str) -> dict[str, Any]:
        entries = (await _ledger(self.app, limit=10000))["entries"]
        return next(
            row for row in reversed(entries) if row["kind"] == "command" and row["type"] == type_
        )

    async def outcome(self, issued: dict[str, Any], at: str, **payload: Any) -> None:
        await self.send(issued["target"], "command.outcome", at, payload, issued["command_id"])


async def take(root: Path) -> dict[str, Any]:
    async with running_demo(root) as app:
        await register(app)
        play = Director(app)
        await play.send(
            "health",
            "health.goal_set",
            "2026-10-12T06:00:00Z",
            {"goal_id": "g1", "measure": "weight_kg", "target": 70.0, "by": "2026-12-31"},
        )
        for hour in [12, 19]:
            await play.send(
                "diet",
                "diet.meal_logged",
                f"2026-10-12T{hour}:00:00Z",
                {"over_target": True, "kcal_est": 1100},
            )
        await play.clock("2026-10-13T12:40:00Z")
        await play.send(
            "diet",
            "diet.meal_logged",
            "2026-10-13T12:40:00Z",
            {"over_target": True, "kcal_est": 1650},
        )
        energy = await play.command("diet.energy_balance")
        result = {"intake": 9850, "target": 7600, "gap": 2250}
        await play.outcome(
            energy, "2026-10-13T12:40:00Z", status="executed", path="auto", result=result
        )
        duration = await play.command("workout.estimate_duration")
        projection = await play.command("health.project_weight")
        await play.outcome(
            duration,
            "2026-10-13T12:41:00Z",
            status="executed",
            path="auto",
            result={"minutes": 180},
        )
        await play.outcome(
            projection,
            "2026-10-13T12:41:00Z",
            status="executed",
            path="auto",
            result={"eta": "2027-01-10", "on_track": False},
        )
        slots = await play.command("calendar.find_free_slots")
        free = [
            {"start": f"2026-10-{day}T18:00:00Z", "end": f"2026-10-{day}T21:00:00Z"}
            for day in [13, 14, 15]
        ]
        await play.outcome(
            slots, "2026-10-13T12:42:00Z", status="executed", path="auto", result={"slots": free}
        )
        # S2: a held anomaly, an ignored ask, then one long jump across bounded reviews.
        await play.clock("2026-10-15T02:14:00Z")
        await play.send(
            "health",
            "health.anomaly_detected",
            "2026-10-15T02:14:00Z",
            {"kind": "irregular_rhythm", "severity": "warning", "episodes": []},
        )
        await play.clock("2026-10-15T07:00:00Z")
        ask = await play.command("ui.ask")
        await play.clock("2026-10-15T10:00:00Z")
        await play.outcome(ask, "2026-10-15T10:00:00Z", status="expired", path="asked")
        await play.clock("2026-10-16T12:00:00Z")
        return dict(await _ledger(app, limit=10000))


@pytest.mark.anyio
async def test_two_identical_takes_record_identical_ledgers(tmp_path: Path) -> None:
    first = await take(tmp_path / "one")
    second = await take(tmp_path / "two")
    assert first.pop("epoch") != second.pop("epoch")
    assert len(first["entries"]) > 100
    kinds = {entry["kind"] for entry in first["entries"]}
    assert {"event", "outcome", "decision", "command", "memory", "timer", "dispatch"} <= kinds
    for left, right in zip(first["entries"], second["entries"], strict=True):
        assert left == right
    assert first == second


async def concurrent_take(root: Path, order: tuple[int, ...]) -> dict[str, Any]:
    """Two apps answer PPMA's parallel queries at once; ``order`` is their arrival order."""
    async with running_demo(root) as app:
        await register(app)
        play = Director(app)
        await play.send(
            "health",
            "health.goal_set",
            "2026-10-12T06:00:00Z",
            {"goal_id": "g1", "measure": "weight_kg", "target": 70.0, "by": "2026-12-31"},
        )
        for at in ["2026-10-12T12:00:00Z", "2026-10-12T19:00:00Z"]:
            await play.send("diet", "diet.meal_logged", at, {"over_target": True, "kcal_est": 1100})
        await play.clock("2026-10-13T12:40:00Z")
        await play.send(
            "diet",
            "diet.meal_logged",
            "2026-10-13T12:40:00Z",
            {"over_target": True, "kcal_est": 1650},
        )
        energy = await play.command("diet.energy_balance")
        result = {"intake": 9850, "target": 7600, "gap": 2250}
        await play.outcome(
            energy, "2026-10-13T12:40:00Z", status="executed", path="auto", result=result
        )
        answers = [
            (
                await play.command("workout.estimate_duration"),
                {"minutes": 180},
            ),
            (
                await play.command("health.project_weight"),
                {"eta": "2027-01-10", "on_track": False},
            ),
        ]
        messages = [
            play.message(
                issued["target"],
                "command.outcome",
                "2026-10-13T12:40:00Z",
                {"status": "executed", "path": "auto", "result": value},
                issued["command_id"],
                number=index,
            )
            for index, (issued, value) in enumerate(answers)
        ]
        # The apps' posts race: one lands first, the other a few ms later, while PPMA is
        # already interpreting the first (no quiescence in between).
        for index in order:
            assert (await _ingest(app, DEMO, messages[index])).status == 202
            await anyio.sleep(0.01)
        await quiesce(app)
        return dict(await _ledger(app, limit=10000))


@pytest.mark.anyio
async def test_concurrent_app_outcomes_in_any_arrival_order_record_one_ledger(
    tmp_path: Path,
) -> None:
    first = await concurrent_take(tmp_path / "one", (0, 1))
    second = await concurrent_take(tmp_path / "two", (1, 0))
    first.pop("epoch"), second.pop("epoch")
    outcomes = [entry for entry in first["entries"] if entry["kind"] == "outcome"]
    assert len(outcomes) == 3
    for left, right in zip(first["entries"], second["entries"], strict=True):
        assert left == right
