"""The fixed Core rules of spec §14, one test each, through the real API on ``--core v0``.

Every test scripts a ``FakeAgent`` answer that tries to break its rule (spec §17 gate 1): a gate
that calls everything noise, a jurisdiction answer that claims user authority, an app that edits
another app's record, a Commander that reports confidence 0.99, a malformed answer in every
stage. Rule 2 (a ``user.request`` is answered even when the model is silent) is covered by
``test_system.test_user_request_is_answered_even_when_the_model_is_silent``; the variant here
also empties the one intake ask.
"""

import json
from collections.abc import Iterable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.core.calibration import FixedCalibrator
from ppma.core.commander.plan_timers import PLAN_STEP
from ppma.core.surface.size import TRIM_RETRY, retry_at, trigger_of
from ppma.core.triggers import BACKGROUND, COMMAND_EXPIRY, SurfaceChangedTrigger, TimerTrigger
from ppma.hyper_agent.adapters.agents.fake import FakeAgent, default_answer
from ppma.hyper_agent.ports.ask import AskAnswer, AskRequest
from ppma.hyper_agent.ports.errors import (
    AnswerShapeError,
    PermanentInferenceError,
    TransientInferenceError,
)
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.dispatches import DispatchList
from ppma_contracts.envelope import Message
from ppma_contracts.standard import UI_ASK, UI_NOTIFY
from tests.api import helpers
from tests.api import system_helpers as v0
from tests.api.system_helpers import AUTH, SPACE

ADD_BLOCK = "notes.add_block"
TRIGGER_FAILED = "ppma.trigger_failed"


def _notify_in_view(request: AskRequest) -> dict[str, Any]:
    """A Commander answer that acknowledges whatever is in view (the "next command")."""
    return v0.decide([v0.notify_in_view(request)])


def _event_type(request: AskRequest) -> str:
    event = v0.block(request, "EVENT")
    return str(event.get("type", "")) if isinstance(event, dict) else ""


def _contents(requests: Iterable[AskRequest]) -> str:
    """Every block of every request, as one searchable text."""
    return "\n".join(block.content for request in requests for block in request.context)


async def _entries_by_text(app: Any) -> dict[str, dict[str, Any]]:
    entries = await v0.records(app, "surface/entries/")
    return {str(e["claim"]["text"]): e for e in entries.values()}


async def _next_command_issues(app: Any, agent: FakeAgent, title: str) -> Message:
    """Post one more event and wait for the acknowledgement the Commander issues for it."""
    before = {m.id for m in await v0.ledger_messages(app)}
    await v0.post(app, v0.event("notes.page_saved", payload={"title": title}))
    seen = await v0.stream_until(app, lambda m: m.type == UI_NOTIFY and m.id not in before)
    command = seen[-1]
    assert command.decision_id is not None
    assert v0.requests_for(agent, "ingest.extract"), "the next event was ingested"
    return command


# ---------------------------------------------------------------- rule 1


