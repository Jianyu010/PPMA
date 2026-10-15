"""Regression tests for reviewed demo-path defects (clock order, ids, phases, attention)."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio
import pytest

from ppma.core.memory.hub import Hub
from ppma.core.memory.surface import DEFAULT_SURFACE_POLICIES
from ppma_contracts.ingest import MessageBatch
from tests.api import helpers
from tests.api.test_demo import _post_clock, _wait_for, running_demo
from tests.api.test_demo_scenarios import command, event, register, send

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


async def _wait_for_memory(
    app: Any, event_id: str, *, timeout: float = 5.0
) -> list[dict[str, Any]]:
    """Poll committed memory until an item carries a replica from ``event_id``."""
    state = app.state.demo.current.views._state
    with anyio.fail_after(timeout):
        while True:
            records = await state.list("demo", prefix="memory/items/")
            items = [
                dict(record.value)
                for record in records
                if any(replica["event_id"] == event_id for replica in record.value["replicas"])
            ]
            if items:
                return items
            await anyio.sleep(0.02)


@pytest.mark.anyio
async def test_a_big_jump_runs_held_work_at_its_own_due_time(tmp_path: Path) -> None:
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
        await _wait_for(app, lambda rows: any(row["kind"] == "timer" for row in rows))
        # One move past the wake hour, landing while the notify and ask can still be seen.
        assert (await _post_clock(app, {"now": "2026-10-15T07:30:00Z"})).status == 200
        notify = await command(app, "ui.notify")
        ask = await command(app, "ui.ask")
        assert notify["args"]["title"] == "Rhythm watch"
        assert notify["args"]["severity"] == "warning"
        # Held work ran when its hold timer was due (07:00), not at the jump target.
        assert notify["at"] == "2026-10-15T07:00:00+00:00"
        assert notify["expires_at"] == "2026-10-15T08:00:00+00:00"
        assert ask["at"] == "2026-10-15T07:00:00+00:00"
        ref = "expiry:" + ask["command_id"]
        # Then one move past the ask deadline and its expiry grace.
        assert (await _post_clock(app, {"now": "2026-10-16T12:00:00Z"})).status == 200

        def silence(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
            return next(
                (
                    row
                    for row in rows
                    if row["kind"] == "decision" and any(b["ref"] == ref for b in row["basis"])
                ),
                None,
            )

        expired = silence(await _wait_for(app, lambda rows: silence(rows) is not None))
        assert expired is not None
        # PPMA's own expiry for the ask ran at its deadline plus grace.
        assert expired["at"] == "2026-10-15T10:01:00+00:00"


@pytest.mark.anyio
async def test_a_jump_past_held_works_deadlines_withholds_it_instead_of_sending_it_stale(
    tmp_path: Path,
) -> None:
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
        await _wait_for(app, lambda rows: any(row["kind"] == "timer" for row in rows))
        # The apps land on the 16th: a 07:00 notify (08:00) and ask (10:00) would arrive expired.
        assert (await _post_clock(app, {"now": "2026-10-16T12:00:00Z"})).status == 200
        rows = await _wait_for(
            app,
            lambda rows: any(
                row["kind"] == "decision" and "not issued" in row["rationale"] for row in rows
            ),
        )
        held = next(
            row for row in rows if row["kind"] == "decision" and "not issued" in row["rationale"]
        )
        assert held["at"] == "2026-10-15T07:00:00+00:00"
        assert "ui.ask for megaentrance expired at 2026-10-15T10:00:00+00:00" in held["rationale"]
        assert not [row for row in rows if row["kind"] == "command" and row["type"] == "ui.ask"]


async def ignored_watch_ask(app: Any) -> dict[str, Any]:
    """S2 to beat 3: the anomaly is held to the wake hour, then its ask is left unanswered."""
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
    assert (await _post_clock(app, {"now": "2026-10-15T07:00:00Z"})).status == 200
    return await command(app, "ui.ask")


@pytest.mark.anyio
async def test_commands_and_a_dispatch_proposed_together_are_both_recorded(
    tmp_path: Path,
) -> None:
    async with running_demo(tmp_path) as app:
        ask = await ignored_watch_ask(app)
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
        high = await command(app, "health.set_monitoring")
        # No outcome for the monitoring command yet: the review must not wait for another pass.
        entries = await _wait_for(
            app,
            lambda rows: any(
                row["kind"] == "dispatch" and row["decision_id"] == high["decision_id"]
                for row in rows
            ),
        )
        decision = next(
            row
            for row in entries
            if row["kind"] == "decision" and row["decision_id"] == high["decision_id"]
        )
        assert decision["activation"] == "issue_command"
        assert high["command_id"] in decision["command_ids"]


@pytest.mark.anyio
async def test_a_batched_request_and_correction_still_surface_the_request(
    tmp_path: Path,
) -> None:
    pack = json.loads((EXAMPLES / "request-fixtures.json").read_text())
    pack["fixtures"].extend(
        [
            {
                "id": "correction.intake",
                "beat": "example/user-correction",
                "port": "extract",
                "task": "memory.interpret",
                "trigger": {"type": "user.correction", "source_app": "megaentrance"},
                "inputs": {},
                "response": {
                    "value": {"operations": [], "rationale": "Nothing to change"},
                    "confidence": None,
                    "calibrated": False,
                    "provenance": {
                        "adapter": "fixture:example",
                        "model": "hand-written",
                        "at": "@today",
                    },
                },
                "schema_name": "IntakePlan",
                "scenario": "example",
            },
            # The correction now pins in the core and gets its own empty action pass. Its plan
            # extract reuses ``request.action-plan`` (both generate an empty command list).
            {
                "id": "correction.action",
                "beat": "example/user-correction",
                "port": "generate",
                "task": "surface.action",
                "trigger": {"type": "user.correction", "source_app": "megaentrance"},
                "inputs": {},
                "response": {
                    "usage": {},
                    "provenance": {
                        "adapter": "fixture:example",
                        "model": "hand-written",
                        "at": "@today",
                    },
                    "text_json": {"commands": []},
                },
                "method": "generate",
                "scenario": "example",
            },
        ]
    )
    fixtures = tmp_path / "fixtures.json"
    fixtures.write_text(json.dumps(pack))
    async with running_demo(tmp_path / "take", fixtures=fixtures) as app:
        await register(app)
        request = event("megaentrance", "user.request", "2026-10-13T06:00:00Z", {"text": "Track"})
        correction = event(
            "megaentrance", "user.correction", "2026-10-13T06:00:00Z", {"text": "Not that"}
        )
        response = await helpers.request(
            app,
            "POST",
            "/v0/spaces/demo/messages",
            headers={**helpers.AUTH, **helpers.JSON_HEADERS},
            body=helpers.json_body(MessageBatch(messages=[request, correction])),
        )
        assert response.status == 202
        issued = await command(app, "ui.notify")
        assert issued["args"]["title"] == "Request received"
        entries = await _wait_for(
            app,
            lambda rows: any(
                row["kind"] == "decision" and row["decision_id"] == issued["decision_id"]
                for row in rows
            ),
        )
        decision = next(
            row
            for row in entries
            if row["kind"] == "decision" and row["decision_id"] == issued["decision_id"]
        )
        # The action is attributed to the request it reviewed, not the later correction.
        assert {"kind": "event", "ref": request.id} in decision["basis"]
        assert not any(basis["ref"] == correction.id for basis in decision["basis"])

        # The adapter answered nothing for the correction; the core still pins it.
        correction_items = await _wait_for_memory(app, correction.id)
        assert len(correction_items) == 1
        assert correction_items[0]["pinned"] is True
        assert correction_items[0]["origin"] == "user"


@pytest.mark.anyio
async def test_each_batched_request_is_reviewed_even_after_the_cursor_passed_it(
    tmp_path: Path,
) -> None:
    async with running_demo(tmp_path, fixtures=EXAMPLES / "request-fixtures.json") as app:
        await register(app)
        first = event("megaentrance", "user.request", "2026-10-13T06:00:00Z", {"text": "One"})
        second = event("megaentrance", "user.request", "2026-10-13T06:00:00Z", {"text": "Two"})
        response = await helpers.request(
            app,
            "POST",
            "/v0/spaces/demo/messages",
            headers={**helpers.AUTH, **helpers.JSON_HEADERS},
            body=helpers.json_body(MessageBatch(messages=[first, second])),
        )
        assert response.status == 202
        entries = await _wait_for(
            app,
            lambda rows: sum(row["kind"] == "command" for row in rows) >= 2,
        )
        decisions = {
            row["decision_id"]: row
            for row in entries
            if row["kind"] == "decision" and row["activation"] == "issue_command"
        }
        reviewed = {
            basis["ref"]
            for row in decisions.values()
            for basis in row["basis"]
            if basis["kind"] == "event"
        }
        assert reviewed == {first.id, second.id}


def decision_of(rows: list[dict[str, Any]], issued: dict[str, Any]) -> dict[str, Any]:
    return next(
        row
        for row in rows
        if row["kind"] == "decision" and row["decision_id"] == issued["decision_id"]
    )


@pytest.mark.anyio
async def test_command_scores_are_attributed_to_the_builtin_decider(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        await register(app)
        await send(
            app, event("megaentrance", "user.request", "2026-10-13T06:00:00Z", {"text": "Track"})
        )
        issued = await command(app, "ui.notify")
        assert issued["args"]["title"] == "Request received"
        assert issued["args"]["severity"] == "info"
        rows = await _wait_for(app, lambda rows: any(r["kind"] == "decision" for r in rows))
        basis = decision_of(rows, issued)["basis"]
        models = [item for item in basis if item["kind"] == "model"]
        assert models
        assert all(item["ref"] == "builtin:demo-health" for item in models)
        # The calibrated score's source is in the basis, not only the generator's proposal.
        assert any("surface.command" in str(item.get("note")) for item in models)


@pytest.mark.anyio
async def test_reviewed_dispatch_brief_records_its_scoring_decider(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        ask = await ignored_watch_ask(app)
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
        brief = await command(app, "ui.deliver_brief")
        rows = await _wait_for(app, lambda rows: any(r["kind"] == "decision" for r in rows))
        basis = decision_of(rows, brief)["basis"]
        assert any(
            item["kind"] == "model"
            and item["ref"] == "builtin:demo-health"
            and "surface.command" in str(item.get("note"))
            for item in basis
        )


async def hub_of(app: Any, command_id: str) -> Hub:
    state = app.state.demo.current.views._state
    record = await state.get("demo", f"commands/{command_id}")
    assert record is not None
    assert record.value["hub_id"]
    hub = await state.get("demo", f"surface/hubs/{record.value['hub_id']}")
    assert hub is not None
    return Hub.model_validate(hub.value)


@pytest.mark.anyio
async def test_an_ask_ppma_already_expired_still_bumps_attention_when_ignored(
    tmp_path: Path,
) -> None:
    async with running_demo(tmp_path) as app:
        ask = await ignored_watch_ask(app)
        # PPMA's own expiry (deadline + grace) settles the ask as no_outcome first.
        assert (await _post_clock(app, {"now": "2026-10-15T10:02:00Z"})).status == 200
        ref = "expiry:" + ask["command_id"]
        await _wait_for(
            app,
            lambda rows: any(
                row["kind"] == "decision" and any(b["ref"] == ref for b in row["basis"])
                for row in rows
            ),
        )
        at = datetime(2026, 10, 15, 10, 2, tzinfo=UTC)
        before = await hub_of(app, ask["command_id"])
        assert ask["command_id"] not in before.open_command_ids
        policy = DEFAULT_SURFACE_POLICIES.attention
        expected = min(1.0, before.importance_at(at, policy) + policy.bump_ignored_ask)
        # The app then reports that the user ignored it: silence is a signal (plan §7 beat 3).
        await send(
            app,
            event(
                "megaentrance",
                "command.outcome",
                "2026-10-15T10:02:00Z",
                {"status": "expired", "path": "asked"},
                ask["command_id"],
            ),
        )
        after = await hub_of(app, ask["command_id"])
        assert after.t0 == at
        assert after.i0 == pytest.approx(expected)
