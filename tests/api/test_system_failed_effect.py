"""A notice never claims an effect before it ran, and a failed user-chosen command is told (#1091).

PPMA issued ``eventkit.move_block`` and a model-written ``ui.notify`` saying the tennis match was
cleared in the same decision; the command then failed. The Core now withholds a model notice
about the work an effect command changes. On the wake of a failed command the user chose through
an answer, it sends one plain-words failure notice, even when ``RECENT_FAILURES`` keeps the model
from asking again; a later failure nobody chose is not.
"""

from pathlib import Path
from typing import Any

import pytest

from ppma.core.commander.assemble import FAILED_EFFECT_TITLE
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.envelope import Message
from ppma_contracts.standard import UI_ASK, UI_NOTIFY
from tests.api import system_helpers as v0

DECIDE = "command.decide"
ADD_BLOCK = "notes.add_block"
QUESTION = "Should I clear the tennis match from Saturday?"


def _ask(about: list[str]) -> dict[str, Any]:
    return {
        "target": "notes",
        "type": UI_ASK,
        "args": {"question": QUESTION, "options": ["Yes, clear it", "No, keep it"]},
        "about": about,
        "confidence": 0.9,
        "reason": "only the user knows",
        "expires_at": None,
    }


def _effect(about: list[str]) -> dict[str, Any]:
    return {
        "target": "notes",
        "type": ADD_BLOCK,
        "args": {"text": "tennis match cleared"},
        "about": about,
        "confidence": 0.9,
        "reason": "act on the answer",
        "expires_at": None,
    }


async def _first_of(app: Any, type_: str) -> Message | None:
    found = await v0.ledger_of_type(app, type_)
    return found[0] if found else None


async def _notices(app: Any) -> list[Message]:
    return await v0.ledger_of_type(app, UI_NOTIFY)


@pytest.mark.anyio
async def test_a_notice_does_not_claim_an_effect_issued_in_the_same_decision(
    tmp_path: Path,
) -> None:
    def decide(request: AskRequest) -> dict[str, Any]:
        about = v0.external_ids(request)[:1]
        claim = v0.notify(about, title="Tennis cleared", body="I removed the tennis match.")
        return v0.decide([_effect(about), claim], review="Clear the match.")

    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: decide}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Tennis"}))
        await v0.wait_for(lambda: v0.ledger_of_type(app, ADD_BLOCK))
        assert await app.state.runtime.settle(10.0)
        assert [m.type for m in await _notices(app)] == [], "the claim is not delivered"


@pytest.mark.anyio
async def test_a_failed_user_chosen_command_is_told_and_an_unchosen_one_is_not(
    tmp_path: Path,
) -> None:
    calls: list[AskRequest] = []

    def decide(request: AskRequest) -> dict[str, Any]:
        calls.append(request)
        about = v0.external_ids(request)[:1]
        if len(calls) == 1:
            return v0.decide([_ask(about)], review="Ask the user.")
        if len(calls) in (2, 4):
            return v0.decide([_effect(about)], review="Act on the answer.")
        return v0.SILENT_DECIDE

    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: decide}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Tennis"}))
        ask = await v0.wait_for(lambda: _first_of(app, UI_ASK))
        await v0.post(app, v0.outcome(ask, result={"answer": "Yes, clear it"}))
        first = await v0.wait_for(lambda: _first_of(app, ADD_BLOCK))
        assert await app.state.runtime.settle(10.0)

        await v0.post(
            app,
            v0.outcome(first, status="failed", result={"error": "the calendar refused it"}),
        )
        await v0.wait_for(lambda: len(calls) >= 3)
        await v0.wait_for(lambda: _notices(app))
        assert await app.state.runtime.settle(10.0)
        (notice,) = await _notices(app)
        assert notice.target == "notes"
        assert notice.payload["title"] == FAILED_EFFECT_TITLE
        assert "Yes, clear it" in notice.payload["body"]
        assert "did not confirm the change you chose" in notice.payload["body"]
        assert "the calendar refused it" not in notice.payload["body"]

        # a later failure of a command nobody chose (issued on another trigger) is not told as
        # the user's choice (#1099 review F2)
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Tennis again"}))
        await v0.wait_for(lambda: _blocks(app, 2))
        second = (await v0.ledger_of_type(app, ADD_BLOCK))[-1]
        await v0.post(
            app,
            v0.outcome(second, status="failed", result={"error": "the calendar refused it"}),
        )
        await v0.wait_for(lambda: len(calls) >= 5)
        assert await app.state.runtime.settle(10.0)
        notices = await _notices(app)
        assert [m.payload["title"] for m in notices] == [FAILED_EFFECT_TITLE]


@pytest.mark.anyio
async def test_failed_decide_on_outcome_wake_still_delivers_failure_notice(
    tmp_path: Path,
) -> None:
    calls: list[AskRequest] = []

    def decide(request: AskRequest) -> dict[str, Any]:
        calls.append(request)
        about = v0.external_ids(request)[:1]
        if len(calls) == 1:
            return v0.decide([_ask(about)], review="Ask the user.")
        if len(calls) == 2:
            return v0.decide([_effect(about)], review="Act on the answer.")
        raise RuntimeError("decide ask failed: time budget exceeded")

    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: decide}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Tennis"}))
        ask = await v0.wait_for(lambda: _first_of(app, UI_ASK))
        await v0.post(app, v0.outcome(ask, result={"answer": "Yes, clear it"}))
        first = await v0.wait_for(lambda: _first_of(app, ADD_BLOCK))
        assert await app.state.runtime.settle(10.0)

        await v0.post(
            app,
            v0.outcome(first, status="failed", result={"error": "the calendar refused it"}),
        )
        await v0.wait_for(lambda: len(calls) >= 3)
        await v0.wait_for(lambda: _notices(app))
        assert await app.state.runtime.settle(10.0)
        (notice,) = await _notices(app)
        assert notice.target == "notes"
        assert notice.payload["title"] == FAILED_EFFECT_TITLE
        assert "Yes, clear it" in notice.payload["body"]
        assert "did not confirm the change you chose" in notice.payload["body"]


async def _blocks(app: Any, count: int) -> bool:
    return len(await v0.ledger_of_type(app, ADD_BLOCK)) >= count
