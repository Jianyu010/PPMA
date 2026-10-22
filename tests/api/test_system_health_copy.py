"""Health copy offers a doctor and never diagnoses (#1033).

Every text the user reads is the model's words, so the rule lives in what PPMA tells the model:
the Commander's framing for ``ui.notify``, ``ui.deliver_brief`` and ``ui.ask``, and the converse
framing for the request box's answer. These tests check that a health event's decide, and a
health question's answer, carry the rule; ``tests/live`` checks what a real model then writes.
"""

from pathlib import Path
from typing import Any

import pytest

from ppma.core.facade.events import HEALTH_WORDING
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.standard import UI_NOTIFY
from tests.api import helpers
from tests.api import system_helpers as v0

DECIDE = "command.decide"
RULE = "suggest they talk to a doctor about it. Never diagnose"
"""Part of the decide framing's health bullet (``core/commander/prompts.py``)."""


def _flat(text: str) -> str:
    return " ".join(text.split())


@pytest.mark.anyio
async def test_a_health_anomaly_wakes_a_decide_that_carries_the_doctor_rule(
    tmp_path: Path,
) -> None:
    def decide(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            [
                v0.notify_in_view(
                    request,
                    target="watch",
                    title="Heart rate",
                    body="Your watch saw an unusual rhythm overnight. Please show it to a doctor.",
                )
            ],
            review="Tell the user, point to a doctor.",
        )

    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: decide}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest("watch"))
        await v0.post(
            app,
            v0.event(
                "watch.heart_rhythm_flagged",
                app="watch",
                payload={"title": "Irregular heart rhythm flagged overnight", "bpm": 128},
            ),
        )
        notices = await v0.wait_for(lambda: v0.ledger_of_type(app, UI_NOTIFY))
        assert notices[0].target == "watch"

        (request, *_) = v0.requests_for(agent, DECIDE)
        framing = _flat(request.instructions)
        assert _flat(RULE) in framing
        for command in ("`ui.ask`", "`ui.notify`", "`ui.deliver_brief`"):
            assert command in framing
        assert 'never write "diagnose" or "diagnosis"' in framing


@pytest.mark.anyio
async def test_a_health_question_in_the_request_box_carries_the_doctor_rule(
    tmp_path: Path,
) -> None:
    agent = FakeAgent(
        {
            "ingest.intake": v0.intake_title,
            "converse.reply": "Your watch logged a fast heartbeat; a doctor can tell you more.",
            DECIDE: v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        response = await helpers.request(
            app,
            "POST",
            "/_local/requests",
            headers={**helpers.AUTH, **helpers.JSON_HEADERS},
            body=b'{"text": "is my heart ok?"}',
        )
        assert response.status == 202, response.body
        (turn,) = await v0.wait_for(lambda: _turns(agent))
        assert HEALTH_WORDING in turn.instructions
        assert "doctor" in HEALTH_WORDING


async def _turns(agent: FakeAgent) -> list[AskRequest]:
    return v0.requests_for(agent, "converse.reply")
