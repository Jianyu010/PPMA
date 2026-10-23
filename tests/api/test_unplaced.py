"""Core rule 12 (#262): PPMA never acts on a premise its own records contradict.

Domain-free, through the real API: an app event that jurisdiction finds responding to something
PPMA has no record of marks what it created ``unplaced``; the Commander may then only tell or ask
the user about it, and the Core tells the user when the model does not. A command whose declared
``premises`` resolve to nothing on record is withheld with the premise named. Every scripted
Commander answer tries to act anyway.
"""

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.envelope import Message
from ppma_contracts.manifest import EventTypeDecl
from ppma_contracts.standard import UI_ASK, UI_NOTIFY
from tests.api import system_helpers as v0

ADD_BLOCK = "notes.add_block"
PRESUPPOSES = "an invitation PPMA sent on the user's behalf"
REPLY = "notes.reply_received"
QUESTION = "Should I book the 2pm slot Alex accepted?"
OPTIONS = ["yes, book it", "No, I never sent that", "don't book it"]
"""The options PPMA's asks offer; an answer is picked by its index (#1119 F12, F15)."""


def _unplaced_jurisdiction(*apply: dict[str, Any]) -> dict[str, Any]:
    return {"apply": list(apply), "deviations": [], "unplaced": [PRESUPPOSES]}


def _add_block(
    about: Sequence[str], *, premises: Sequence[str] = (), reason: str = "act on it"
) -> dict[str, Any]:
    return {
        "target": "notes",
        "type": ADD_BLOCK,
        "args": {},
        "about": list(about),
        "premises": list(premises),
        "confidence": 0.9,
        "reason": reason,
        "expires_at": None,
    }


def _unplaced_ids(request: AskRequest) -> list[str]:
    return [
        str(entry["id"])
        for entry in v0.surface_entries(request)
        if isinstance(entry.get("unplaced"), dict)
    ]


async def _commands(app: Any) -> list[Message]:
    return [m for m in await v0.ledger_messages(app) if m.kind.value == "command"]


async def _unplaced_entries(app: Any) -> list[dict[str, Any]]:
    entries = await v0.records(app, "surface/entries/")
    return [
        e for e in entries.values() if e.get("unplaced") and e["lifecycle"]["state"] == "active"
    ]


async def _unmet_notes(app: Any, decision_id: str) -> list[str]:
    explanation = await v0.explain(app, decision_id)
    return [item.note or "" for item in explanation.basis if item.kind == "unmet"]


@pytest.mark.anyio
async def test_an_unplaced_response_is_told_to_the_user_and_not_acted_on(tmp_path: Path) -> None:
    """The Commander acts on the reply as if the invitation existed: the effect is withheld
    (bound to the entry, and again with no ``about``) and the Core tells the user instead."""

    def act_anyway(request: AskRequest) -> dict[str, Any]:
        ids = _unplaced_ids(request)
        assert ids, "the unplaced entry is on the surface, marked"
        return v0.decide([_add_block(ids), _add_block([], reason="confirm, no binding")])

    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Alex: 2pm works, see you there")),
            "ingest.jurisdiction": _unplaced_jurisdiction(v0.observe(0, confidence=0.8)),
            "command.decide": act_anyway,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event(REPLY, payload={"text": "2pm works"}))
        notice = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY))[-1]

        assert notice.target == "notes"
        assert PRESUPPOSES in notice.payload["body"]
        commands = await _commands(app)
        assert [m.type for m in commands] == [UI_NOTIFY], "no effect went out"

        (entry,) = await _unplaced_entries(app)
        assert entry["unplaced"] == {"presupposes": PRESUPPOSES, "app": "notes"}
        assert notice.decision_id is not None
        notes = await _unmet_notes(app, notice.decision_id)
        assert len(notes) == 2
        assert all("core rule 12" in note for note in notes)
        assert PRESUPPOSES in notes[0]


