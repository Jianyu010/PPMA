"""Asked before (#690): what the user answered, dismissed or left silent is not asked again.

PPMA asked about an issue, the owner answered "don't worry, will handle later", PPMA asked
again, the owner let it expire, and the same question came a third time. Now every decide sees
``ASKED`` (the asks of the last two weeks and how each ended, across wakes, settled ones too),
and the Core withholds a ``ui.ask`` that repeats one the user dismissed or left silent.

#1045: an answered ask shows the user's answer, and a similar question asked again offers that
answer as a quick choice, so the owner stops retyping "me" into an empty text box.
"""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ppma.core.triggers import BACKGROUND, COMMAND_EXPIRY, SurfaceChangedTrigger, TimerTrigger
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.envelope import Message
from ppma_contracts.standard import UI_ASK
from tests.api import system_helpers as v0
from tests.api.system_helpers import SPACE

DECIDE = "command.decide"
QUESTION = "Issue 685 names a dispatch I have no record of. Which dispatch did you mean?"
REWORDED = "Which dispatch does issue 685 refer to? I have no record of it."
WHO = "Who should I assign to review issue 685?"
WHO_NEXT = "Who should I assign to review issue 701?"


def _always_asks(*questions: str) -> Any:
    """Every decision asks (a model that does not read ``ASKED``): the first of ``questions``,
    or the one ``answer.question[0]`` is set to."""

    def answer(request: AskRequest) -> dict[str, Any]:
        ask = {
            "target": "notes",
            "type": UI_ASK,
            "args": {"question": asking[0], "options": ["dispatch A", "dispatch B"]},
            "about": [],
            "confidence": 0.9,
            "reason": "only the user knows",
            "expires_at": None,
        }
        return v0.decide([ask], review="Ask which dispatch.")

    asking = list(questions or (QUESTION,))
    answer.question = asking  # type: ignore[attr-defined]  # the test rewords the next ask
    return answer


async def _issued_asks(app: Any) -> list[Message]:
    return [m for m in await v0.ledger_messages(app) if m.type == UI_ASK]


async def _first_ask(app: Any) -> Message | None:
    asks = await _issued_asks(app)
    return asks[0] if asks else None


async def _expire(app: Any, command: Message) -> None:
    """Fire the command's expiry timer, then run the wake it records (scheduler and Runtime)."""
    key = f"scheduler/timers/expiry:{command.id}"
    record = await v0.state_of(app).get(SPACE, key)
    assert record is not None
    trigger = TimerTrigger(
        space=SPACE,
        timer_id=f"expiry:{command.id}",
        fired_at=datetime.now(UTC),
        payload={
            "kind": COMMAND_EXPIRY,
            "command_id": command.id,
            "timer_key": key,
            "timer_version": record.version,
        },
    )
    handled = await app.state.core.handle(trigger, BACKGROUND)
    wake = SurfaceChangedTrigger(
        space=SPACE,
        diff=(),
        at=datetime.now(UTC),
        version=handled.decision.expected_version or 0,
        causes=(f"timer:expiry:{command.id}",),
    )
    await app.state.core.handle(wake, BACKGROUND)


def _asked(request: AskRequest) -> list[dict[str, Any]]:
    found = v0.block(request, "ASKED")
    assert isinstance(found, list), "the decide carries ASKED"
    return found


async def _on_record(app: Any, text: str) -> bool:
    records = await v0.state_of(app).list(SPACE, prefix="")
    return any(text in str(r.value) for r in records)


@pytest.mark.anyio
async def test_a_silent_ask_is_not_asked_again(tmp_path: Path) -> None:
    decide = _always_asks()
    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: decide}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Issue 685"}))
        first: Message = await v0.wait_for(lambda: _first_ask(app))

        # the owner ignores it: its silence wakes the Commander, which asks the same again
        await _expire(app, first)
        await v0.wait_for(lambda: len(v0.requests_for(agent, DECIDE)) >= 2)
        assert await app.state.runtime.settle(10.0)
        woken = v0.requests_for(agent, DECIDE)[1]
        assert [(a["id"], a["ended"]) for a in _asked(woken)] == [(first.id, "silent")]
        assert [m.id for m in await _issued_asks(app)] == [first.id], "withheld, not reissued"
        assert await _on_record(app, f"repeats ask {first.id}")

        # and on a later, unrelated wake, a reworded ask on the same matter is withheld too
        decide.question[0] = REWORDED
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Later page"}))
        await v0.wait_for(lambda: len(v0.requests_for(agent, DECIDE)) >= 3)
        assert await app.state.runtime.settle(10.0)
        later = v0.requests_for(agent, DECIDE)[2]
        assert [a["id"] for a in _asked(later)] == [first.id], "the settled ask stays in view"
        assert [m.id for m in await _issued_asks(app)] == [first.id]


