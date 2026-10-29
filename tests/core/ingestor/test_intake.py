"""#858: a user's own event is asked once — ``ingest.intake`` — not extract then jurisdiction.

The one ask carries the event, both surfaces, the verbs and the categories; the answer is
records plus applications/deviations, with no ``unplaced`` (rule 12). Records of unknown
categories are dropped and the applications' ``record`` indexes remapped to what stayed.
"""

import base64

import pytest

from ppma.core.ingestor import prompts
from ppma.core.ingestor.progress import GateCheckpoint
from ppma.hyper_agent.ports.errors import PermanentInferenceError
from ppma_contracts.envelope import ResourceRef
from tests.core.ingestor.helpers import (
    DECISION,
    EVENT,
    SPACE,
    build,
    entries_of,
    entry,
    gate,
    intake,
    jurisdiction,
    message,
    observe,
    record,
    seed,
    tasks,
    user_request,
)

pytestmark = pytest.mark.anyio


async def test_a_user_request_makes_exactly_one_intake_ask() -> None:
    """One ``ingest.intake`` ask for a ``user.request``; extract and jurisdiction never run."""
    ingestor, agent, _ = build(
        {"ingest.intake": intake(record("preference", "Prefers morning runs"), apply=(observe(0),))}
    )
    proposal = await ingestor.ingest(
        SPACE, user_request("I prefer morning runs"), skip_gate=True, decision_id=DECISION
    )
    assert tasks(agent) == ["ingest.intake"]
    asked = agent.requests[0]
    assert prompts.USER_INTAKE_FRAMING in asked.instructions
    assert asked.question == prompts.INTAKE_QUESTION
    assert prompts.USER_WORDS_ADDITION in asked.instructions
    assert prompts.RESPONDS_ADDITION not in asked.instructions
    assert proposal.cost.calls == 1
    created = entries_of(proposal)["e0001"]
    assert created.claim.text == "Prefers morning runs"
    assert created.origin.value == "user"
    assert "unplaced" not in {note for note in proposal.rationale.splitlines()}


async def test_an_app_event_still_makes_extract_then_jurisdiction() -> None:
    ingestor, agent, _ = build(
        {
            "ingest.gate": gate("digest", ["fact"], "a logged meal"),
            "ingest.extract": {
                "records": [record("fact", "Lunch of 1200 kcal")],
                "other_categories": [],
            },
            "ingest.jurisdiction": jurisdiction(observe(0, 0.8)),
        }
    )
    proposal = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    assert tasks(agent) == ["ingest.gate", "ingest.extract", "ingest.jurisdiction"]
    assert entries_of(proposal)["e0001"].claim.text == "Lunch of 1200 kcal"


async def test_applications_are_remapped_when_a_record_of_an_unknown_category_is_dropped() -> None:
    """The model's ``records[0]`` is of a category nobody registers, ``records[1]`` is known:
    the application on 0 is dropped with a note, the one on 1 is remapped to 0, and an
    application with no ``record`` argument passes unchanged."""
    ingestor, _, state = build(
        {
            "ingest.intake": intake(
                record("nonsense", "A thing of no category"),
                record("fact", "A known thing"),
                apply=(
                    observe(0, 0.9),
                    observe(1, 0.9),
                    {
                        "verb": "resolve",
                        "args": {"entry": "s1", "reason": "done"},
                        "reason": "done",
                    },
                ),
            )
        }
    )
    await seed(state, entry("s1", until=None))
    proposal = await ingestor.ingest(
        SPACE, user_request("Two things, one unknowable"), skip_gate=True, decision_id=DECISION
    )
    entries = entries_of(proposal)
    assert sorted(entries) == ["e0001", "s1"], "the dropped record made no entry"
    assert entries["e0001"].claim.text == "A known thing", "the remapped observe applied to it"
    assert [replica.event_id for replica in entries["e0001"].evidence] == [EVENT]
    assert entries["s1"].lifecycle.state == "retired", "the no-record application passed unchanged"
    assert "dropped record of unknown category 'nonsense'" in proposal.rationale
    assert "dropped observe: its record was of an unknown category" in proposal.rationale


async def test_an_out_of_range_record_index_is_refused_rather_than_committed() -> None:
    """The intake answer's own ``records`` is the list a verb indexes, so its bound is applied
    when the application is bound: an index past the end makes no entry and leaves a note."""
    ingestor, _, _ = build(
        {"ingest.intake": intake(record("fact", "One fact"), apply=(observe(3, 0.9),))}
    )
    proposal = await ingestor.ingest(
        SPACE, user_request("One fact, named as the fourth"), skip_gate=True, decision_id=DECISION
    )
    assert sorted(entries_of(proposal)) == ["e0001"], "only the request itself made an entry"
    assert entries_of(proposal)["e0001"].claim.text.startswith("User asked: ")
    assert "record 3 is not in RECORDS (1 records)" in proposal.rationale


