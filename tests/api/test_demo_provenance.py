"""Item-grain command provenance through the real demo pipeline (PPMA#115).

S1 books evening runs and next week's tennis from specific memory items; each command's decision
must cite those items, and every cited ref must resolve to a ``memory`` entry's ``statement_id`` in
the same take.
"""

from pathlib import Path
from typing import Any

import pytest

from tests.api.test_demo import _post_clock, _wait_for, running_demo
from tests.api.test_demo_scenarios import command, event, outcome, register, send


def decision_of(entries: list[dict[str, Any]], issued: dict[str, Any]) -> dict[str, Any]:
    return next(
        row
        for row in entries
        if row["kind"] == "decision" and row["decision_id"] == issued["decision_id"]
    )


def memory_refs(entries: list[dict[str, Any]], decision: dict[str, Any]) -> list[str]:
    """Assert the decision cites at least one live statement, right after its state refs."""
    refs = [item["ref"] for item in decision["basis"] if item["kind"] == "memory"]
    assert refs, decision
    statements = {entry["statement_id"] for entry in entries if entry["kind"] == "memory"}
    assert set(refs) <= statements, sorted(set(refs) - statements)
    kinds = [item["kind"] for item in decision["basis"]]
    first = kinds.index("memory")
    assert kinds[first - 1] == "state"
    assert all(kind == "memory" for kind in kinds[first : first + len(refs)])
    return refs


async def book_evening_runs(app: Any) -> list[dict[str, Any]]:
    """S1 beats 5-6: three over-target meals drive three reversible evening runs."""
    await send(
        app,
        event(
            "health",
            "health.goal_set",
            "2026-10-12T06:00:00Z",
            {"goal_id": "g1", "measure": "weight_kg", "target": 70.0, "by": "2026-12-31"},
        ),
    )
    for hour in [12, 19]:
        await send(
            app,
            event(
                "diet",
                "diet.meal_logged",
                f"2026-10-12T{hour}:00:00Z",
                {"over_target": True, "kcal_est": 1100},
            ),
        )
    assert (await _post_clock(app, {"now": "2026-10-13T12:40:00Z"})).status == 200
    await send(
        app,
        event(
            "diet",
            "diet.meal_logged",
            "2026-10-13T12:40:00Z",
            {"over_target": True, "kcal_est": 1650},
        ),
    )
    energy = await command(app, "diet.energy_balance")
    await outcome(app, energy, {"intake": 9850, "target": 7600, "gap": 2250})
    duration = await command(app, "workout.estimate_duration")
    projection = await command(app, "health.project_weight")
    await outcome(app, duration, {"minutes": 180})
    await outcome(app, projection, {"eta": "2027-01-10", "on_track": False})
    slots = await command(app, "calendar.find_free_slots")
    await outcome(
        app,
        slots,
        {
            "slots": [
                {"start": f"2026-10-{day}T18:00:00Z", "end": f"2026-10-{day}T21:00:00Z"}
                for day in [13, 14, 15]
            ]
        },
    )
    return await _wait_for(
        app,
        lambda rows: (
            sum(
                row["kind"] == "command"
                and row["type"] == "calendar.add_block"
                and row["args"].get("title") == "Recovery run"
                for row in rows
            )
            == 3
        ),
    )


async def book_tennis(app: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """S1 beat 8-9: this week's meetings displace runs and PPMA offers tennis slots.

    The remembered Saturday slot and tennis partner are in memory, so the tennis booking must
    cite them alongside the user's pinned "meetings outrank workouts" rule.
    """
    for start in ["2026-09-26T14:00:00Z", "2026-10-03T14:00:00Z", "2026-10-10T14:00:00Z"]:
        end = start.replace("14:00", "15:30")
        await send(
            app,
            event(
                "workout",
                "workout.session_recorded",
                start,
                {"kind": "tennis", "start": start, "end": end, "partner": "Alex"},
            ),
        )
    await send(
        app,
        event(
            "calendar",
            "user.correction",
            "2026-10-13T06:00:00Z",
            {
                "text": "Meetings outrank workouts",
                "structured": {
                    "kind": "preference",
                    "rule": "meetings_outrank_workouts",
                    "app": "calendar",
                    "preference_id": "p1",
                },
            },
        ),
    )
    for identifier, day, owner in [
        ("wed-run", 14, "ppma"),
        ("thu-run", 15, "ppma"),
        ("user-run", 14, "user"),
    ]:
        await send(
            app,
            event(
                "calendar",
                "calendar.event_added",
                "2026-10-13T06:00:00Z",
                {
                    "event_id": identifier,
                    "title": "Recovery run",
                    "start": f"2026-10-{day}T19:00:00Z",
                    "end": f"2026-10-{day}T20:00:00Z",
                    "owner": owner,
                    "status": "tentative",
                },
            ),
        )
    await send(
        app,
        event(
            "mail",
            "mail.received",
            "2026-10-13T15:10:00Z",
            {
                "from": "dana@work.example",
                "subject": "Q4 planning",
                "body": "Booked a room",
                "thread_id": "q4",
                "invite": {
                    "title": "Q4 planning",
                    "start": "2026-10-14T18:30:00Z",
                    "end": "2026-10-14T20:00:00Z",
                },
            },
        ),
    )
    await send(
        app,
        event(
            "mail",
            "mail.received",
            "2026-10-13T15:10:00Z",
            {
                "from": "marco@work.example",
                "subject": "Client dinner confirmed",
                "body": "Client dinner confirmed, Thu 19:00 at Osteria Nord.",
                "thread_id": "dinner",
            },
        ),
    )
    query = await command(app, "calendar.find_free_slots")
    await outcome(
        app,
        query,
        {
            "slots": [
                {"start": "2026-10-17T12:00:00Z", "end": "2026-10-17T20:00:00Z"},
                {"start": "2026-10-18T12:00:00Z", "end": "2026-10-18T20:00:00Z"},
            ]
        },
    )
    entries = await _wait_for(
        app,
        lambda rows: any(
            row["kind"] == "command"
            and row["type"] == "calendar.add_block"
            and row["args"].get("title") == "Tennis singles"
            for row in rows
        ),
    )
    booked = next(
        row
        for row in reversed(entries)
        if row["kind"] == "command"
        and row["type"] == "calendar.add_block"
        and row["args"].get("title") == "Tennis singles"
    )
    return entries, booked


@pytest.mark.anyio
async def test_s1_command_decisions_cite_their_memory_items(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        await register(app)
        entries = await book_evening_runs(app)
        runs = [
            row
            for row in entries
            if row["kind"] == "command"
            and row["type"] == "calendar.add_block"
            and row["args"].get("title") == "Recovery run"
        ]
        for run in runs:
            assert memory_refs(entries, decision_of(entries, run))

    async with running_demo(tmp_path / "tennis") as app:
        await register(app)
        entries, tennis = await book_tennis(app)
        refs = memory_refs(entries, decision_of(entries, tennis))
        # The booking cites the remembered Saturday slot and the tennis partner, not only the rule.
        texts = {
            entry["text"]: entry["statement_id"] for entry in entries if entry["kind"] == "memory"
        }
        cited = {text for text, statement in texts.items() if statement in refs}
        assert "Plays tennis on Saturdays at 14:00" in cited
        assert "Usually plays tennis with Alex" in cited
