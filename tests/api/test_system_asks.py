"""Asking the user: where a ``ui.ask`` may go and how often it may be asked again.

An import comes in as the ``files`` app, which no user sees: it is never ``came_in``, and a
``ui.*`` command to it is unmet instead of waiting for its expiry (#508). A ``ui.ask`` decided on
the answer to a ``ui.ask`` counts one more in a row; past ``MAX_ASKS_IN_ROW`` it is withheld, so an
answer that never settles the question cannot loop (#494). An app that lists its ``ui_commands``
is asked nothing it does not list: the ask is unmet and names ``inbox`` (#738).
"""

from functools import partial
from pathlib import Path
from typing import Any

import pytest

from ppma.api.local import LOCAL_SPACE
from ppma.core.commander.assemble import MAX_ASKS_IN_ROW
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.envelope import Message
from ppma_contracts.standard import UI_ASK
from tests.api import system_helpers as v0
from tests.api.test_imports import JSON, _upload, serving

DECIDE = "command.decide"


def _ask(target: str) -> dict[str, Any]:
    return {
        "target": target,
        "type": UI_ASK,
        "args": {"question": "Which Saturday?", "options": ["Sat 24 Oct", "Sat 31 Oct"]},
        "about": [],
        "confidence": 0.9,
        "reason": "the choice is the user's",
        "expires_at": None,
    }


def _always_ask(target: str) -> Any:
    def answer(request: AskRequest) -> dict[str, Any]:
        return v0.decide([_ask(target)], review="Ask which Saturday.")

    return answer


async def _asks(app: Any, space: str = v0.SPACE) -> list[dict[str, Any]]:
    work = await v0.records(app, "surface/work/", space=space)
    return [record for record in work.values() if record.get("type") == UI_ASK]


@pytest.mark.anyio
async def test_an_import_never_asks_the_importer(tmp_path: Path) -> None:
    agent = FakeAgent(
        {"ingest.batch_extract": v0.extract(v0.record("a run")), DECIDE: _always_ask("files")},
        clock=v0.utcnow,
    )
    async with serving(tmp_path / "data", agent) as app:
        response = await _upload(app, [("runs.json", "application/json", JSON)])
        assert response.status == 202, response.body
        await v0.wait_for(lambda: v0.requests_for(agent, DECIDE))
        assert await app.state.runtime.settle(10.0)

        request = v0.requests_for(agent, DECIDE)[0]
        assert "files" not in v0.block(request, "WOKE_BY").get("came_in", [])
        tools = {item["app"]: item for item in v0.block(request, "TOOLS")["apps"]}
        assert tools["files"]["no_user"] is True
        # never to the importer (it would wait 24 h for its expiry): in the owner's space every
        # ask goes to the inbox (#738)
        assert [a["target"] for a in await _asks(app, space=LOCAL_SPACE)] == ["inbox"]


@pytest.mark.anyio
async def test_an_unsettled_answer_is_asked_again_a_bounded_number_of_times(
    tmp_path: Path,
) -> None:
    agent = FakeAgent(
        {"ingest.extract": v0.extract_title, DECIDE: _always_ask("notes")}, clock=v0.utcnow
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Tennis with Sam"}))
        for asked in range(1, MAX_ASKS_IN_ROW + 1):
            command: Message = await v0.wait_for(partial(_nth_ask, app, asked))
            # an answer that picks none of the options: the question stays open
            await v0.post(app, v0.outcome(command, result={"answer": "yes"}))
            await v0.wait_for(partial(_decided_more_than, agent, asked))
        assert await app.state.runtime.settle(10.0)

        asks = await _asks(app)
        assert sorted(a["asks_in_row"] for a in asks) == list(range(1, MAX_ASKS_IN_ROW + 1))
        assert len(v0.requests_for(agent, DECIDE)) == MAX_ASKS_IN_ROW + 1, "and then it stops"
        assert await _on_record(app, "asks in a row")


@pytest.mark.anyio
async def test_an_app_that_shows_no_questions_is_not_asked(tmp_path: Path) -> None:
    """#738: ``code`` takes only ``ui.notify``; an ask sent there came back rejected, unseen."""
    agent = FakeAgent(
        {"ingest.extract": v0.extract_title, DECIDE: _always_ask("notes")}, clock=v0.utcnow
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        notes = v0.manifest().model_copy(update={"ui_commands": ("ui.notify",)})
        await v0.register(app, notes)
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Tennis with Sam"}))
        await v0.wait_for(lambda: v0.requests_for(agent, DECIDE))
        assert await app.state.runtime.settle(10.0)

        request = v0.requests_for(agent, DECIDE)[0]
        tools = {item["app"]: item for item in v0.block(request, "TOOLS")["apps"]}
        assert tools["notes"]["ui_commands"] == ["ui.notify"]
        assert [m for m in await v0.ledger_messages(app) if m.type == UI_ASK] == []
        # no inbox to point at in this space (#646): the way out names an app that takes it
        assert await _on_record(app, "send 'ui.ask' to an app whose TOOLS entry takes it")


def _decided_more_than(agent: FakeAgent, n: int) -> bool:
    return len(v0.requests_for(agent, DECIDE)) > n


async def _nth_ask(app: Any, n: int) -> Message | None:
    """The ``n``-th ``ui.ask`` PPMA issued, once it is on the ledger."""
    issued = [m for m in await v0.ledger_messages(app) if m.type == UI_ASK]
    return issued[n - 1] if len(issued) >= n else None


async def _on_record(app: Any, text: str, space: str = v0.SPACE) -> bool:
    """True when some state record or ledger message of ``space`` mentions ``text``."""
    records = await v0.state_of(app).list(space, prefix="")
    messages = await v0.ledger_messages(app, space=space)
    return any(text in str(r.value) for r in records) or any(
        text in m.model_dump_json() for m in messages
    )
