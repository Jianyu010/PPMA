"""Adaptive watch decisions run through the real Core/Host/review loop (#170)."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.core.facade.wake import WakeInput
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.manifest import EventTypeDecl
from tests.api import system_helpers as v0
from tests.api.test_missions_integration_loop import ControlledHarness, _agent
from tests.scenarios.missions_observation import observe


@pytest.fixture(autouse=True)
def managed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise opt-in managed Missions without changing the default."""
    monkeypatch.setenv("PPMA_MISSIONS", "on")
    monkeypatch.delenv("PPMA_FAST_EVENTS", raising=False)


async def _decision(app: Any, agent: Any, task_id: str, **operation: Any) -> Any:
    marker = "test:adaptive-watch"

    def answer(request: AskRequest) -> dict[str, Any]:
        if marker not in str(v0.block(request, "WOKE_BY")):
            return v0.SILENT_DECIDE
        rows = json.loads(next(b.content for b in request.context if b.label == "MISSIONS"))
        assert next(r for r in rows if r["task_id"] == task_id)["watch"]
        return {
            "review": "Review the observation evidence",
            "missions": [
                {"task_id": task_id, **operation},
            ],
        }

    agent._script["command.decide"] = answer
    result = await app.state.core._wake.run(
        v0.SPACE,
        trigger=marker,
        extra=WakeInput(kinds=("user_request",), text=marker),
    )
    agent._script["command.decide"] = v0.SILENT_DECIDE
    assert result is not None
    if operation.get("op") == "continue":
        assert result.mission_work, result.decision
    app.state.runtime.mission_delivery.wake()
    return result


async def _world(
    tmp_path: Path,
    recurrence: bool,
) -> dict[str, bool]:
    """The model chooses both worlds' times; production has no medical or duration rule."""
    agent, harness = _agent(), ControlledHarness()
    now = datetime.now(UTC)
    until = now + timedelta(days=5)

    def dispatch(request: AskRequest) -> dict[str, Any]:
        owner = v0.external_ids(request)[0]
        return v0.decide(
            dispatch={
                "goal": "Observe changes and assess whether more analysis is useful",
                "about": [owner],
                "completion_criteria": ["Review the available observations"],
                "stop_conditions": ["The Core withdraws the assignment"],
                "watch": {
                    "owner_entry": owner,
                    "until": until.isoformat(),
                    "review_at": (now + timedelta(days=3)).isoformat(),
                    "matcher": {
                        "clauses": [
                            {"app": "notes", "event_type": "notes.page_saved"},
                        ]
                    },
                },
            }
        )

    agent._script["command.decide"] = [dispatch, v0.SILENT_DECIDE]
    async with v0.v0_backend(tmp_path, agent) as app:
        app.state.runtime.mission_host.executor._harness = harness
        manifest = v0.manifest().model_copy(
            update={
                "emits": (
                    EventTypeDecl(
                        type="notes.page_saved",
                        description="Updated observation",
                        payload_schema={"type": "object"},
                    ),
                ),
            }
        )
        await v0.register(app, manifest)
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        await asyncio.wait_for(harness.started.wait(), timeout=10)
        task = next(iter((await v0.records(app, "mission_tasks/")).values()))
        task_id = task["task_id"]
        old_attempt = task["binding"]["attempt_id"]
        harness.finish.set()

        async def waiting() -> dict[str, Any] | None:
            row = (await v0.records(app, "mission_tasks/"))["mission_tasks/" + task_id]
            return row if row["lifecycle"] == "waiting" and row["execution"] == "stopped" else None

        await v0.wait_for(waiting)
        assert harness.envelopes[0].workspace.exists()
        routes = await v0.records(app, "mission_routes/")
        assert routes
        assert all(r["state"] != "retired" for r in routes.values())
        assert not await v0.records(app, "mission_resource_locks/")
        if recurrence:
            # Both branches see an ordinary recorded app observation, not a mission-side write.
            agent._script["command.decide"] = v0.SILENT_DECIDE
            episode = v0.event("notes.page_saved", payload={"title": "Episode returned"})
            await v0.post(app, episode)

            async def ingested() -> dict[str, Any] | None:
                """The default path (PPMA_FAST_EVENTS unset) keeps the per-event progress record
                watch_poll needs; the flag only adds the early-wake branch (#170 review F9)."""
                record = (await v0.records(app, "ingest/")).get("ingest/" + episode.id)
                return (
                    record
                    if record and record.get("ingestion", {}).get("status") == "committed"
                    else None
                )

            await v0.wait_for(ingested)

            async def woken() -> dict[str, Any] | None:
                row = (await v0.records(app, "mission_tasks/"))["mission_tasks/" + task_id]
                return row if row["watch_notified_sequence"] > 0 else None

            app.state.runtime.mission_delivery.wake()
            notified = await v0.wait_for(woken)
            assert notified["watch_notified_sequence"] >= 1
            later = until + timedelta(days=2)
            await _decision(
                app,
                agent,
                task_id,
                op="extend",
                until=later.isoformat(),
                review_at=(now + timedelta(days=4)).isoformat(),
                reason="A newly recorded episode requires another review",
            )
            extended = await waiting()
            assert extended is not None
            assert extended["watch"]["until"] == later.isoformat().replace("+00:00", "Z")
            assert extended["binding"]["attempt_id"] == old_attempt
            assert len(harness.envelopes) == 1  # extending a watch does not relaunch an engine
            await _decision(
                app,
                agent,
                task_id,
                op="continue",
                review_at=(now + timedelta(days=4)).isoformat(),
                reason="Analyze the new recorded observation",
            )
            try:
                await v0.wait_for(lambda: len(harness.envelopes) == 2)
            except TimeoutError:
                pytest.fail(
                    str(
                        {
                            "tasks": await v0.records(app, "mission_tasks/"),
                            "outbox": await v0.records(app, "mission_outbox/"),
                        }
                    )
                )
            await v0.wait_for(waiting)
            renewed = await waiting()
            assert renewed is not None
            assert renewed["binding"]["attempt_id"] != old_attempt
            assert harness.envelopes[1].workspace == harness.envelopes[0].workspace
            assert any("Episode returned" in c.content for c in harness.envelopes[1].context)
            return {"adaptive_watch_extended": True, "adaptive_watch_new_attempt": True}
        else:
            await _decision(
                app,
                agent,
                task_id,
                op="finish",
                reason="The review evidence supports ending this assignment early",
            )
            ended = (await v0.records(app, "mission_tasks/"))["mission_tasks/" + task_id]
            assert ended["lifecycle"] == "revoked"
            assert ended["execution"] == "stopped"
            assert ended["owner_epoch"] == task["owner_epoch"] + 1
            assert all(
                r["state"] == "retired" for r in (await v0.records(app, "mission_routes/")).values()
            )
            assert len(harness.envelopes) == 1
            return {"adaptive_watch_ended_early": True}


@pytest.mark.anyio
async def test_watch_extends_on_evidence_or_finishes_early(tmp_path: Path) -> None:
    """Both independent worlds must pass before their combined evidence is exported."""
    extended = await _world(tmp_path / "recurrence", True)
    ended = await _world(tmp_path / "quiet", False)
    observe(**extended, **ended)