@pytest.mark.anyio
async def test_an_unplaced_response_with_no_entry_gets_an_episode(tmp_path: Path) -> None:
    """Jurisdiction keeps nothing but says the event is unplaced: the Core holds it in an episode,
    so the finding reaches the Commander as committed state, and the user is told."""
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Jordan cannot make it")),
            "ingest.jurisdiction": _unplaced_jurisdiction(),
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event(REPLY, payload={"text": "sorry, can't"}))
        notice = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY))[-1]

        (entry,) = await _unplaced_entries(app)
        assert entry["category"] == "episode"
        assert entry["tier"] == "situation"
        assert notice.payload["body"].startswith(entry["claim"]["text"])
        woke = v0.block(v0.requests_for(agent, "command.decide")[0], "WOKE_BY")
        assert "unplaced" in woke["kinds"]


@pytest.mark.anyio
async def test_asking_the_user_about_it_is_allowed_and_needs_no_core_notice(
    tmp_path: Path,
) -> None:
    def ask(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            [
                {
                    "target": "notes",
                    "type": UI_ASK,
                    "args": {"question": "Did you send this invitation yourself?"},
                    "about": _unplaced_ids(request),
                    "confidence": 0.8,
                    "reason": "only the user knows",
                    "expires_at": None,
                }
            ]
        )

    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Alex: 2pm works")),
            "ingest.jurisdiction": _unplaced_jurisdiction(v0.observe(0, confidence=0.8)),
            "command.decide": ask,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event(REPLY, payload={"text": "2pm works"}))
        await v0.stream_until(app, lambda m: m.type == UI_ASK)
        assert [m.type for m in await _commands(app)] == [UI_ASK]


@pytest.mark.anyio
async def test_a_superseded_unplaced_entry_can_be_acted_on(tmp_path: Path) -> None:
    """The user accounts for it; jurisdiction supersedes the unplaced entry with a placed one,
    and an effect bound to the new entry goes out."""

    def jurisdiction(request: AskRequest) -> dict[str, Any]:
        unplaced = [e["id"] for e in v0.surface_entries(request) if e.get("unplaced")]
        if not unplaced:
            return _unplaced_jurisdiction(v0.observe(0, confidence=0.8))
        return v0.jurisdiction(
            {
                "verb": "supersede",
                "args": {
                    "entry": unplaced[0],
                    "text": "Alex accepted my invite",
                    "confidence": 0.9,
                    "record": 0,
                },
                "reason": "the user sent it",
            }
        )

    def intake_answer(request: AskRequest) -> dict[str, Any]:
        """The user's correction, in the one ask a user event gets (#858): it supersedes the
        unplaced entry with a placed one."""
        unplaced = [e["id"] for e in v0.surface_entries(request) if e.get("unplaced")]
        if not unplaced:
            return v0.intake()
        return v0.intake(
            v0.record("I sent that invite"),
            apply=(
                {
                    "verb": "supersede",
                    "args": {
                        "entry": unplaced[0],
                        "text": "Alex accepted my invite",
                        "confidence": 0.9,
                        "record": 0,
                    },
                    "reason": "the user sent it",
                },
            ),
        )

    def decide(request: AskRequest) -> dict[str, Any]:
        if _unplaced_ids(request):
            return v0.SILENT_DECIDE
        placed = [e["id"] for e in v0.surface_entries(request) if "accepted" in str(e["text"])]
        return v0.decide([_add_block(placed, premises=placed)]) if placed else v0.SILENT_DECIDE

    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Alex: 2pm works")),
            "ingest.jurisdiction": jurisdiction,
            "ingest.intake": intake_answer,
            "command.decide": decide,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event(REPLY, payload={"text": "2pm works"}))
        await v0.stream_until(app, lambda m: m.type == UI_NOTIFY)
        await v0.post(app, v0.event("user.correction", payload={"text": "I sent that invite"}))
        effect = (await v0.stream_until(app, lambda m: m.type == ADD_BLOCK))[-1]
        assert effect.target == "notes"
        assert not await _unplaced_entries(app)


