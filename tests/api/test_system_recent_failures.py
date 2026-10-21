"""Ask only answerable questions (#1046): what PPMA cannot act on, it does not ask.

PPMA asked "who should take this forward, or can PPMA take it?" although the owner had answered
before that PPMA cannot do that now, and PPMA's own attempt (a tool command) had just failed.
Now every decide sees ``RECENT_FAILURES`` (the failed and rejected commands and dispatches of
the last two weeks), the framing tells the model not to ask what it cannot act on, and the Core
withholds such an ask itself (spec §14 rule 17) until something changes: a newer successful
outcome of the same tool on the same entry.
"""

from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.envelope import Message
from ppma_contracts.standard import UI_ASK
from tests.api import system_helpers as v0

DECIDE = "command.decide"
QUESTION = "Who should take the Core review forward, or can PPMA take it?"


def _ask(about: list[str]) -> dict[str, Any]:
    return {
        "target": "notes",
        "type": UI_ASK,
        "args": {"question": QUESTION, "options": ["Assign it to someone", "PPMA takes it"]},
        "about": about,
        "confidence": 0.9,
        "reason": "only the user knows",
        "expires_at": None,
    }


def _assign(about: list[str]) -> dict[str, Any]:
    return {
        "target": "notes",
        "type": "notes.add_block",
        "args": {"text": "who takes the Core review forward"},
        "about": about,
        "confidence": 0.9,
        "reason": "act on the answer",
        "expires_at": None,
    }


async def _messages_of(app: Any, type_: str) -> list[Message]:
    return [m for m in await v0.ledger_messages(app) if m.type == type_]


async def _first_of(app: Any, type_: str) -> Message | None:
    found = await _messages_of(app, type_)
    return found[0] if found else None


async def _on_record(app: Any, text: str) -> bool:
    records = await v0.state_of(app).list(v0.SPACE, prefix="")
    return any(text in str(r.value) for r in records)


@pytest.mark.anyio
async def test_an_ask_whose_answer_failed_to_act_is_not_asked_again_until_something_changes(
    tmp_path: Path,
) -> None:
    entry: list[str] = []
    calls: list[AskRequest] = []

    def decide(request: AskRequest) -> dict[str, Any]:
        calls.append(request)
        if not entry:
            entry.extend(v0.external_ids(request)[:1])
        # 1 the event wake asks; 2 the answer wake tries the tool; 3 the failure wake asks again
        # (withheld); 4 a new event tries the tool again; 5 the success wake asks again (issued).
        if len(calls) in (2, 4):
            return v0.decide([_assign(entry)], review="Try the tool.")
        return v0.decide([_ask(entry)], review="Ask.")

    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: decide}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(
            app,
            v0.event("notes.page_saved", payload={"title": "Who takes the Core review forward"}),
        )
        first = await v0.wait_for(lambda: _first_of(app, UI_ASK))
        assert "RECENT_FAILURES" not in {b.label for b in calls[0].context}, "nothing failed yet"

        # the owner answers: PPMA cannot do that now; the Commander tries the tool anyway
        await v0.post(app, v0.outcome(first, result={"answer": "PPMA cannot do that now"}))
        attempt = await v0.wait_for(lambda: _first_of(app, "notes.add_block"))
        assert len(calls) >= 2
        assert await app.state.runtime.settle(10.0)

        # the tool fails: the same question comes back on the failure's wake
        await v0.post(
            app, v0.outcome(attempt, status="failed", result={"error": "no access to the repo"})
        )
        await v0.wait_for(lambda: len(calls) >= 3)
        assert await app.state.runtime.settle(10.0)
        failures = v0.block(calls[2], "RECENT_FAILURES")
        assert [item["what"] for item in failures] == ["notes.add_block"]
        assert failures[0]["outcome"] == "failed"
        assert failures[0]["about"] == entry
        assert "no access to the repo" in failures[0]["reason"]
        assert [m.id for m in await _messages_of(app, UI_ASK)] == [first.id], (
            "withheld, not reissued"
        )
        assert await _on_record(app, "could not act on")

        # something changes: the same tool succeeds on the same entry, and the question is
        # worth asking again
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Later page"}))
        await v0.wait_for(lambda: len(calls) >= 4)
        assert await app.state.runtime.settle(10.0)
        retry = (await _messages_of(app, "notes.add_block"))[-1]
        await v0.post(app, v0.outcome(retry, result={"block_id": "b1"}))
        await v0.wait_for(lambda: len(calls) >= 5)
        assert await app.state.runtime.settle(10.0)
        asks = await _messages_of(app, UI_ASK)
        assert len(asks) == 2, "asked again once the tool works on that entry"