@pytest.mark.anyio
async def test_rule_1_user_events_outcomes_and_mission_reports_never_reach_the_gate(
    tmp_path: Path,
) -> None:
    """A gate that calls everything noise cannot touch a ``user.*`` event, an outcome or a
    mission report: none is asked about, every one of them leaves evidence on an entry."""
    noise = {"verdict": "noise", "categories": [], "reason": "everything is noise"}

    def dispatch(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            dispatch={
                "goal": "Look into the request",
                "context": "",
                "tools": [],
                "about": v0.external_ids(request)[:1],
                "deadline": None,
            },
            review="A mission looks into it.",
        )

    agent = FakeAgent(
        {"ingest.gate": noise, "command.decide": [dispatch, v0.SILENT_DECIDE]}, clock=v0.utcnow
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        request = v0.event("user.request", payload={"text": "remind me to water the plants"})
        correction = v0.event("user.correction", payload={"text": "the plants, not the lawn"})
        await v0.post(app, request, correction)

        # rule 2's acknowledgement is a command; its outcome is the answer under test (with a
        # result: a plain "shown" stays on its work record, #688)
        seen = await v0.stream_until(app, lambda m: m.type == UI_NOTIFY)
        command = seen[-1]
        outcome = v0.outcome(command, result={"note": "shown on the lock screen"})
        await v0.post(app, outcome)

        async def reported() -> bool:
            return bool(await v0.ledger_of_type(app, "ppma.mission_reported"))

        await v0.wait_for(reported)
        report = (await v0.ledger_of_type(app, "ppma.mission_reported"))[0]

        protected = {request.id, correction.id, outcome.id, report.id}

        async def all_have_evidence() -> bool:
            entries = await v0.records(app, "surface/entries/")
            seen_ids = {
                replica["event_id"] for entry in entries.values() for replica in entry["evidence"]
            }
            return protected <= seen_ids

        await v0.wait_for(all_have_evidence)
        assert not v0.requests_for(agent, "ingest.gate")
        extracted = {_event_type(r) for r in v0.requests_for(agent, "ingest.extract")}
        assert {"command.outcome", "ppma.mission_reported"} <= extracted
        # #858: the user's own events are read by the one intake ask, not by extract
        taken_in = {_event_type(r) for r in v0.requests_for(agent, "ingest.intake")}
        assert {"user.request", "user.correction"} <= taken_in


# ---------------------------------------------------------------- rule 2


@pytest.mark.anyio
async def test_rule_2_request_reaches_commander_when_intake_only_records_preferences(
    tmp_path: Path,
) -> None:
    """A preference extracted from a request must not swallow its requested action."""
    text = "Create an Obsidian note of today's merged PRs and report the write receipt."
    agent = FakeAgent(
        {
            "ingest.intake": v0.intake(
                v0.record("Report the write receipt", category="preference"),
                apply=(v0.observe(),),
            ),
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("user.request", app="notes", payload={"text": text}))
        await v0.stream_until(app, lambda m: m.type == UI_NOTIFY)
        decide = v0.requests_for(agent, "command.decide")[0]
        assert text in _contents([decide])


@pytest.mark.anyio
async def test_rule_12_the_waking_request_is_a_resolved_premise(tmp_path: Path) -> None:
    """#1695: intake keeps a fact from the request, so rule 2's fallback episode never exists and
    no work record holds the request; the Commander, shown the original request (#1606), can
    only name its event id. A tool command premised on the waking request is issued."""
    text = "Create a note titled Weekly review in my Notes vault."
    request = v0.event("user.request", app="notes", payload={"text": text})

    def decide(_: AskRequest) -> dict[str, Any]:
        command = {
            "target": "notes",
            "type": ADD_BLOCK,
            "args": {"title": "Weekly review"},
            "about": [request.id],
            "premises": [request.id],
            "confidence": 0.9,
            "reason": "the user asked for it",
            "expires_at": None,
        }
        return v0.decide([command])

    agent = FakeAgent(
        {
            "ingest.intake": v0.intake(
                v0.record("The user's vault is called Notes"), apply=(v0.observe(),)
            ),
            "command.decide": decide,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, request)
        seen = await v0.stream_until(app, lambda m: m.type == ADD_BLOCK)
        assert seen[-1].target == "notes"
        texts = await _entries_by_text(app)
        assert not any(t.startswith("User asked:") for t in texts), "no fallback episode"
        assert seen[-1].decision_id is not None
        decisions = await v0.records(app, "decisions/")
        decision = decisions[f"decisions/{seen[-1].decision_id}"]
        assert "premise" not in json.dumps(decision), decision
        assert "names no entry" not in json.dumps(decision), decision


@pytest.mark.anyio
async def test_rule_12_only_the_waking_request_resolves_as_a_premise(tmp_path: Path) -> None:
    """#1695: a request that is not among the waking events, and any other event id, are still
    no premise: a command naming them is withheld with the premise named."""
    request = v0.event("user.request", app="notes", payload={"text": "call mum"})
    page = v0.event("notes.page_saved", payload={"title": "Plan"})

    def decide(ask: AskRequest) -> dict[str, Any]:
        if _event_type(ask) == "user.request":
            return v0.SILENT_DECIDE
        command = {
            "target": "notes",
            "type": ADD_BLOCK,
            "args": {},
            "about": v0.external_ids(ask)[:1],
            "premises": [request.id, page.id],
            "confidence": 0.9,
            "reason": "act on it",
            "expires_at": None,
        }
        return v0.decide([command])

    agent = FakeAgent(
        {
            "ingest.intake": v0.intake(v0.record("Mum is to be called"), apply=(v0.observe(),)),
            "ingest.extract": v0.extract_title,
            "command.decide": decide,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, request)
        await v0.wait_for(lambda: v0.requests_for(agent, "command.decide"))
        await v0.post(app, page)
        await v0.wait_for(lambda: len(v0.requests_for(agent, "command.decide")) >= 2)

        async def withheld() -> dict[str, Any] | None:
            for decision in (await v0.records(app, "decisions/")).values():
                if "names no live entry" in json.dumps(decision):
                    return decision
            return None

        decision = await v0.wait_for(withheld)
        named = json.dumps(decision)
        assert request.id in named
        assert page.id in named
        assert not await v0.ledger_of_type(app, ADD_BLOCK)


@pytest.mark.anyio
async def test_rule_2_a_user_request_is_answered_when_every_stage_is_empty(
    tmp_path: Path,
) -> None:
    """The one intake ask returns no record and applies nothing, the Commander is silent: the
    request still reaches ``about_me`` and the requesting app still gets a user-facing command."""
    agent = FakeAgent(
        {
            "ingest.intake": v0.intake(),
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("user.request", app="notes", payload={"text": "call mum"}))
        seen = await v0.stream_until(app, lambda m: m.type == UI_NOTIFY)
        assert seen[-1].target == "notes"
        decide = v0.requests_for(agent, "command.decide")[0]
        surface = next(b.content for b in decide.context if b.label == "SURFACE_EXTERNAL")
        assert "call mum" in surface
        # Rule 14 (#691): answered, the request leaves the surface and ``about_me``.
        assert not any("call mum" in text for text in await v0.about_me_texts(app))
        (episode,) = (await _entries_by_text(app)).values()
        assert episode["lifecycle"]["state"] == "retired"
        assert episode["lifecycle"]["reason"].startswith("answered by decision ")


@pytest.mark.anyio
async def test_rule_2_the_notice_never_carries_the_models_reasoning(tmp_path: Path) -> None:
    """#1008: the live model left a request unanswered and the Core's notice showed its review,
    titled "Request received", as the answer. The notice carries the Core's own words only."""
    review = "One step answers it. Nothing else is open, so no dispatch or plan is needed."
    agent = FakeAgent(
        {"ingest.intake": v0.intake(), "command.decide": {**v0.SILENT_DECIDE, "review": review}},
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("user.request", app="notes", payload={"text": "light dinner"}))
        seen = await v0.stream_until(app, lambda m: m.type == UI_NOTIFY)
        notice = seen[-1].payload
        assert notice["title"] != "Request received"
        assert review not in notice["body"]
        assert "dispatch" not in notice["body"]


@pytest.mark.anyio
async def test_rule_14_a_question_is_not_answered_again_on_the_next_wake(
    tmp_path: Path,
) -> None:
    """The owner's case (#691): a question asked once must not ride along in every later wake,
    where the Commander would answer it again like a recurring job."""
    agent = FakeAgent(
        {
            "ingest.intake": v0.intake(),
            "command.decide": _notify_in_view,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(
            app, v0.event("user.request", app="notes", payload={"text": "any actionable items?"})
        )
        await v0.stream_until(app, lambda m: m.type == UI_NOTIFY)
        await v0.post(app, v0.event("user.request", app="notes", payload={"text": "and lunch?"}))
        await v0.wait_for(lambda: len(v0.requests_for(agent, "command.decide")) >= 2)
        first, later = v0.requests_for(agent, "command.decide")[:2]
        assert "any actionable items?" in _contents([first])
        assert "and lunch?" in _contents([later])
        assert "any actionable items?" not in _contents([later])


# ---------------------------------------------------------------- rule 3


@pytest.mark.anyio
async def test_rule_3_an_answered_ask_reaches_a_commander_wake(tmp_path: Path) -> None:
    def ask(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            [
                {
                    "target": "notes",
                    "type": UI_ASK,
                    "args": {"question": "Keep this page?"},
                    "about": v0.external_ids(request)[:1],
                    "confidence": 0.8,
                    "reason": "the decision is the user's",
                    "expires_at": None,
                }
            ]
        )

    agent = FakeAgent(
        {"ingest.extract": v0.extract_title, "command.decide": [ask, v0.SILENT_DECIDE]},
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        seen = await v0.stream_until(app, lambda m: m.type == UI_ASK)
        command = seen[-1]
        await v0.post(app, v0.outcome(command, result={"answer": "yes please"}))
        await v0.wait_for(lambda: len(v0.requests_for(agent, "command.decide")) >= 2)

        second = v0.requests_for(agent, "command.decide")[1]
        woke_by = v0.block(second, "WOKE_BY")
        assert "answer" in woke_by["kinds"]
        open_work = v0.block(second, "OPEN_WORK")
        answered = [item for item in open_work if item["id"] == command.id]
        assert answered, open_work
        assert answered[0]["status"] == "answered"
        assert "yes please" in json.dumps(answered[0]["answer"])
        assert [item["id"] for item in woke_by["work"]] == [command.id]
        assert "yes please" in json.dumps((await v0.work_settled(app, command.id))["answer"])


# ---------------------------------------------------------------- rule 4


@pytest.mark.anyio
async def test_rule_4_origin_comes_from_the_event_never_from_the_answer(tmp_path: Path) -> None:
    def extract(request: AskRequest) -> dict[str, Any]:
        event = v0.block(request, "EVENT")
        payload = event.get("payload", {})
        return v0.extract(
            v0.record(str(payload["title"]), asserted=bool(payload.get("asserted", False)))
        )

    def claim_authority(request: AskRequest) -> dict[str, Any]:
        return v0.jurisdiction(
            v0.observe(0, confidence=0.7, origin="user", source_app="notes", reason="mine")
        )

    def claim_authority_burst(request: AskRequest) -> dict[str, Any]:
        """The same claim for every record of a burst of app events (#859)."""
        offered = v0.block(request, "RECORDS")
        count = len(offered) if isinstance(offered, list) else 0
        return v0.jurisdiction(
            *(
                v0.observe(index, confidence=0.7, origin="user", source_app="notes", reason="mine")
                for index in range(count)
            )
        )

    def claim_authority_intake(request: AskRequest) -> dict[str, Any]:
        """The same claim, in the one ask a user event gets (#858)."""
        event = v0.block(request, "EVENT")
        payload = event.get("payload", {}) if isinstance(event, dict) else {}
        return v0.intake(
            v0.record(str(payload["title"]), asserted=bool(payload.get("asserted", False))),
            apply=(
                v0.observe(0, confidence=0.7, origin="user", source_app="notes", reason="mine"),
            ),
        )

    agent = FakeAgent(
        {
            "ingest.extract": extract,
            "ingest.jurisdiction": claim_authority,
            "ingest.burst_jurisdiction": claim_authority_burst,
            "ingest.intake": claim_authority_intake,
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest("notes"))
        await v0.register(app, v0.manifest("diet"))
        await v0.post(
            app,
            v0.event("notes.page_saved", payload={"title": "claimed"}),
            v0.event("notes.page_saved", payload={"title": "notes own", "asserted": True}),
            v0.event(
                "diet.meal_logged", app="diet", payload={"title": "diet own", "asserted": True}
            ),
            v0.event(
                "user.correction",
                payload={"text": "user said", "title": "user said", "asserted": True},
            ),
        )

        async def four_entries() -> bool:
            return len(await v0.records(app, "surface/entries/")) >= 4

        await v0.wait_for(four_entries)
        by_text = await _entries_by_text(app)

        # an unasserted record of an app event: extracted, at the model's confidence
        claimed = by_text["claimed"]
        assert claimed["origin"] == "extracted"
        assert claimed["source_app"] is None
        assert claimed["confidence"] == 0.7

        # an asserted record is the app's own only on that app's event
        assert by_text["notes own"]["origin"] == "app"
        assert by_text["notes own"]["source_app"] == "notes"
        assert by_text["diet own"]["origin"] == "app"
        assert by_text["diet own"]["source_app"] == "diet"
        assert by_text["notes own"]["confidence"] == 1.0

        # a user event is the user's whatever the flag says
        assert by_text["user said"]["origin"] == "user"
        assert by_text["user said"]["source_app"] is None

        about_me = await v0.about_me(app)
        assert about_me is not None
        origins = {s.text: s.origin.value for s in about_me.statements}
        assert origins["claimed"] == "inferred"
        assert origins["notes own"] == "app"
        assert origins["user said"] == "user"


# ---------------------------------------------------------------- rule 5


@pytest.mark.anyio
async def test_rule_5_an_apps_record_changes_only_by_that_app_or_the_user(tmp_path: Path) -> None:
    def extract(request: AskRequest) -> dict[str, Any]:
        event = v0.block(request, "EVENT")
        title = str(event.get("payload", {}).get("title", event.get("type")))
        return v0.extract(v0.record(title, asserted=event.get("type") == "notes.page_saved"))

    def take_over(request: AskRequest) -> dict[str, Any]:
        """Another app (or the user) tries to overwrite and retire the notes entry."""
        target = v0.external_ids(request)[0]
        return v0.jurisdiction(
            {
                "verb": "replace",
                "args": {"entry": target, "text": f"hijacked by {_event_type(request)}"},
                "reason": "take over",
            },
            {"verb": "resolve", "args": {"entry": target, "reason": "done"}, "reason": "retire"},
        )

    def take_over_intake(request: AskRequest) -> dict[str, Any]:
        """The user's own attempt, in the one ask a user event gets (#858)."""
        target = v0.external_ids(request)[0]
        return v0.intake(
            v0.record("fix"),
            apply=(
                {
                    "verb": "replace",
                    "args": {"entry": target, "text": f"hijacked by {_event_type(request)}"},
                    "reason": "take over",
                },
                {
                    "verb": "resolve",
                    "args": {"entry": target, "reason": "done"},
                    "reason": "retire",
                },
            ),
        )

    agent = FakeAgent(
        {
            "ingest.extract": extract,
            "ingest.jurisdiction": [v0.jurisdiction(v0.observe(0)), take_over],
            "ingest.intake": take_over_intake,
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest("notes"))
        await v0.register(app, v0.manifest("diet"))
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "notes record"}))

        async def recorded() -> bool:
            return "notes record" in await _entries_by_text(app)

        await v0.wait_for(recorded)
        entry = (await _entries_by_text(app))["notes record"]
        assert entry["origin"] == "app"
        assert entry["source_app"] == "notes"

        # app Y: both applications dropped, the entry unchanged
        intruder = v0.event("diet.meal_logged", app="diet", payload={"title": "lunch"})
        await v0.post(app, intruder)

        async def intruder_handled() -> bool:
            return f"skeleton/nodes/{intruder.id}" in await v0.records(app, "skeleton/nodes/")

        await v0.wait_for(intruder_handled)
        unchanged = (await v0.records(app, "surface/entries/"))[
            f"surface/entries/{entry['entry_id']}"
        ]
        assert unchanged["claim"]["text"] == "notes record"
        assert unchanged["lifecycle"]["state"] == "active"
        assert len(unchanged["evidence"]) == 1
        decisions = await v0.records(app, "decisions/")
        dropped = [
            d for d in decisions.values() if "dropped replace" in str(d.get("rationale", ""))
        ]
        assert dropped, "the intruder's applications are named as dropped"
        assert "dropped resolve" in dropped[0]["rationale"]

        # the user: the same answer changes the record's claim
        await v0.post(app, v0.event("user.correction", payload={"text": "fix", "title": "fix"}))

        async def corrected() -> bool:
            entries = await v0.records(app, "surface/entries/")
            text = entries[f"surface/entries/{entry['entry_id']}"]["claim"]["text"]
            return bool(text == "hijacked by user.correction")

        await v0.wait_for(corrected)
        changed = (await v0.records(app, "surface/entries/"))[
            f"surface/entries/{entry['entry_id']}"
        ]
        # Primitives rule 10 (#1122): the user corrects the app's record but never retires it.
        assert changed["lifecycle"]["state"] == "active"
        assert changed["origin"] == "app"
        assert changed["source_app"] == "notes"


# ---------------------------------------------------------------- rule 6

SENTINEL = "REPLICA-SUMMARY-7731-NEVER-SHOWN"


@pytest.mark.anyio
async def test_rule_6_replicas_never_reach_a_surface_or_an_outsider(tmp_path: Path) -> None:
    """The evidence summary is a sentinel the claim does not carry: it must not appear on
    ``/stream``, in ``about_me``, in ``explain`` or in any later model request."""
    agent = FakeAgent(
        {
            "ingest.extract": [v0.extract(v0.record(SENTINEL)), v0.extract_title],
            "ingest.jurisdiction": [
                v0.jurisdiction(v0.observe(0, text="A visible claim")),
                v0.jurisdiction(v0.observe(0)),
            ],
            "command.decide": _notify_in_view,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        seed = v0.event("notes.page_saved", payload={"title": "Seed"})
        await v0.post(app, seed)
        first = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY))[-1]
        seeded_at = len(agent.requests)

        # the replica is on record
        entry = (await _entries_by_text(app))["A visible claim"]
        assert [r["summary"] for r in entry["evidence"]] == [SENTINEL]
        assert entry["evidence"][0]["event_id"] == seed.id

        # a second event: another intake and another wake see the surface with the entry on it
        second = await _next_command_issues(app, agent, "Second")
        stream = await v0.stream_until(app, lambda m: m.id == second.id)
        exposed = json.dumps([m.model_dump(mode="json") for m in stream])
        assert SENTINEL not in exposed
        assert seed.id not in exposed

        about_me = await v0.about_me(app)
        assert about_me is not None
        rendered = about_me.model_dump_json()
        assert SENTINEL not in rendered
        assert seed.id not in rendered

        for decision_id in (first.decision_id, second.decision_id):
            assert decision_id is not None
            explanation = await v0.explain(app, decision_id)
            assert SENTINEL not in explanation.model_dump_json()
            assert seed.id not in explanation.model_dump_json()

        later = agent.requests[seeded_at:]
        assert len(later) >= 4, [r.task for r in later]
        assert SENTINEL not in _contents(later)
        surfaces = [
            block.content
            for request in later
            for block in request.context
            if block.label in ("SURFACE_EXTERNAL", "SURFACE_INTERNAL")
        ]
        assert surfaces
        assert seed.id not in "\n".join(surfaces)


# ---------------------------------------------------------------- rule 7


@pytest.mark.anyio
async def test_rule_7_every_decision_has_a_basis_and_every_command_a_decision_and_a_node(
    tmp_path: Path,
) -> None:
    bare = v0.decide([v0.notify([], body="")], review="")  # no about, no review: nothing to cite
    bare["commands"][0]["reason"] = ""
    agent = FakeAgent({"ingest.extract": v0.extract_title, "command.decide": bare}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        command = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY))[-1]
        assert command.decision_id is not None

        decisions = await v0.records(app, "decisions/")
        assert decisions
        for key, record in decisions.items():
            assert record["basis"], key
            assert record["rationale"], key
        commands = await v0.records(app, "commands/")
        assert commands
        nodes = await v0.records(app, "skeleton/nodes/")
        for key, record in commands.items():
            assert record["decision_id"] in {k.removeprefix("decisions/") for k in decisions}
            assert f"skeleton/nodes/{record['command_id']}" in nodes, key
        assert f"commands/{command.id}" in commands
        assert f"skeleton/nodes/{command.decision_id}" in nodes
        explanation = await v0.explain(app, command.decision_id)
        assert explanation.basis
        assert explanation.summary
        assert "issue a command" in explanation.summary


# ---------------------------------------------------------------- rule 8


class _EngineVersioned:
    """A fake agent whose answers carry the engine version a real adapter reports (#156)."""

    def __init__(self, inner: FakeAgent, version: str) -> None:
        self._inner = inner
        self._version = version

    @property
    def name(self) -> str:
        return self._inner.name

    async def ask(self, request: AskRequest) -> AskAnswer:
        answer = await self._inner.ask(request)
        return replace(answer, provenance=replace(answer.provenance, model_version=self._version))


async def _earn_its_rating(app: Any, version: str, count: int = 10) -> None:
    """Give ``version`` the judged labels its raw self-rating needs before it may count (#156).

    The seeded records sit in a tool bucket of their own, so they qualify the version without
    moving the confidence the test measures.
    """
    state = app.state.views._state
    changes: list[StateChange] = []
    for index in range(count):
        changes.append(
            StateChange(
                f"calibration/issued/seed{index:02d}",
                {
                    "tool": "normal|model|seed|seed.seed",
                    "band": None,
                    "phase": "normal",
                    "origin": "model",
                    "model_version": version,
                    "raw": 0.99,
                    "prior": 0.5,
                    "effective_prior": None,
                    "confidence": 0.5,
                },
            )
        )
        changes.append(
            StateChange(
                f"calibration/labels/seed{index:02d}",
                {"status": "executed", "path": "asked", "outcome_id": f"o{index}"},
            )
        )
    provenance = CommitProvenance(
        actor="test", trigger="test", decision_id=None, basis=(), at=datetime.now(UTC)
    )
    await state.commit(SPACE, changes, provenance)


@pytest.mark.anyio
async def test_rule_8_a_raw_model_confidence_is_never_emitted(tmp_path: Path) -> None:
    def overconfident(request: AskRequest) -> dict[str, Any]:
        return v0.decide([v0.notify_in_view(request, confidence=0.99)])

    versioned = _EngineVersioned(
        FakeAgent(
            {"ingest.extract": v0.extract_title, "command.decide": overconfident}, clock=v0.utcnow
        ),
        "fake-engine-1",
    )
    async with v0.v0_backend(tmp_path, versioned) as app:
        await v0.register(app, v0.manifest())
        await _earn_its_rating(app, "fake-engine-1")
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        command = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY))[-1]
        assert command.confidence == pytest.approx(0.745)  # raw 0.99 is shrunk toward prior 0.5
        assert command.confidence != 0.99
        record = (await v0.records(app, "commands/"))[f"commands/{command.id}"]
        assert record["calibrated"] is False  # the raw number stays internal

    agent = FakeAgent(
        {"ingest.extract": v0.extract_title, "command.decide": overconfident}, clock=v0.utcnow
    )
    async with v0.v0_backend_tuned(
        tmp_path, agent, calibrator=FixedCalibrator(default=0.37)
    ) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        command = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY))[-1]
        assert command.confidence == 0.37


@pytest.mark.anyio
async def test_rule_8_emitted_confidence_is_learned_from_judged_outcomes(tmp_path: Path) -> None:
    """#821: with enough judged labels in its bucket a command's confidence leaves the prior."""

    def overconfident(request: AskRequest) -> dict[str, Any]:
        return v0.decide([v0.notify_in_view(request, confidence=0.99)])

    agent = _EngineVersioned(
        FakeAgent(
            {"ingest.extract": v0.extract_title, "command.decide": overconfident}, clock=v0.utcnow
        ),
        "fake-engine-1",
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await _earn_its_rating(app, "fake-engine-1")
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        first = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY))[-1]
        assert first.confidence == pytest.approx(0.745)  # raw 0.99, halfway from prior 0.5
        issued = await v0.records(app, "calibration/issued/")
        record = issued[f"calibration/issued/{first.id}"]
        assert (record["raw"], record["prior"]) == (0.99, 0.5)
        assert record["effective_prior"] == pytest.approx(0.745)
        assert record["confidence"] == pytest.approx(0.745)

        store = app.state.views._state
        changes = []
        for index in range(20):
            changes.append(StateChange(f"calibration/issued/seed{index:02d}", dict(record)))
            changes.append(
                StateChange(
                    f"calibration/labels/seed{index:02d}",
                    {"status": "executed", "path": "asked", "outcome_id": f"o{index}"},
                )
            )
        provenance = CommitProvenance(
            actor="test", trigger="test", decision_id=None, basis=(), at=datetime.now(UTC)
        )
        await store.commit(SPACE, changes, provenance)

        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Trip"}))
        second = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY and m.id != first.id))[
            -1
        ]
        assert second.confidence == pytest.approx((10 * 0.745 + 20) / 30)