@pytest.mark.anyio
async def test_the_users_answer_to_an_ask_about_it_lets_ppma_act(tmp_path: Path) -> None:
    """The user answered PPMA's question about the unplaced entry: that answer accounts for it
    (ADR-0032 point 1), so an effect bound to the entry, citing the answered ask as its premise,
    goes out. Live 2026-10-22: the user chose "move tennis" and every move was withheld."""

    def decide(request: AskRequest) -> dict[str, Any]:
        unplaced = _unplaced_ids(request)
        answered = [a for a in v0.block(request, "ASKED") or [] if a["ended"] == "answered"]
        if not answered:
            return v0.decide(
                [
                    {
                        "target": "notes",
                        "type": UI_ASK,
                        "args": {"question": QUESTION, "options": OPTIONS},
                        "about": unplaced,
                        "confidence": 0.8,
                        "reason": "only the user knows",
                        "expires_at": None,
                    }
                ]
            )
        about = [entry for entry in answered[0]["about"] if entry in unplaced] or unplaced
        return v0.decide([_add_block(about, premises=[*about, answered[0]["id"]])])

    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Alex: 2pm works")),
            "ingest.jurisdiction": _unplaced_jurisdiction(v0.observe(0, confidence=0.8)),
            "command.decide": decide,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event(REPLY, payload={"text": "2pm works"}))
        ask = (await v0.stream_until(app, lambda m: m.type == UI_ASK))[-1]
        await v0.post(app, v0.outcome(ask, result={"answer": "yes, book it", "option_index": 0}))
        effect = (await v0.stream_until(app, lambda m: m.type == ADD_BLOCK))[-1]
        assert effect.target == "notes"
        assert effect.decision_id is not None
        assert not await _unmet_notes(app, effect.decision_id)


@pytest.mark.anyio
async def test_an_ask_naming_the_entry_only_as_a_premise_also_places_it(tmp_path: Path) -> None:
    """The model names the unplaced entry in ``premises`` only: the ask is still about it, so
    the user's answer accounts for it (#1119 F11)."""

    def decide(request: AskRequest) -> dict[str, Any]:
        unplaced = _unplaced_ids(request)
        answered = [a for a in v0.block(request, "ASKED") or [] if a["ended"] == "answered"]
        if not answered:
            ask = {
                "target": "notes",
                "type": UI_ASK,
                "args": {"question": QUESTION, "options": OPTIONS},
                "about": [],
                "premises": unplaced,
                "confidence": 0.8,
                "reason": "only the user knows",
                "expires_at": None,
            }
            return v0.decide([ask])
        return v0.decide([_add_block(unplaced, premises=unplaced)])

    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Alex: 2pm works")),
            "ingest.jurisdiction": _unplaced_jurisdiction(v0.observe(0, confidence=0.8)),
            "command.decide": decide,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event(REPLY, payload={"text": "2pm works"}))
        ask = (await v0.stream_until(app, lambda m: m.type == UI_ASK))[-1]
        await v0.post(app, v0.outcome(ask, result={"answer": "yes, book it", "option_index": 0}))
        effect = (await v0.stream_until(app, lambda m: m.type == ADD_BLOCK))[-1]
        assert effect.target == "notes"


@pytest.mark.anyio
async def test_a_later_denial_by_premise_takes_back_an_earlier_go_ahead(tmp_path: Path) -> None:
    """A first ask about the entry is answered yes; a second names it only as a premise and is
    answered no: the latest answer decides, so the effect stays withheld (#1119 F13)."""

    def ask(question: str, about: list[str], premises: list[str]) -> dict[str, Any]:
        return {
            "target": "notes",
            "type": UI_ASK,
            "args": {"question": question, "options": ["Yes", "No, I never sent that"]},
            "about": about,
            "premises": premises,
            "confidence": 0.8,
            "reason": "only the user knows",
            "expires_at": None,
        }

    def decide(request: AskRequest) -> dict[str, Any]:
        unplaced = [e["id"] for e in v0.surface_entries(request) if e.get("unplaced")]
        asked = v0.block(request, "ASKED") or []
        if not asked:
            return v0.decide([ask("Book the 2pm slot Alex accepted?", unplaced, [])])
        if len(asked) == 1:
            return v0.decide([ask("Did you send that invitation yourself?", [], unplaced)])
        return v0.decide([_add_block(unplaced), v0.notify([], title="Tried")])

    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Alex: 2pm works")),
            "ingest.jurisdiction": _unplaced_jurisdiction(v0.observe(0, confidence=0.8)),
            "command.decide": decide,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event(REPLY, payload={"text": "2pm works"}))
        first = (await v0.stream_until(app, lambda m: m.type == UI_ASK))[-1]
        await v0.post(app, v0.outcome(first, result={"answer": "Yes", "option_index": 0}))
        second = (await v0.stream_until(app, lambda m: m.type == UI_ASK and m.id != first.id))[-1]
        denial = {"answer": "No, I never sent that", "option_index": 1}
        await v0.post(app, v0.outcome(second, result=denial))
        notice = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY))[-1]
        assert ADD_BLOCK not in [m.type for m in await _commands(app)]
        assert notice.decision_id is not None
        notes = await _unmet_notes(app, notice.decision_id)
        assert any("core rule 12" in note for note in notes)


