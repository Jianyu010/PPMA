"""System tests for ``--core v0`` through the real HTTP API on a scripted ``FakeAgent``.

The flows the spec verifies by function (§17): an event becomes an entry on the right surface
and ``about_me`` announces it; the Commander issues a command that reaches ``/stream`` and whose
answer comes back; ``explain`` reads well; an unknown tool is recorded, never dropped with the
others; a ``user.request`` is answered even when the model is silent (spec §14 rule 2). The agent
answers by task from the plan's prompts, never from a scenario script. The remaining flows are
in ``test_system_flows.py``; the fixed rules in ``test_core_rules.py``.
"""

from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.standard import PPMA_MEMORY_UPDATED, UI_NOTIFY
from tests.api import system_helpers as v0
from tests.api.system_helpers import SPACE


@pytest.mark.anyio
async def test_an_event_becomes_an_entry_and_a_command(tmp_path: Path) -> None:
    def commands(request: AskRequest) -> dict[str, Any]:
        ids = v0.external_ids(request)
        return v0.decide(
            [
                v0.notify(ids[:1], body="Your page is on record."),
                {
                    "target": "notes",
                    "type": "notes.no_such_tool",
                    "args": {},
                    "about": ids[:1],
                    "confidence": 0.9,
                    "reason": "a tool the app does not have",
                    "expires_at": None,
                },
            ],
            review="The user logged something worth a nudge.",
        )

    agent = FakeAgent({"command.decide": commands}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))

        seen = await v0.stream_until(app, lambda m: m.type == UI_NOTIFY)
        command = seen[-1]
        assert command.target == "notes"
        assert command.confidence is not None
        assert command.decision_id is not None
        assert any(m.type == PPMA_MEMORY_UPDATED for m in seen)

        # about_me renders the external surface
        about_me = await v0.about_me(app)
        assert about_me is not None
        assert about_me.statements, "the event should have produced an external entry"
        assert all(s.origin.value == "inferred" for s in about_me.statements)

        # explain: readable, cites the entry and the unmet capability
        explanation = await v0.explain(app, command.decision_id)
        kinds = {item.kind for item in explanation.basis}
        assert "memory" in kinds
        assert "unmet" in kinds, explanation.basis
        assert "cost" in kinds
        assert explanation.summary, explanation
        assert "no_such_tool" not in (explanation.summary or "")

        # A plain shown notice answers the work but causes no redundant decide (#721).
        decides_before = len(v0.requests_for(agent, "command.decide"))
        await v0.post(app, v0.outcome(command))

        async def answered() -> bool:
            work = await v0.records(app, "surface/work/")
            return str(work[f"surface/work/{command.id}"]["status"]) == "answered"

        await v0.wait_for(answered)
        assert len(v0.requests_for(agent, "command.decide")) == decides_before
        assert await v0.records(app, "surface/wake/") == {}

        # A later *real* event wakes the Commander, which sees and closes the work.
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Next"}))
        await v0.stream_until(app, lambda m: m.type == UI_NOTIFY and m.id != command.id)
        assert len(v0.requests_for(agent, "command.decide")) == decides_before + 1
        tasks = [r.task for r in agent.requests]
        assert tasks[:3] == ["ingest.gate", "ingest.extract", "ingest.jurisdiction"]
        decided = v0.requests_for(agent, "command.decide")[-1]
        assert v0.block(decided, "WOKE_BY")["work"] == []
        work = v0.block(decided, "OPEN_WORK")
        assert [(item["id"], item["status"]) for item in work] == [(command.id, "answered")]
        record = await v0.work_settled(app, command.id)
        assert record["answer"]["status"] == "executed"


@pytest.mark.anyio
async def test_user_request_is_answered_even_when_the_model_is_silent(tmp_path: Path) -> None:
    silent = {"command.decide": v0.SILENT_DECIDE, "ingest.intake": v0.intake()}
    agent = FakeAgent(silent, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("user.request", payload={"text": "remind me"}))
        seen = await v0.stream_until(app, lambda m: m.type == UI_NOTIFY)
        assert seen[-1].target == "notes"
        assert seen[-1].space == SPACE
        assert not v0.requests_for(agent, "ingest.gate")
        # The request was on the surface the Commander answered from; answered, it is retired
        # (rule 14, #691), so "What you told PPMA" keeps no one-off question.
        decide = v0.requests_for(agent, "command.decide")[0]
        surface = next(b.content for b in decide.context if b.label == "SURFACE_EXTERNAL")
        assert "remind me" in surface
        about_me = await v0.about_me(app)
        assert about_me is None or not any("remind me" in s.text for s in about_me.statements)
