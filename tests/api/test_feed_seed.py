"""A scripted fake agent seeds a feed question the owner answers offline (#1293).

The GUI lane depends on this path: its isolated fake backend boots with the fake agent's own
script, whose first decision asks one fixed question about what the case submits. That removes
the "a feed question has no deterministic GUI seed" blocker — the browser clicks the seeded
option there, and this test proves the same seed, answer and recorded outcome without a browser,
a model or a socket.
"""

import json
from typing import Any

import pytest
from fastapi import FastAPI

from ppma.api.local import LOCAL_SPACE
from ppma.bootstrap import build
from tests.api import helpers
from tests.api import system_helpers as v0
from tests.scenarios.gui_entrypoint import SEED_SCRIPT

_SEEDED = SEED_SCRIPT["command.decide"][0]["commands"][0]["args"]
"""The one question the script asks: its text and option labels are the fixture's buttons."""
_REQUEST = "Summarize fictional project Atlas."
_HEADERS = {**helpers.AUTH, **helpers.JSON_HEADERS}


async def _feed(app: FastAPI) -> list[dict[str, Any]]:
    response = await helpers.request(app, "GET", "/_local/feed", headers=helpers.AUTH)
    assert response.status == 200, response.body
    items: list[dict[str, Any]] = response.json()
    return items


def _questions(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [item for item in items if item["kind"] == "question"]


async def _ask(app: FastAPI, text: str) -> None:
    posted = await helpers.request(
        app,
        "POST",
        "/_local/requests",
        headers=_HEADERS,
        body=json.dumps({"text": text}).encode(),
    )
    assert posted.status == 202, posted.body


async def _asked(app: FastAPI) -> list[dict[str, Any]]:
    async def listed() -> list[dict[str, Any]]:
        return _questions(await _feed(app))

    questions: list[dict[str, Any]] = await v0.wait_for(listed)
    return questions


async def _outcomes(app: FastAPI) -> list[dict[str, Any]]:
    response = await helpers.request(
        app,
        "GET",
        f"/_local/ledger?space={LOCAL_SPACE}&after=0&limit=10000",
        headers=helpers.AUTH,
    )
    assert response.status == 200, response.body
    return [
        row
        for row in response.json()["entries"]
        if row.get("kind") == "outcome" and row.get("command_type") == "ui.ask"
    ]


@pytest.mark.anyio
async def test_a_scripted_fake_agent_seeds_one_answerable_feed_question() -> None:
    """The seeded question is listed as asked, and the click's answer is a recorded outcome."""
    app = build("fake", fake_script=SEED_SCRIPT)
    async with app.router.lifespan_context(app):
        await _ask(app, _REQUEST)

        (question,) = await _asked(app)
        assert question["title"] == _SEEDED["question"]
        assert question["app"] == "inbox"
        assert question["status"] == "pending"
        assert question["options"] == ["File it", "Not now"]
        assert question["allow_free_text"] is False

        answered = await helpers.request(
            app,
            "POST",
            f"/_local/feed/{question['id']}/answer",
            headers=_HEADERS,
            body=json.dumps({"answer": "File it", "option_index": 0}).encode(),
        )
        assert answered.status == 202, answered.body
        assert answered.json()["status"] == "answered"

        async def reported() -> list[dict[str, Any]]:
            return await _outcomes(app)

        outcomes = await v0.wait_for(reported)
        assert len(outcomes) == 1
        assert outcomes[0]["status"] == "executed"
        assert outcomes[0]["result"] == {"answer": "File it", "option_index": 0}


@pytest.mark.anyio
async def test_answering_the_seed_asks_nothing_further() -> None:
    """The answer wakes the Commander again, whose later scripted decision is silent."""
    app = build("fake", fake_script=SEED_SCRIPT)
    async with app.router.lifespan_context(app):
        await _ask(app, _REQUEST)
        (question,) = await _asked(app)
        await helpers.request(
            app,
            "POST",
            f"/_local/feed/{question['id']}/answer",
            headers=_HEADERS,
            body=json.dumps({"answer": "Not now", "option_index": 1}).encode(),
        )

        settled = await helpers.request(
            app,
            "POST",
            f"/_local/settle?space={LOCAL_SPACE}",
            headers=_HEADERS,
            body=json.dumps({"timeout": 10}).encode(),
        )
        assert settled.status == 200, settled.body

        (only,) = _questions(await _feed(app))
        assert only["id"] == question["id"]
        assert only["status"] == "answered"
        assert len(await _outcomes(app)) == 1