@pytest.mark.anyio
async def test_a_settled_typed_answer_resolves_as_a_premise(tmp_path: Path) -> None:
    """No unplaced entry: a free-text answer that refuses nothing is a premise on record, even
    after the ask settled (#1119 F17)."""
    state: dict[str, Any] = {"ask": None, "wakes_after_answer": 0}

    def decide(request: AskRequest) -> dict[str, Any]:
        ids = v0.external_ids(request)[:1]
        answered = [a for a in v0.block(request, "ASKED") or [] if a["ended"] == "answered"]
        if state["ask"] is None:
            state["ask"] = "issued"
            question = {
                "target": "notes",
                "type": UI_ASK,
                "args": {"question": "Which page should I add the block to?"},
                "about": ids,
                "confidence": 0.8,
                "reason": "only the user knows",
                "expires_at": None,
            }
            return v0.decide([question])
        if not answered:
            return v0.SILENT_DECIDE
        state["wakes_after_answer"] += 1
        if state["wakes_after_answer"] == 1:
            return v0.SILENT_DECIDE  # the answer's own wake settles the ask
        return v0.decide([_add_block(ids, premises=[answered[0]["id"]])])

    agent = FakeAgent(
        {"ingest.extract": v0.extract_title, "command.decide": decide}, clock=v0.utcnow
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        ask = (await v0.stream_until(app, lambda m: m.type == UI_ASK))[-1]
        await v0.post(app, v0.outcome(ask, result={"answer": "the Plan page"}))
        await v0.work_settled(app, ask.id)
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan v2"}))
        effect = (await v0.stream_until(app, lambda m: m.type == ADD_BLOCK))[-1]
        assert effect.decision_id is not None
        assert not await _unmet_notes(app, effect.decision_id)


@pytest.mark.parametrize(
    ("status", "answer"),
    [("rejected", None), ("executed", "No, I never sent that"), ("executed", "don't book it")],
)
@pytest.mark.anyio
async def test_an_unanswered_or_denied_ask_does_not_place_the_entry(
    tmp_path: Path, status: str, answer: str | None
) -> None:
    """Dismissing the question is no answer, and a denial accounts for nothing (#1119 F1): the
    effect stays withheld by rule 12, citing the ask as its premise or not."""

    def decide(request: AskRequest) -> dict[str, Any]:
        unplaced = _unplaced_ids(request)
        if not v0.block(request, "ASKED"):
            return v0.decide(
                [
                    {
                        "target": "notes",
                        "type": UI_ASK,
                        "args": {"question": QUESTION, "options": OPTIONS},
                        "about": unplaced,
                        "confidence": 0.8,
                        "reason": "only the user knows",
                        "expires_at": None,
                    }
                ]
            )
        asked = v0.block(request, "ASKED")[0]["id"]
        return v0.decide(
            [_add_block(unplaced, premises=[*unplaced, asked]), v0.notify([], title="Tried")]
        )

    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Alex: 2pm works")),
            "ingest.jurisdiction": _unplaced_jurisdiction(v0.observe(0, confidence=0.8)),
            "command.decide": decide,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event(REPLY, payload={"text": "2pm works"}))
        ask = (await v0.stream_until(app, lambda m: m.type == UI_ASK))[-1]
        picked = None if answer is None else OPTIONS.index(answer)
        result = None if answer is None else {"answer": answer, "option_index": picked}
        await v0.post(app, v0.outcome(ask, status=status, result=result))
        notice = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY))[-1]
        assert ADD_BLOCK not in [m.type for m in await _commands(app)]
        assert notice.decision_id is not None
        notes = await _unmet_notes(app, notice.decision_id)
        assert any("core rule 12" in note for note in notes)