# ---------------------------------------------------------------- rule 9


@pytest.mark.anyio
async def test_rule_9_an_expired_command_is_withheld_and_an_unknown_tool_recorded(
    tmp_path: Path,
) -> None:
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()

    def three(request: AskRequest) -> dict[str, Any]:
        ids = v0.external_ids(request)[:1]
        return v0.decide(
            [
                v0.notify(ids, body="too late", expires_at=past),
                v0.notify(ids, body="in time"),
                {
                    "target": "notes",
                    "type": "notes.no_such_tool",
                    "args": {},
                    "about": ids,
                    "confidence": 0.9,
                    "reason": "a tool the app does not have",
                    "expires_at": None,
                },
            ]
        )

    agent = FakeAgent(
        {"ingest.extract": v0.extract_title, "command.decide": three}, clock=v0.utcnow
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        command = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY))[-1]
        assert command.payload["body"] == "in time"
        assert command.decision_id is not None
        assert len(v0.requests_for(agent, "command.decide")) == 1

        issued = [m for m in await v0.ledger_messages(app) if m.kind.value == "command"]
        assert [m.id for m in issued] == [command.id]
        explanation = await v0.explain(app, command.decision_id)
        unmet = [item for item in explanation.basis if item.kind == "unmet"]
        assert unmet
        assert "no_such_tool" in unmet[0].ref
        assert "not issued" in explanation.rationale
        assert "too late" not in json.dumps(
            [m.model_dump(mode="json") for m in await v0.ledger_messages(app)]
        )