@pytest.mark.anyio
async def test_a_dismissed_ask_is_not_asked_again(tmp_path: Path) -> None:
    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: _always_asks()}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Issue 685"}))
        first: Message = await v0.wait_for(lambda: _first_ask(app))

        dismissed = v0.event(
            "command.outcome",
            payload={"status": "dismissed", "path": "asked"},
            causation_id=first.id,
        )
        await v0.post(app, dismissed)
        await v0.wait_for(lambda: len(v0.requests_for(agent, DECIDE)) >= 2)
        assert await app.state.runtime.settle(10.0)
        assert [(a["id"], a["ended"]) for a in _asked(v0.requests_for(agent, DECIDE)[1])] == [
            (first.id, "dismissed")
        ]
        assert [m.id for m in await _issued_asks(app)] == [first.id]


@pytest.mark.anyio
async def test_an_answered_ask_stays_in_view_on_later_wakes(tmp_path: Path) -> None:
    """An answer ("don't worry, will handle later") closes the question for good: the settled
    ask is still shown on a later wake, so the model sees it was asked and answered."""
    calls = 0

    def decide(request: AskRequest) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return _always_asks()(request) if calls == 1 else v0.SILENT_DECIDE

    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: decide}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Issue 685"}))
        first: Message = await v0.wait_for(lambda: _first_ask(app))
        await v0.post(
            app, v0.outcome(first, result={"answer": "don't worry about it, will handle later"})
        )
        await v0.wait_for(lambda: len(v0.requests_for(agent, DECIDE)) >= 2)
        assert await app.state.runtime.settle(10.0)

        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Later page"}))
        await v0.wait_for(lambda: len(v0.requests_for(agent, DECIDE)) >= 3)
        later = v0.requests_for(agent, DECIDE)[2]
        assert first.id not in {item.get("id") for item in v0.block(later, "OPEN_WORK")}
        assert _asked(later) == [
            {
                "id": first.id,
                "target": "notes",
                "question": QUESTION,
                "about": [],
                "asked_at": _asked(later)[0]["asked_at"],
                "ended": "answered",
                "answer": "don't worry about it, will handle later",
            }
        ]


@pytest.mark.anyio
async def test_a_similar_ask_comes_with_the_users_past_answer_as_a_choice(tmp_path: Path) -> None:
    """#1045: the owner answered "me" once; the next similar question carries that answer as a
    quick choice, and the model sees the earlier answer in ``ASKED``."""
    calls = 0

    def decide(request: AskRequest) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        ask = {
            "target": "notes",
            "type": UI_ASK,
            "args": {"question": WHO if calls == 1 else WHO_NEXT},
            "about": [],
            "confidence": 0.9,
            "reason": "only the user knows",
            "expires_at": None,
        }
        return v0.decide([ask], review="Ask who takes it.")

    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: decide}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Issue 685"}))
        first: Message = await v0.wait_for(lambda: _first_ask(app))
        assert "options" not in first.payload, "the first ask has nothing to suggest yet"

        await v0.post(app, v0.outcome(first, result={"answer": "me"}))
        await v0.wait_for(lambda: len(v0.requests_for(agent, DECIDE)) >= 2)
        assert await app.state.runtime.settle(10.0)

        woken = v0.requests_for(agent, DECIDE)[1]
        assert [(a["question"], a["answer"]) for a in _asked(woken)] == [(WHO, "me")]
        second = (await _issued_asks(app))[1]
        assert second.payload["options"] == ["me"]
        assert second.payload["allow_free_text"] is True