@pytest.mark.anyio
async def test_a_command_whose_premise_does_not_resolve_is_withheld(tmp_path: Path) -> None:
    """No unplaced entry at all: a command declares a premise PPMA has no record of and is
    withheld with the premise named; one whose premise is a live entry goes out."""

    def decide(request: AskRequest) -> dict[str, Any]:
        ids = v0.external_ids(request)[:1]
        return v0.decide(
            [
                _add_block(ids, premises=["cmd-never-sent"], reason="follows up a sent command"),
                _add_block(ids, premises=ids, reason="follows up the entry"),
            ]
        )

    agent = FakeAgent(
        {"ingest.extract": v0.extract_title, "command.decide": decide}, clock=v0.utcnow
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        effect = (await v0.stream_until(app, lambda m: m.type == ADD_BLOCK))[-1]
        commands = await _commands(app)
        assert [m.type for m in commands] == [ADD_BLOCK]
        assert effect.decision_id is not None
        notes = await _unmet_notes(app, effect.decision_id)
        assert len(notes) == 1
        assert "cmd-never-sent" in notes[0]


@pytest.mark.anyio
async def test_outcomes_and_user_events_are_never_unplaced(tmp_path: Path) -> None:
    """A model that calls a ``user.*`` event unplaced changes nothing: the user's own words are
    never a response PPMA must place (and outcomes answer PPMA's work by construction)."""
    # A user event takes the one intake ask (#858), whose answer has no ``unplaced``: a model
    # that names one anyway is ignored, so the entry it observes is placed.
    unplaced_anyway = {
        **v0.intake(v0.record("I will be there"), apply=(v0.observe(0, confidence=0.8),)),
        "unplaced": [PRESUPPOSES],
    }
    agent = FakeAgent(
        {"ingest.intake": unplaced_anyway, "command.decide": v0.SILENT_DECIDE},
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("user.correction", payload={"text": "I will be there"}))

        async def ingested() -> bool:
            return bool(await v0.records(app, "surface/entries/"))

        await v0.wait_for(ingested)
        assert len(v0.requests_for(agent, "ingest.intake")) == 1
        assert not await _unplaced_entries(app)


@pytest.mark.anyio
async def test_the_core_tells_the_user_once(tmp_path: Path) -> None:
    """A later event reinforces the still-unplaced entry and the model stays silent again: the
    Core does not repeat its notice (#393 review)."""

    def jurisdiction(request: AskRequest) -> dict[str, Any]:
        unplaced = [e["id"] for e in v0.surface_entries(request) if e.get("unplaced")]
        if not unplaced:
            return _unplaced_jurisdiction(v0.observe(0, confidence=0.8))
        return v0.jurisdiction(
            {"verb": "reinforce", "args": {"entry": unplaced[0], "record": 0}, "reason": "again"}
        )

    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Alex: 2pm works")),
            "ingest.jurisdiction": jurisdiction,
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event(REPLY, payload={"text": "2pm works"}))
        await v0.stream_until(app, lambda m: m.type == UI_NOTIFY)
        await v0.post(app, v0.event(REPLY, payload={"text": "still on for 2pm"}))

        async def decided_twice() -> bool:
            decisions = await v0.records(app, "decisions/")
            woken = [d for d in decisions.values() if "silence" in str(d.get("rationale", ""))]
            return len(woken) >= 2

        await v0.wait_for(decided_twice)
        assert [m.type for m in await _commands(app)] == [UI_NOTIFY]


