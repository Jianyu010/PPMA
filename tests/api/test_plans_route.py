"""#781: the owner reads the Commander's plans at ``GET /v0/spaces/{space}/plans``.

A plan installed through the fake agent is read back as a human-rendered ``PlanView``: the title
comes from the ``about`` entries' text and the next step, never raw ids.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.plans import PlansResponse, PlanStatus
from tests.api import helpers
from tests.api import system_helpers as v0


@pytest.mark.anyio
async def test_the_owner_reads_an_installed_plan_with_a_human_title(tmp_path: Path) -> None:
    due = datetime.now(UTC) + timedelta(hours=1)

    def decide(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            plans=[
                {
                    "op": "install",
                    "plan_id": "p1",
                    "about": v0.external_ids(request)[:1],
                    "ends": None,
                    "steps": [
                        {
                            "step_id": "s1",
                            "kind": "review",
                            "at": due.isoformat(),
                            "question": "Did the block land?",
                        }
                    ],
                }
            ],
            review="A plan reviews soon.",
        )

    agent = FakeAgent(
        {"ingest.extract": v0.extract_title, "command.decide": decide}, clock=v0.utcnow
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "See the cardiologist"}))

        async def installed() -> bool:
            return "surface/plans/p1" in await v0.records(app, "surface/plans/")

        await v0.wait_for(installed)

        response = await helpers.request(
            app, "GET", f"/v0/spaces/{v0.SPACE}/plans", headers=helpers.AUTH
        )
        assert response.status == 200, response.body
        plans = PlansResponse.model_validate_json(response.body)
        assert plans.space == v0.SPACE
        (plan,) = plans.items
        assert (plan.id, plan.status, plan.version) == ("p1", PlanStatus.ACTIVE, 1)
        assert plan.steps == 1
        assert plan.title == "See the cardiologist"
        assert plan.about == ["See the cardiologist"]
        assert plan.ends is None
        assert plan.next_step is not None
        assert plan.next_step.what == "Did the block land?"
        assert plan.next_step.at is not None