async def test_a_permanent_intake_failure_still_surfaces_the_request_by_rule_2() -> None:
    ingestor, _, _ = build({"ingest.intake": PermanentInferenceError("replay miss")})
    proposal = await ingestor.ingest(
        SPACE, user_request("Book a dentist"), skip_gate=True, decision_id=DECISION
    )
    created = entries_of(proposal)["e0001"]
    assert created.claim.text == "User asked: Book a dentist"
    assert created.origin.value == "user"
    failures = [ref for ref in proposal.basis if ref.kind == "failure"]
    assert [(ref.ref, ref.note) for ref in failures] == [("ingest.intake", "replay miss")]
    assert "failed ingest.intake: replay miss; the request surfaces by the core rule" in (
        proposal.rationale
    )
    assert proposal.wake is not None
    assert "user_request" in proposal.wake.kinds


async def test_the_intake_request_carries_the_event_surfaces_verbs_and_categories() -> None:
    """No ``RECORDS`` block (the answer's own list is what a verb indexes), the ``EVENT`` with
    its payload, both surfaces, the verbs and the full categories — and the picture."""
    ingestor, agent, state = build(
        {"ingest.intake": intake(record("fact", "Lunch"), apply=(observe(0),))}
    )
    await seed(
        state,
        entry("hi", confidence=0.9, text="On the external surface"),
        entry("lo", confidence=0.2, text="A hypothesis"),
    )
    photo = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8" + b"x" * 3000).decode()
    resource = ResourceRef(uri=photo, mime_type="image/jpeg", title="lunch.jpg")
    request_message = message(
        kind="user.request", app="megaentrance", payload={"text": "lunch"}, resources=[resource]
    )
    await ingestor.ingest(SPACE, request_message, skip_gate=True, decision_id=DECISION)
    (asked,) = agent.requests
    assert [block.label for block in asked.context] == [
        "CATEGORIES",
        "VERBS",
        "SURFACE_EXTERNAL",
        "SURFACE_INTERNAL",
        "EVENT",
        "NOW",
    ]
    assert "base64," not in "".join(block.content for block in asked.context)
    event = asked.context[4].content
    assert '"text": "lunch"' in event
    assert "On the external surface" in asked.context[2].content
    assert "A hypothesis" in asked.context[3].content
    assert '"name": "observe"' in asked.context[1].content
    assert '"identity_hint"' in asked.context[0].content
    assert all(block.label != "RECORDS" for block in asked.context)
    assert [attachment.uri for attachment in asked.attachments] == [photo]


async def test_a_user_event_resuming_from_a_checkpoint_keeps_the_two_calls() -> None:
    """A continuation (#405) resumes from its gate checkpoint: extract then jurisdiction, with
    the framing jurisdiction shows a user event — the one-call path is only for a fresh start."""
    ingestor, agent, _ = build(
        {
            "ingest.extract": {"records": [record("fact", "A fact")], "other_categories": []},
            "ingest.jurisdiction": jurisdiction(observe(0)),
        }
    )
    proposal = await ingestor.ingest(
        SPACE,
        user_request("resumed"),
        skip_gate=False,
        decision_id=DECISION,
        gate=GateCheckpoint(verdict="digest", categories=("fact",), unknown=(), reason="resumed"),
    )
    assert tasks(agent) == ["ingest.extract", "ingest.jurisdiction"]
    asked = agent.requests[1]
    assert prompts.USER_JURISDICTION_FRAMING in asked.instructions
    assert entries_of(proposal)["e0001"].claim.text == "A fact"


async def test_other_categories_are_noted_and_never_run_a_second_pass() -> None:
    """A user event was offered every registered category already: a known ``other_categories``
    name is a note only, an unknown one is dropped with a note like extract's."""
    ingestor, agent, _ = build(
        {
            "ingest.intake": intake(
                record("fact", "A fact"), other=("goal", "nonsense"), apply=(observe(0),)
            )
        }
    )
    proposal = await ingestor.ingest(
        SPACE, user_request("A fact and more"), skip_gate=True, decision_id=DECISION
    )
    assert tasks(agent) == ["ingest.intake"], "no second pass for a user event"
    assert "other categories: goal" in proposal.rationale
    assert "dropped other category 'nonsense'" in proposal.rationale