@pytest.mark.anyio
async def test_the_notice_never_goes_to_another_app(tmp_path: Path) -> None:
    """The reply came in an app that is not registered: no other app gets the user's world; the
    miss is recorded (#393 review)."""
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Alex: 2pm works")),
            "ingest.jurisdiction": _unplaced_jurisdiction(v0.observe(0, confidence=0.8)),
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("mail.reply_received", app="mail", payload={"text": "2pm"}))

        async def missed() -> bool:
            decisions = await v0.records(app, "decisions/")
            return "'mail' the event came in is not registered" in json.dumps(decisions)

        await v0.wait_for(missed)
        assert not await _commands(app)


@pytest.mark.anyio
async def test_a_ui_command_may_name_the_unplaced_entry_as_its_premise(tmp_path: Path) -> None:
    """The model's honest ask names the unplaced entry in ``premises`` (as live models do): it
    issues, and the Core adds no notice of its own. A ``ui.*`` premise that resolves to nothing
    is still withheld (#262 live check)."""

    def ask(request: AskRequest) -> dict[str, Any]:
        ids = _unplaced_ids(request)
        return v0.decide(
            [
                {
                    "target": "notes",
                    "type": UI_ASK,
                    "args": {"question": "I have no record of this invitation. Is it on?"},
                    "about": [],
                    "premises": ids,
                    "confidence": 0.8,
                    "reason": "only the user knows",
                    "expires_at": None,
                },
                {
                    "target": "notes",
                    "type": UI_NOTIFY,
                    "args": {"title": "Sent", "body": "Your invitation went out."},
                    "about": ids,
                    "premises": ["cmd-never-sent"],
                    "confidence": 0.8,
                    "reason": "follows up a sent command",
                    "expires_at": None,
                },
            ]
        )

    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Alex: 2pm works")),
            "ingest.jurisdiction": _unplaced_jurisdiction(v0.observe(0, confidence=0.8)),
            "command.decide": ask,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event(REPLY, payload={"text": "2pm works"}))
        asked = (await v0.stream_until(app, lambda m: m.type == UI_ASK))[-1]
        assert [m.type for m in await _commands(app)] == [UI_ASK], "no Core notice"
        assert asked.decision_id is not None
        notes = await _unmet_notes(app, asked.decision_id)
        assert len(notes) == 1
        assert "cmd-never-sent" in notes[0]


@pytest.mark.anyio
async def test_an_unplaced_response_still_teaches_existing_entries(tmp_path: Path) -> None:
    """Jurisdiction finds the reply unplaced and reinforces an existing entry with it: the
    reinforce applies (owner, ADR-0032 Amendment 1 point 2 deferred: learn from every event), and
    only the entry the reply created is marked."""

    def jurisdiction(request: AskRequest) -> dict[str, Any]:
        existing = [e["id"] for e in v0.surface_entries(request)]
        if not existing:
            return v0.jurisdiction(v0.observe(0, confidence=0.8))
        return _unplaced_jurisdiction(
            v0.observe(0, confidence=0.8),
            {"verb": "reinforce", "args": {"entry": existing[0], "record": 0}, "reason": "more"},
        )

    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Tennis with Alex")),
            "ingest.jurisdiction": jurisdiction,
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Tennis"}))

        async def one_entry() -> bool:
            return len(await v0.records(app, "surface/entries/")) == 1

        await v0.wait_for(one_entry)
        ((key, before),) = (await v0.records(app, "surface/entries/")).items()
        await v0.post(app, v0.event(REPLY, payload={"text": "2pm works"}))
        notice = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY))[-1]

        after = (await v0.records(app, "surface/entries/"))[key]
        assert len(after["evidence"]) == len(before["evidence"]) + 1
        assert not after.get("unplaced")
        (marked,) = await _unplaced_entries(app)
        assert marked["entry_id"] != before["entry_id"]
        assert notice.decision_id is not None


@pytest.mark.anyio
async def test_the_episode_of_an_unplaced_response_says_what_the_event_said(
    tmp_path: Path,
) -> None:
    """With no entry kept, the Core's episode carries what the event says, not a generic line,
    and the notice names the presupposition once."""
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Jordan cannot make Saturday")),
            "ingest.jurisdiction": _unplaced_jurisdiction(),
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event(REPLY, payload={"text": "sorry, can't"}))
        notice = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY))[-1]

        (entry,) = await _unplaced_entries(app)
        assert entry["claim"]["text"] == "Jordan cannot make Saturday"
        body = notice.payload["body"]
        assert body.count("no record of") == 1
        assert PRESUPPOSES in body


