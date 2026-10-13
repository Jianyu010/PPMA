"""Scenario acceptance through the real API, intake, action, gate and commit path."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.manifest import AppManifest, ToolDecl, ToolEffect
from tests.api import helpers
from tests.api.test_demo import AUTH, DEMO, _ingest, _post_clock, _wait_for, running_demo


async def register(app: Any) -> None:
    tools = {
        "calendar": ["add_block", "find_free_slots", "update_block", "delete_block"],
        "diet": ["energy_balance"],
        "workout": ["estimate_duration"],
        "health": ["project_weight", "set_monitoring"],
        "megaentrance": [],
    }
    for name, names in tools.items():
        manifest = AppManifest(
            app=name,
            version="0.1.0",
            display_name=name,
            tools=tuple(
                ToolDecl(
                    name=f"{name}.{tool}",
                    description=tool,
                    input_schema={},
                    effect=ToolEffect.NONE,
                    reversible=True,
                )
                for tool in names
            ),
        )
        response = await helpers.request(
            app,
            "PUT",
            f"/v0/apps/{name}/manifest",
            headers={**AUTH, "content-type": "application/json"},
            body=helpers.json_body(manifest.model_dump(mode="json")),
        )
        assert response.status == 200


def event(
    app: str, type_: str, at: str, payload: dict[str, Any], causation: str | None = None
) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type=type_,
        space=DEMO,
        source=Source(app=app, app_version="0.1.0"),
        occurred_at=datetime.fromisoformat(at),
        payload=payload,
        causation_id=causation,
    )


async def send(app: Any, message: Message) -> None:
    assert (await _ingest(app, DEMO, message)).status == 202
    await _wait_for(
        app,
        lambda entries: any(
            entry["kind"] == "decision" and entry["trigger"]["ref"] == message.id
            for entry in entries
        ),
    )


async def command(app: Any, type_: str) -> dict[str, Any]:
    entries = await _wait_for(
        app, lambda rows: any(row["kind"] == "command" and row["type"] == type_ for row in rows)
    )
    return next(
        row for row in reversed(entries) if row["kind"] == "command" and row["type"] == type_
    )


async def outcome(app: Any, issued: dict[str, Any], value: dict[str, Any]) -> None:
    await send(
        app,
        event(
            issued["target"],
            "command.outcome",
            "2026-10-13T12:40:00Z",
            {"status": "executed", "path": "auto", "result": value},
            issued["command_id"],
        ),
    )


@pytest.mark.anyio
async def test_third_reported_over_target_meal_queries_apps_before_recovery(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        await register(app)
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
        assert datetime.fromisoformat(energy["args"]["from"]).tzinfo == UTC
        await outcome(app, energy, {"intake": 9850, "target": 7600, "gap": 2250})
        duration = await command(app, "workout.estimate_duration")
        assert duration["args"]["kcal"] == 2250
        projection = await command(app, "health.project_weight")
        assert projection["args"] == {"goal_kg": 70.0, "by": "2026-12-31"}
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
        notification = await command(app, "ui.notify")
        assert notification["target"] == "megaentrance"
        assert notification["args"]["severity"] == "info"
        assert "~2,250 kcal behind, about 3 h of running" in notification["args"]["body"]
        entries = await _wait_for(
            app,
            lambda rows: (
                sum(
                    row["kind"] == "command" and row["type"] == "calendar.add_block" for row in rows
                )
                == 3
            ),
        )
        blocks = [
            row
            for row in entries
            if row["kind"] == "command" and row["type"] == "calendar.add_block"
        ]
        assert all(row["args"]["owner"] == "ppma" for row in blocks)
        assert all(row["args"]["status"] == "tentative" for row in blocks)


@pytest.mark.anyio
async def test_anomaly_is_held_until_wake_then_ignored_ask_escalates(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        await register(app)
        assert (await _post_clock(app, {"now": "2026-10-15T02:14:00Z"})).status == 200
        await send(
            app,
            event(
                "health",
                "health.anomaly_detected",
                "2026-10-15T02:14:00Z",
                {"kind": "irregular_rhythm", "severity": "warning", "episodes": []},
            ),
        )
        entries = await _wait_for(app, lambda rows: any(row["kind"] == "timer" for row in rows))
        assert not any(row["kind"] == "command" for row in entries)
        assert (await _post_clock(app, {"now": "2026-10-15T07:00:00Z"})).status == 200
        ask = await command(app, "ui.ask")
        assert ask["expires_at"] == "2026-10-15T10:00:00+00:00"
        assert "Talk to a doctor" in ask["args"]["options"]
        assert (await _post_clock(app, {"now": "2026-10-15T10:00:00Z"})).status == 200
        await send(
            app,
            event(
                "megaentrance",
                "command.outcome",
                "2026-10-15T10:00:00Z",
                {"status": "expired", "path": "asked"},
                ask["command_id"],
            ),
        )
        monitoring = await command(app, "health.set_monitoring")
        assert monitoring["args"] == {"level": "high", "until": "2026-10-20T10:00:00+00:00"}


@pytest.mark.anyio
async def test_pinned_meeting_rule_replans_only_ppma_blocks_and_queries_weekend(
    tmp_path: Path,
) -> None:
    async with running_demo(tmp_path) as app:
        await register(app)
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
        assert query["args"]["min_minutes"] == 180
        entries = await _wait_for(
            app,
            lambda rows: (
                sum(
                    row["kind"] == "command" and row["type"] == "calendar.delete_block"
                    for row in rows
                )
                == 2
            ),
        )
        deleted = {
            row["args"]["event_id"]
            for row in entries
            if row["kind"] == "command" and row["type"] == "calendar.delete_block"
        }
        assert deleted == {"wed-run", "thu-run"}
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
        ask = await command(app, "ui.ask")
        assert ask["target"] == "megaentrance"
        assert ask["args"]["options"] == ["Sat 14:00", "Sun 15:00"]


@pytest.mark.anyio
async def test_ignored_watch_runs_bounded_reviews_every_twelve_hours(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        await register(app)
        await _post_clock(app, {"now": "2026-10-15T02:14:00Z"})
        await send(
            app,
            event(
                "health",
                "health.anomaly_detected",
                "2026-10-15T02:14:00Z",
                {"kind": "irregular_rhythm", "severity": "warning", "episodes": []},
            ),
        )
        await _post_clock(app, {"now": "2026-10-15T07:00:00Z"})
        ask = await command(app, "ui.ask")
        await _post_clock(app, {"now": "2026-10-15T10:00:00Z"})
        await send(
            app,
            event(
                "megaentrance",
                "command.outcome",
                "2026-10-15T10:00:00Z",
                {"status": "expired", "path": "asked"},
                ask["command_id"],
            ),
        )
        high = await command(app, "health.set_monitoring")
        await send(
            app,
            event(
                "health",
                "command.outcome",
                "2026-10-15T10:00:00Z",
                {"status": "executed", "path": "auto", "result": {}},
                high["command_id"],
            ),
        )
        brief = await command(app, "ui.deliver_brief")
        assert brief["target"] == "megaentrance"
        assert brief["confidence"] == 0.97
        await _post_clock(app, {"now": "2026-10-15T22:00:00Z"})
        # The re-check still runs on the next timer, but a same-finding run updates memory
        # quietly: a second completed review dispatch, yet still only one brief in the feed.
        entries = await _wait_for(
            app,
            lambda rows: (
                sum(
                    row["kind"] == "dispatch"
                    and row["status"] == "completed"
                    and row["title"] == "Review the health app's recent observations"
                    for row in rows
                )
                >= 2
            ),
        )
        briefs = [
            row for row in entries if row["kind"] == "command" and row["type"] == "ui.deliver_brief"
        ]
        assert len(briefs) == 1
        quiet = [
            row for row in entries if row["kind"] == "dispatch" and row["status"] == "completed"
        ]
        assert any(row["summary"] == "Re-check found no new findings" for row in quiet)


@pytest.mark.anyio
async def test_a_completed_window_surfaces_one_brief_then_the_all_clear(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        await register(app)
        await _post_clock(app, {"now": "2026-10-15T02:14:00Z"})
        await send(
            app,
            event(
                "health",
                "health.anomaly_detected",
                "2026-10-15T02:14:00Z",
                {"kind": "irregular_rhythm", "severity": "warning", "episodes": []},
            ),
        )
        await _post_clock(app, {"now": "2026-10-15T07:00:00Z"})
        ask = await command(app, "ui.ask")
        await _post_clock(app, {"now": "2026-10-15T10:00:00Z"})
        await send(
            app,
            event(
                "megaentrance",
                "command.outcome",
                "2026-10-15T10:00:00Z",
                {"status": "expired", "path": "asked"},
                ask["command_id"],
            ),
        )
        high = await command(app, "health.set_monitoring")
        await send(
            app,
            event(
                "health",
                "command.outcome",
                "2026-10-15T10:00:00Z",
                {"status": "executed", "path": "auto", "result": {}},
                high["command_id"],
            ),
        )
        await command(app, "ui.deliver_brief")
        # Cross the rest of the five-day window: the re-checks find nothing new and stay quiet.
        await _post_clock(app, {"now": "2026-10-20T10:30:00Z"})
        await send(
            app,
            event(
                "health",
                "health.monitoring_completed",
                "2026-10-20T10:30:00Z",
                {
                    "episodes": 0,
                    "kind": "irregular_rhythm",
                    "from": "2026-10-15T10:00:00Z",
                    "to": "2026-10-20T10:00:00Z",
                },
            ),
        )
        entries = await _wait_for(
            app,
            lambda rows: any(
                row["kind"] == "command"
                and row["type"] == "ui.notify"
                and row["args"]["title"] == "All clear"
                for row in rows
            ),
        )
        review_briefs = [
            row
            for row in entries
            if row["kind"] == "command"
            and row["type"] == "ui.deliver_brief"
            and row["args"]["title"] == "Review the health app's recent observations"
        ]
        assert len(review_briefs) <= 2
        completed = [
            row
            for row in entries
            if row["kind"] == "dispatch"
            and row["status"] == "completed"
            and row["title"] == "Review the health app's recent observations"
        ]
        assert len(completed) >= 3


@pytest.mark.anyio
async def test_cli_fixture_file_runs_real_intake_and_action_without_hashes(tmp_path: Path) -> None:
    fixtures = Path(__file__).resolve().parents[2] / "examples/request-fixtures.json"
    async with running_demo(tmp_path, fixtures=fixtures) as app:
        await register(app)
        await send(
            app,
            event(
                "megaentrance",
                "user.request",
                "2026-10-13T06:00:00Z",
                {"text": "Please keep track of this"},
            ),
        )
        issued = await command(app, "ui.notify")
        assert issued["target"] == "megaentrance"
        assert issued["confidence"] == 0.97
        response = await helpers.request(
            app, "GET", f"/v0/spaces/demo/decisions/{issued['decision_id']}/explain", headers=AUTH
        )
        assert response.status == 200