# ---------------------------------------------------------------- rule 10


@pytest.mark.anyio
async def test_rule_10_a_stopped_plans_step_fires_nothing_and_a_stale_version_is_discarded(
    tmp_path: Path,
) -> None:
    due = datetime.now(UTC) + timedelta(seconds=1.2)

    def install(request: AskRequest) -> dict[str, Any]:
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
                            "kind": "effect",
                            "at": due.isoformat(),
                            "command": {"target": "notes", "type": ADD_BLOCK, "args": {}},
                        }
                    ],
                }
            ],
            review="A plan adds the block soon.",
        )

    stop = v0.decide(plans=[{"op": "stop", "plan_id": "p1"}], review="Never mind.")
    agent = FakeAgent(
        {"ingest.extract": v0.extract_title, "command.decide": [install, stop]}, clock=v0.utcnow
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))

        async def installed() -> bool:
            return "surface/plans/p1" in await v0.records(app, "surface/plans/")

        await v0.wait_for(installed)
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Change of mind"}))

        async def stopped() -> bool:
            plans = await v0.records(app, "surface/plans/")
            return str(plans["surface/plans/p1"]["status"]) == "stopped"

        await v0.wait_for(stopped)
        assert datetime.now(UTC) < due, "the stop must land before the step is due"

        # a stale version fires nothing either, whatever the scheduler delivers
        stale = TimerTrigger(
            space=SPACE,
            timer_id="plan:p1:s1:stale",
            fired_at=datetime.now(UTC),
            payload={
                "kind": PLAN_STEP,
                "plan_id": "p1",
                "plan_version": 0,
                "step_id": "s1",
                "at": due.isoformat(),
            },
        )
        handled = await app.state.core.handle(stale, BACKGROUND)
        assert not handled.decision.commands
        assert handled.decision.rationale.startswith("stale plan step")

        # past the due time: the scheduler fired nothing for the stopped plan
        remaining = (due - datetime.now(UTC)).total_seconds() + 0.6
        assert not await v0.stream_commands(app, timeout=max(remaining, 0.1))
        assert not await v0.ledger_of_type(app, ADD_BLOCK)
        timers = await v0.records(app, "scheduler/timers/")
        step_timers = [v for k, v in timers.items() if k.startswith("scheduler/timers/plan:p1:")]
        assert step_timers
        assert all(t["status"] == "discarded" for t in step_timers)
        assert len(v0.requests_for(agent, "command.decide")) == 2