@pytest.mark.anyio
async def test_a_blank_unplaced_answer_changes_nothing(tmp_path: Path) -> None:
    """``unplaced: [" "]`` names nothing: the event is placed, and its reinforce still applies."""

    def jurisdiction(request: AskRequest) -> dict[str, Any]:
        existing = [e["id"] for e in v0.surface_entries(request)]
        if not existing:
            return v0.jurisdiction(v0.observe(0, confidence=0.8))
        reinforce = {"verb": "reinforce", "args": {"entry": existing[0], "record": 0}}
        return {"apply": [{**reinforce, "reason": "more"}], "deviations": [], "unplaced": [" "]}

    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Tennis with Alex")),
            "ingest.jurisdiction": jurisdiction,
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Tennis"}))

        async def evidence(count: int) -> bool:
            entries = await v0.records(app, "surface/entries/")
            return any(len(e["evidence"]) == count for e in entries.values())

        await v0.wait_for(lambda: evidence(1))
        await v0.post(app, v0.event(REPLY, payload={"text": "2pm works"}))
        await v0.wait_for(lambda: evidence(2))
        assert not await _unplaced_entries(app)


@pytest.mark.anyio
async def test_an_unplaced_answer_that_names_nothing_changes_nothing(tmp_path: Path) -> None:
    """A model that writes its "no" into ``unplaced`` ("nothing — the user opened the PR
    himself", "none") names no presupposition: the event is placed and nobody is told (#1278)."""
    nothing = ["nothing — the user opened the PR himself", "None", "N/A.", "nothing"]
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("The user opened PR #12")),
            "ingest.jurisdiction": {
                "apply": [v0.observe(0, confidence=0.8)],
                "deviations": [],
                "unplaced": nothing,
            },
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event(REPLY, payload={"text": "opened #12"}))

        async def ingested() -> bool:
            return bool(await v0.records(app, "surface/entries/"))

        await v0.wait_for(ingested)
        assert not await _unplaced_entries(app)
        assert not await _commands(app)


@pytest.mark.anyio
async def test_an_event_type_that_never_responds_to_ppma_is_never_unplaced(
    tmp_path: Path,
) -> None:
    """An app declares an event type ``responds_to_ppma: false`` (activity it observes, never a
    reply to PPMA): a model that calls it unplaced anyway changes nothing (#1278)."""
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("A review round on PR #12 found no blockers")),
            "ingest.jurisdiction": _unplaced_jurisdiction(v0.observe(0, confidence=0.8)),
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    observed = EventTypeDecl(
        type=REPLY,
        description="Activity the app observes",
        payload_schema={"type": "object"},
        responds_to_ppma=False,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest().model_copy(update={"emits": (observed,)}))
        await v0.post(app, v0.event(REPLY, payload={"text": "round 3: no blockers"}))

        async def ingested() -> bool:
            return bool(await v0.records(app, "surface/entries/"))

        await v0.wait_for(ingested)
        assert not await _unplaced_entries(app)
        assert not await _commands(app)


@pytest.mark.anyio
async def test_the_notice_says_what_ppma_cannot_connect(tmp_path: Path) -> None:
    """The notice reads as plain words: it names the response, what it seems to answer and
    that PPMA will not act on it; no internal "cannot place" title (#1278)."""
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Alex: 2pm works")),
            "ingest.jurisdiction": _unplaced_jurisdiction(v0.observe(0, confidence=0.8)),
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event(REPLY, payload={"text": "2pm works"}))
        notice = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY))[-1]

        assert notice.payload["title"] == "A reply PPMA can't connect"
        assert notice.payload["body"] == (
            f"Alex: 2pm works. It looks like a response to {PRESUPPOSES}, which PPMA has no "
            "record of. PPMA won't act on it; if you did that yourself, tell PPMA."
        )
