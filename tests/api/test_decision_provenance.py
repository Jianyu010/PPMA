"""Every decision names the agent that answered its asks (invariant 9, #368).

The answering agent's provenance (``AskAnswer.provenance``) reaches the decision basis as a
``model`` ref, after the ``cost`` ref, and so reaches ``explain``: ``fake`` here, and
``record:fake`` when the take records into a cassette.
"""

from pathlib import Path

import pytest
from fastapi import FastAPI

from ppma.bootstrap import build
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from tests.api import system_helpers as v0


async def _explained_models(app: FastAPI) -> list[list[str]]:
    decisions = await v0.records(app, "decisions/")
    assert decisions, "the event made no decision"
    models = []
    for decision_id in decisions:
        explanation = await v0.explain(app, decision_id.removeprefix("decisions/"))
        models.append([item.ref for item in explanation.basis if item.kind == "model"])
    return models


@pytest.mark.anyio
async def test_explain_names_the_agent_that_answered(tmp_path: Path) -> None:
    agent = FakeAgent({"ingest.extract": v0.extract_title}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Dentist on Friday"}))
        await v0.wait_for(lambda: v0.records(app, "decisions/"))
        models = await _explained_models(app)
    assert ["fake"] in models


@pytest.mark.anyio
async def test_a_recorded_take_says_its_answers_were_live(tmp_path: Path) -> None:
    agent = FakeAgent({"ingest.extract": v0.extract_title}, clock=v0.utcnow)
    app = build(
        "default",
        data_dir=tmp_path / "data",
        agent_instance=agent,
        inference="record",
        cassette=tmp_path / "take.json",
    )
    async with app.router.lifespan_context(app):
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Dentist on Friday"}))
        await v0.wait_for(lambda: v0.records(app, "decisions/"))
        models = await _explained_models(app)
    assert ["record:fake"] in models