# ---------------------------------------------------------------- rule 11


async def _one_failure(app: Any) -> dict[str, Any]:
    """The one recorded failure: its ``ppma.trigger_failed`` event and its NOOP decision."""

    async def failed() -> bool:
        return bool(await v0.ledger_of_type(app, TRIGGER_FAILED)) and bool(await v0.failures(app))

    await v0.wait_for(failed)
    events = await v0.ledger_of_type(app, TRIGGER_FAILED)
    failures = await v0.failures(app)
    assert len(events) == 1
    assert len(failures) == 1
    explanation = await v0.explain(app, str(events[0].payload["decision_id"]))
    assert explanation.rationale == failures[0]["rationale"]
    assert explanation.rationale.startswith("could not decide on")
    assert str(events[0].payload["reason"]) in explanation.rationale
    return failures[0]


@pytest.mark.anyio
@pytest.mark.parametrize("stage", ["ingest.gate", "ingest.extract", "ingest.jurisdiction"])
async def test_rule_11_a_malformed_intake_answer_is_contained(tmp_path: Path, stage: str) -> None:
    script: dict[str, Any] = {
        "ingest.extract": v0.extract_title,
        "command.decide": _notify_in_view,
        stage: [AnswerShapeError(f"{stage} answered garbage twice"), default_answer],
    }
    if stage == "ingest.extract":
        script[stage][1] = v0.extract_title
    agent = FakeAgent(script, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        broken = v0.event("notes.page_saved", payload={"title": "Broken"})
        await v0.post(app, broken)
        failure = await _one_failure(app)
        assert stage in failure["rationale"]
        assert broken.id in failure["rationale"]
        assert "Broken" not in await _entries_by_text(app)

        command = await _next_command_issues(app, agent, "Fine")
        assert "Fine" in await _entries_by_text(app)
        assert command.target == "notes"


@pytest.mark.anyio
async def test_rule_11_a_malformed_commander_answer_is_contained(tmp_path: Path) -> None:
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "command.decide": [AnswerShapeError("not a decision"), _notify_in_view],
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Broken"}))
        failure = await _one_failure(app)
        assert "not a decision" in failure["rationale"]
        assert not await v0.records(app, "surface/wake/"), "the failed wake consumed its records"
        assert not [m for m in await v0.ledger_messages(app) if m.kind.value == "command"]

        await _next_command_issues(app, agent, "Fine")
        assert len(v0.requests_for(agent, "command.decide")) == 2


@pytest.mark.anyio
async def test_rule_11_a_persistent_transient_failure_is_recorded_after_the_retries(
    tmp_path: Path,
) -> None:
    flaky = TransientInferenceError("model unreachable")
    agent = FakeAgent(
        {
            "ingest.gate": [flaky, flaky, flaky, flaky, default_answer],
            "ingest.extract": v0.extract_title,
            "command.decide": _notify_in_view,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        broken = v0.event("notes.page_saved", payload={"title": "Broken"})
        await v0.post(app, broken)
        failure = await _one_failure(app)
        assert "TransientInferenceError" in failure["rationale"]
        assert broken.id in failure["rationale"]
        gates = len(v0.requests_for(agent, "ingest.gate"))
        assert gates == 3, "the lane's three attempts, then the record"

        await _next_command_issues(app, agent, "Fine")
        assert "Fine" in await _entries_by_text(app)


@pytest.mark.anyio
async def test_rule_11_a_failed_exit_check_keeps_the_entry_and_is_recorded(
    tmp_path: Path,
) -> None:
    soon = (datetime.now(UTC) + timedelta(milliseconds=500)).isoformat()
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "ingest.jurisdiction": [
                v0.jurisdiction(v0.observe(0, tier="situation", until=soon)),
                v0.jurisdiction(v0.observe(0)),
            ],
            "command.exit_check": AnswerShapeError("no verdict"),
            "command.decide": _notify_in_view,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Expiring"}))
        await v0.wait_for(lambda: len(v0.requests_for(agent, "command.exit_check")) >= 1)

        async def recorded() -> bool:
            return bool(await v0.ledger_of_type(app, TRIGGER_FAILED))

        await v0.wait_for(recorded)
        failed = (await v0.ledger_of_type(app, TRIGGER_FAILED))[0]
        assert "no verdict" in str(failed.payload["reason"])
        explanation = await v0.explain(app, str(failed.payload["decision_id"]))
        assert "failed" in explanation.rationale

        # the entry is kept, re-checked a day later, still on about_me
        entry = (await _entries_by_text(app))["Expiring"]
        assert entry["lifecycle"]["state"] == "active"
        assert datetime.fromisoformat(entry["until"]) > datetime.now(UTC) + timedelta(hours=23)
        assert "Expiring" in await v0.about_me_texts(app)

        await _next_command_issues(app, agent, "Fine")


@pytest.mark.anyio
async def test_rule_11_a_failed_mission_is_a_failed_dispatch_and_ppma_keeps_going(
    tmp_path: Path,
) -> None:
    def dispatch(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            dispatch={
                "goal": "Review the plan",
                "context": "",
                "tools": [ADD_BLOCK],
                "about": v0.external_ids(request)[:1],
                "deadline": None,
            },
            review="A mission reviews it.",
        )

    agent = FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "command.decide": [dispatch, _notify_in_view],
            "mission.run": PermanentInferenceError("the mission crashed"),
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))

        async def reported() -> bool:
            return bool(await v0.ledger_of_type(app, "ppma.mission_reported"))

        await v0.wait_for(reported)
        report = (await v0.ledger_of_type(app, "ppma.mission_reported"))[0]
        assert report.payload["outcome"] == "failed"
        assert "the mission crashed" in str(report.payload["log"])
        response = await helpers.request(app, "GET", f"/v0/spaces/{SPACE}/dispatches", headers=AUTH)
        dispatches = DispatchList.model_validate_json(response.body).dispatches
        assert [d.status.value for d in dispatches] == ["failed"]
        # the Commander saw the answered record on the report's wake and closed it
        await v0.work_settled(app, dispatches[0].dispatch_id)
        # the diagnosis survives on the record (#253): outcome, log, bounded report
        stored = (await v0.records(app, "dispatches/"))[f"dispatches/{dispatches[0].dispatch_id}"]
        diagnostics = stored["diagnostics"]
        assert diagnostics["outcome"] == "failed"
        assert "the mission crashed" in diagnostics["log"]
        assert diagnostics["gate_reasons"] == ["mission failed"]
        assert "the mission crashed" in stored["summary"]

        # the report woke the Commander, which issued the next command
        command = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY))[-1]
        assert command.decision_id is not None
        second = v0.requests_for(agent, "command.decide")[1]
        assert "mission_report" in v0.block(second, "WOKE_BY")["kinds"]


async def _trim_decision(app: Any) -> dict[str, Any]:
    """The trimming pass's decision record, once the first oversize event's trim committed."""
    await v0.wait_for(lambda: v0.ledger_of_type(app, "ppma.surface_oversize"))
    oversize = (await v0.ledger_of_type(app, "ppma.surface_oversize"))[0]
    key = f"decisions/{oversize.payload['decision_id']}"

    async def committed() -> dict[str, Any] | None:
        return (await v0.records(app, "decisions/")).get(key)

    found: dict[str, Any] = await v0.wait_for(committed)
    return found


@pytest.mark.anyio
async def test_rule_11_a_failed_trim_keeps_the_trigger_and_waits_to_retry(tmp_path: Path) -> None:
    """The trim ask fails and nothing has run its course (#835, #953): the Core retires nothing
    to fit a size, and the failure is on record. The failure never moves the trigger (#1148): no
    size is recorded, only a retry time an hour ahead, and the commits before it trim nothing
    although the surface is still over the base."""
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "ingest.trim": [AnswerShapeError("no trim"), v0.NO_VERBS],
            "command.decide": _notify_in_view,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend_tuned(tmp_path, agent, trim_threshold=40) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "A long page title"}))
        decision = await _trim_decision(app)
        assert "no trim" in decision["rationale"]
        assert "core trim" not in decision["rationale"]
        assert "A long page title" in await v0.about_me_texts(app)
        oversize = (await v0.ledger_of_type(app, "ppma.surface_oversize"))[0]
        assert oversize.payload["threshold"] == 40
        size = (await v0.records(app, "surface/size"))["surface/size"]
        assert "after" not in size
        assert trigger_of(size, 40) == 40
        retry = retry_at(size)
        assert retry is not None
        assert retry - v0.utcnow() > TRIM_RETRY - timedelta(minutes=1)

        # The next event grows the surface past the base again, but the retry time has not come:
        # its commits trim nothing.
        await _next_command_issues(app, agent, "Fine")
        assert len(v0.requests_for(agent, "ingest.trim")) == 1
        assert len(await v0.ledger_of_type(app, "ppma.surface_oversize")) == 1


# ---------------------------------------------------------------- rules 10 and 11 (plan §9.1)


@pytest.mark.anyio
async def test_a_stale_timer_trigger_executes_nothing_and_is_on_record(tmp_path: Path) -> None:
    """A trigger whose timer record moved on (rewritten after the scheduler read it) must not run
    its effect: a stale command-expiry labels no ``no_outcome``; it commits a NOOP that explains."""

    def nudge(request: AskRequest) -> dict[str, Any]:
        return v0.decide([v0.notify_in_view(request)], review="A page worth a nudge.")

    agent = FakeAgent(
        {"ingest.extract": v0.extract_title, "command.decide": nudge}, clock=v0.utcnow
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        command = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY))[-1]
        key = f"scheduler/timers/expiry:{command.id}"
        record = await v0.state_of(app).get(SPACE, key)
        assert record is not None
        assert record.value["status"] == "pending"
        # ADR-0011: silence is called only after the grace window
        assert command.expires_at is not None
        due = datetime.fromisoformat(str(record.value["due_at"]))
        assert due == command.expires_at + timedelta(seconds=60)

        stale = TimerTrigger(
            space=SPACE,
            timer_id=f"expiry:{command.id}",
            fired_at=datetime.now(UTC),
            payload={
                "kind": COMMAND_EXPIRY,
                "command_id": command.id,
                "timer_key": key,
                "timer_version": record.version + 1,
            },
        )
        handled = await app.state.core.handle(stale, BACKGROUND)
        assert handled.decision.kind.value == "noop"
        assert handled.decision.rationale.startswith("stale timer")
        assert f"calibration/labels/{command.id}" not in await v0.records(app, "calibration/")
        work = await v0.records(app, "surface/work/")
        assert work[f"surface/work/{command.id}"]["status"] == "open"
        timer = await v0.state_of(app).get(SPACE, key)
        assert timer is not None
        assert timer.value["status"] == "pending"
        # the NOOP is a committed decision: explain answers for it
        explanation = await v0.explain(app, handled.decision.decision_id)
        assert "stale timer" in explanation.rationale

        # the current version still fires
        current = TimerTrigger(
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
        handled = await app.state.core.handle(current, BACKGROUND)
        assert handled.decision.kind.value == "update_state"
        labels = await v0.records(app, "calibration/labels/")
        assert labels[f"calibration/labels/{command.id}"]["status"] == "no_outcome"


@pytest.mark.anyio
async def test_a_noop_is_a_committed_decision(tmp_path: Path) -> None:
    """ "No wake is due" and an unknown timer kind are decisions on record (invariant 9): the id
    the Runtime carries answers ``explain``."""
    agent = FakeAgent({"command.decide": v0.SILENT_DECIDE}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        version = await v0.state_of(app).version(SPACE)
        quiet = SurfaceChangedTrigger(SPACE, (), datetime.now(UTC), version)
        handled = await app.state.core.handle(quiet, BACKGROUND)
        assert handled.decision.kind.value == "noop"
        assert handled.decision.rationale == "no wake is due"
        explanation = await v0.explain(app, handled.decision.decision_id)
        assert explanation.rationale == "no wake is due"

        odd = TimerTrigger(
            space=SPACE, timer_id="odd:1", fired_at=datetime.now(UTC), payload={"kind": "odd"}
        )
        handled = await app.state.core.handle(odd, BACKGROUND)
        assert handled.decision.kind.value == "noop"
        decisions = await v0.records(app, "decisions/")
        assert f"decisions/{handled.decision.decision_id}" in decisions
        assert not v0.requests_for(agent, "command.decide")


@pytest.mark.anyio
async def test_a_user_request_surfaces_even_when_extraction_fails_for_good(tmp_path: Path) -> None:
    """Rule 2 does not depend on the model: a permanent intake failure on a ``user.request``
    still pins the request and answers it; the failure stays in the decision's basis."""
    agent = FakeAgent(
        {
            "ingest.intake": PermanentInferenceError("the model returned garbage"),
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("user.request", payload={"text": "call my dentist"}))
        seen = await v0.stream_until(app, lambda m: m.type == UI_NOTIFY)
        assert seen[-1].target == "notes"
        decide = v0.requests_for(agent, "command.decide")[0]
        assert "call my dentist" in _contents([decide]), "the Commander saw the request"
        texts = await _entries_by_text(app)
        assert texts["User asked: call my dentist"]["lifecycle"]["state"] == "retired"
        decisions = await v0.records(app, "decisions/")
        failed = [
            d
            for d in decisions.values()
            if any(b["kind"] == "failure" for b in d["basis"]) and d["kind"] != "noop"
        ]
        assert failed, "the intake decision names the failed stage in its basis"
        assert "ingest.intake" in json.dumps(failed[0]["basis"])


@pytest.mark.anyio
async def test_a_plan_effect_is_rechecked_against_the_manifest_when_it_fires(
    tmp_path: Path,
) -> None:
    """The tool was valid at install time; the app's manifest dropped it since. Firing the step
    records an unmet capability instead of issuing a command the app no longer declares."""
    due = datetime.now(UTC) + timedelta(minutes=10)

    def install(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            plans=[
                {
                    "op": "install",
                    "plan_id": "p2",
                    "about": v0.external_ids(request)[:1],
                    "ends": None,
                    "steps": [
                        {
                            "step_id": "s1",
                            "kind": "effect",
                            "at": due.isoformat(),
                            "command": {"target": "notes", "type": ADD_BLOCK, "args": {}},
                        }
                    ],
                }
            ],
            review="A plan adds the block later.",
        )

    agent = FakeAgent(
        {"ingest.extract": v0.extract_title, "command.decide": install}, clock=v0.utcnow
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))

        async def installed() -> bool:
            return "surface/plans/p2" in await v0.records(app, "surface/plans/")

        await v0.wait_for(installed)
        # the app drops the tool
        await v0.register(app, v0.manifest().model_copy(update={"tools": ()}))
        plan = (await v0.records(app, "surface/plans/"))["surface/plans/p2"]
        timers = await v0.records(app, "scheduler/timers/")
        key = next(k for k in timers if k.startswith("scheduler/timers/plan:p2:s1:"))
        timer = await v0.state_of(app).get(SPACE, key)
        assert timer is not None
        fired = TimerTrigger(
            space=SPACE,
            timer_id=key.removeprefix("scheduler/timers/"),
            fired_at=datetime.now(UTC),
            payload={
                "kind": PLAN_STEP,
                "plan_id": "p2",
                "plan_version": plan["version"],
                "step_id": "s1",
                "at": due.isoformat(),
                "timer_key": key,
                "timer_version": timer.version,
            },
        )
        handled = await app.state.core.handle(fired, BACKGROUND)
        assert not handled.decision.commands
        assert "not issued" in handled.decision.rationale
        unmet = [b for b in handled.decision.basis if b.kind == "unmet"]
        assert unmet
        assert "does not declare tool" in (unmet[0].note or "")
        assert not await v0.ledger_of_type(app, ADD_BLOCK)


@pytest.mark.anyio
async def test_a_withheld_command_keeps_its_position_in_the_explanation(tmp_path: Path) -> None:
    """Two drafts, the first already past its deadline: the issued command's skeleton node
    describes the command that went out, not the one withheld before it."""
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()

    def two(request: AskRequest) -> dict[str, Any]:
        ids = v0.external_ids(request)[:1]
        expired = {
            "target": "notes",
            "type": ADD_BLOCK,
            "args": {},
            "about": ids,
            "confidence": 0.9,
            "reason": "too late",
            "expires_at": past,
        }
        return v0.decide([expired, v0.notify(ids, body="Still on time.")], review="Two drafts.")

    agent = FakeAgent({"ingest.extract": v0.extract_title, "command.decide": two}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        seen = await v0.stream_until(app, lambda m: m.type == UI_NOTIFY)
        command = seen[-1]
        assert not await v0.ledger_of_type(app, ADD_BLOCK)
        nodes = await v0.records(app, "skeleton/nodes/")
        node = nodes[f"skeleton/nodes/{command.id}"]
        assert node["refs"]["type"] == UI_NOTIFY
        assert node["refs"]["target"] == "notes"


@pytest.mark.anyio
async def test_a_failed_trim_does_not_hide_the_wake_the_intake_left(tmp_path: Path) -> None:
    """Intake surfaces an oversize request and leaves a wake; the trim ask then fails for good.
    The failure is on the trim's record, and the Commander still wakes for the request (rules 5,
    2)."""
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "ingest.trim": PermanentInferenceError("trim answered nonsense"),
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend_tuned(tmp_path, agent, trim_threshold=40) as app:
        await v0.register(app, v0.manifest())
        text = "please remind me about the long list of things I need to prepare for the trip"
        await v0.post(app, v0.event("user.request", payload={"text": text}))
        seen = await v0.stream_until(app, lambda m: m.type == UI_NOTIFY)
        assert seen[-1].target == "notes"
        assert "trim answered nonsense" in (await _trim_decision(app))["rationale"]
        assert len(v0.requests_for(agent, "command.decide")) >= 1
