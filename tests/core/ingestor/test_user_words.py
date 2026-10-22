"""Rule 14 (#691): the user's words replace what they cancel, and say each thing once."""

from typing import Any

import pytest

from ppma.core.ingestor import prompts
from ppma.core.ingestor.applying import core_actor
from ppma.core.ingestor.user_words import (
    answered_requests,
    merge_restatements,
    restates,
    supersede_contradicted,
)
from ppma.core.surface.challenges import challenges
from ppma.core.surface.entry import Entries, EventSource, Evidence, Link, LinkKind, Origin, Tier
from ppma.core.surface.primitives import Actor, add_evidence
from tests.core.ingestor.helpers import (
    DECISION,
    EVENT,
    EVENT2,
    NOW,
    SPACE,
    at,
    build,
    entries_of,
    entry,
    extract,
    intake,
    jurisdiction,
    message,
    observe,
    record,
    seed,
    user_request,
)
from tests.core.surface.helpers import add

pytestmark = pytest.mark.anyio

STOP = "Stop checking for actionable items in the tracing GitHub repositories."
TOLD = (
    "The user told PPMA to stop checking for actionable items in the tracing GitHub repositories."
)


def _contradict(entry_id: str, text: str, **args: Any) -> dict[str, Any]:
    return {
        "verb": "contradict",
        "args": {"entry": entry_id, "text": text, "confidence": 1.0, "record": 0, **args},
        "reason": "the user changed their mind",
    }


def _evidence(event_id: str) -> Evidence:
    return Evidence(event_id=event_id, at=at(-1), summary="said so")


async def test_one_user_message_saying_one_thing_makes_one_entry() -> None:
    """The owner's case: a procedure and an episode restating it, from one message."""
    ingestor, _, _ = build(
        {
            "ingest.intake": intake(
                record("procedure", STOP, action="Stop checking"),
                record("episode", TOLD, occurrence="checks stopped"),
                apply=(observe(1, 1.0, until=at(6).isoformat()), observe(0, 1.0)),
            )
        }
    )
    proposal = await ingestor.ingest(
        SPACE, user_request(STOP), skip_gate=True, decision_id=DECISION
    )
    made = entries_of(proposal)
    active = {entry_id: e for entry_id, e in made.items() if e.active}
    assert list(active) == ["e0002"], made
    assert active["e0002"].category == "procedure"
    assert active["e0002"].tier is Tier.PROFILE
    episode = made["e0001"]
    assert episode.lifecycle.state == "retired"
    assert episode.lifecycle.replaced_by == "e0002"
    assert "rule 14: e0001 restates e0002" in proposal.rationale
    assert "until:e0001" not in {d.key.rsplit("/", 1)[-1] for d in proposal.deltas if d.value}


async def test_two_things_said_in_one_message_stay_two_entries() -> None:
    ingestor, _, _ = build(
        {
            "ingest.intake": intake(
                record("preference", "Prefers morning tennis slots"),
                record("commitment", "Tennis with Alex on Friday"),
                apply=(observe(0, 1.0), observe(1, 1.0)),
            )
        }
    )
    proposal = await ingestor.ingest(
        SPACE,
        user_request("Tennis with Alex on Friday, and I prefer mornings"),
        skip_gate=True,
        decision_id=DECISION,
    )
    assert [e.active for e in entries_of(proposal).values()] == [True, True]
    assert "rule 14" not in proposal.rationale


async def test_restatements_from_an_app_are_left_to_the_verbs() -> None:
    ingestor, _, _ = build(
        {
            "ingest.gate": {"verdict": "digest", "categories": ["fact"], "reason": "r"},
            "ingest.extract": extract(record("fact", STOP), record("episode", TOLD)),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.8), observe(1, 0.8)),
        }
    )
    proposal = await ingestor.ingest(
        SPACE, message(app="notes", kind="notes.page_saved"), skip_gate=False, decision_id=DECISION
    )
    assert all(e.active for e in entries_of(proposal).values())


async def test_a_newer_user_instruction_supersedes_the_one_it_contradicts() -> None:
    ingestor, _, state = build(
        {
            "ingest.intake": intake(
                record("procedure", STOP),
                apply=(observe(0, 1.0, links=[{"kind": "contradicts", "to": "old"}]),),
            )
        }
    )
    await seed(
        state,
        entry(
            "old",
            category="procedure",
            text="Check the tracing GitHub repositories for actionable items",
            origin=Origin.USER,
            confidence=1.0,
            tier=Tier.PROFILE,
            evidence=(_evidence(EVENT2),),
        ),
    )
    proposal = await ingestor.ingest(
        SPACE, user_request(STOP), skip_gate=True, decision_id=DECISION
    )
    made = entries_of(proposal)
    assert made["e0001"].active
    assert made["old"].lifecycle.state == "retired"
    assert made["old"].lifecycle.replaced_by == "e0001"
    assert "rule 14: e0001 supersedes old" in proposal.rationale


async def test_a_user_contradict_supersedes_an_inferred_belief() -> None:
    ingestor, _, state = build(
        {
            "ingest.intake": intake(
                record("preference", "Runs in the evening"),
                apply=(_contradict("old", "Runs in the evening"),),
            )
        }
    )
    await seed(
        state,
        entry(
            "old",
            category="preference",
            text="Runs in the morning",
            origin=Origin.INFERRED,
            confidence=0.6,
            tier=Tier.PROFILE,
        ),
    )
    proposal = await ingestor.ingest(
        SPACE, user_request("I run in the evening now"), skip_gate=True, decision_id=DECISION
    )
    made = entries_of(proposal)
    assert made["old"].lifecycle.state == "retired"
    assert made["old"].lifecycle.replaced_by == "e0001"


async def test_an_apps_own_record_is_kept_beside_the_users_contradiction() -> None:
    ingestor, _, state = build(
        {
            "ingest.intake": intake(
                record("fact", "The meeting is at 4 pm"),
                apply=(_contradict("cal", "The meeting is at 4 pm"),),
            )
        }
    )
    await seed(
        state,
        entry(
            "cal",
            text="The meeting is at 3 pm",
            origin=Origin.APP,
            source_app="calendar",
            confidence=1.0,
        ),
    )
    proposal = await ingestor.ingest(
        SPACE, user_request("The meeting moved to 4"), skip_gate=True, decision_id=DECISION
    )
    made = entries_of(proposal)
    assert made["cal"].active
    assert "supersedes" not in proposal.rationale


async def test_a_situation_never_ends_a_standing_preference() -> None:
    """ "Skip runs this week" contradicts "runs every Tuesday" without ending it."""
    ingestor, _, state = build(
        {
            "ingest.intake": intake(
                record("episode", "Skips runs this week"),
                apply=(
                    observe(
                        0,
                        1.0,
                        until=at(72).isoformat(),
                        links=[{"kind": "contradicts", "to": "pref"}],
                    ),
                ),
            )
        }
    )
    await seed(
        state,
        entry(
            "pref",
            category="preference",
            text="Runs every Tuesday",
            origin=Origin.USER,
            confidence=1.0,
            tier=Tier.PROFILE,
        ),
    )
    proposal = await ingestor.ingest(
        SPACE, user_request("Skip my runs this week"), skip_gate=True, decision_id=DECISION
    )
    assert "pref" not in entries_of(proposal)


async def test_intake_of_the_users_words_says_what_to_keep() -> None:
    ingestor, agent, _ = build({"ingest.intake": intake()})
    await ingestor.ingest(
        SPACE, user_request("any actionable items?"), skip_gate=True, decision_id=DECISION
    )
    asked = next(r for r in agent.requests if r.task == "ingest.intake")
    assert prompts.USER_WORDS_ADDITION in asked.instructions
    assert prompts.RESPONDS_ADDITION not in asked.instructions


async def test_jurisdiction_of_an_app_event_keeps_the_responds_question() -> None:
    ingestor, agent, _ = build(
        {
            "ingest.gate": {"verdict": "digest", "categories": ["fact"], "reason": "r"},
            "ingest.extract": extract(record()),
            "ingest.jurisdiction": jurisdiction(),
        }
    )
    await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    asked = next(r for r in agent.requests if r.task == "ingest.jurisdiction")
    assert prompts.RESPONDS_ADDITION in asked.instructions
    assert prompts.USER_WORDS_ADDITION not in asked.instructions


def test_restates_reads_past_who_said_it() -> None:
    assert restates(STOP, TOLD)
    assert not restates("Prefers morning tennis slots", "Tennis with Alex on Friday")
    assert not restates("Stop", "The user told PPMA to stop")


def _request_episode(entry_id: str, replicas: int = 1) -> Any:
    return entry(
        entry_id,
        category="episode",
        text="User asked: any actionable items?",
        data={"request": "any actionable items?"},
        origin=Origin.USER,
        confidence=1.0,
        until=at(24),
    ).model_copy(update={"evidence_count": replicas})


def test_an_answered_request_episode_is_retired_by_the_core() -> None:
    entries = {
        "req": _request_episode("req"),
        "told": _request_episode("told", replicas=2),
        "planned": _request_episode("planned"),
        "other": _request_episode("other"),
        "fact": entry("fact", origin=Origin.USER, confidence=1.0),
    }
    actor = core_actor("wake", at=NOW)
    named = ["req", "told", "planned", "fact", EVENT, "app:notes"]
    retired = answered_requests(entries, named, actor, decision_id="d1", keep={"planned"})
    assert [e.entry_id for e in retired] == ["req"]
    assert entries["req"].lifecycle.reason == "answered by decision d1"
    assert all(entries[key].active for key in ("told", "planned", "other", "fact"))


async def test_the_users_intent_never_retires_what_an_app_still_holds() -> None:
    """#1122: "move tennis to 17:30" is a wish to change the calendar, not the calendar's fact."""
    tennis = entry(
        "tennis",
        category="commitment",
        text="Tennis match with friends 16:30-17:30",
        data={"event_id": "7A0F6AF9:BCDE3ED5"},
        origin=Origin.APP,
        source_app="eventkit",
        until=at(3),
    )
    ingestor, _, state = build(
        {
            "ingest.intake": intake(
                record("commitment", "Tennis moved to 17:30-18:30"),
                apply=(
                    observe(0, 1.0),
                    {
                        "verb": "deactivate",
                        "args": {"entry": "tennis", "reason": "the user moved tennis"},
                        "reason": "stale",
                    },
                ),
            )
        }
    )
    await seed(state, tennis)
    proposal = await ingestor.ingest(
        SPACE, user_request("Move tennis to 17:30-18:30"), skip_gate=True, decision_id=DECISION
    )
    assert "tennis" not in entries_of(proposal)
    assert "states what 'eventkit' holds" in proposal.rationale


async def test_a_users_supersede_of_an_app_record_keeps_both_as_a_contradiction() -> None:
    """#1122: the user's words are kept as a new entry; the app's record stays active."""
    tennis = entry(
        "tennis",
        category="commitment",
        text="Tennis match with friends 16:30-17:30",
        data={"event_id": "7A0F6AF9:BCDE3ED5"},
        origin=Origin.APP,
        source_app="eventkit",
        until=at(3),
    )
    supersede = {
        "verb": "supersede",
        "args": {"entry": "tennis", "text": "Tennis moved to 17:30-18:30", "confidence": 1.0},
        "reason": "the user moved tennis",
    }
    ingestor, _, state = build({"ingest.intake": intake(apply=(supersede,))})
    await seed(state, tennis)
    proposal = await ingestor.ingest(
        SPACE, user_request("Move tennis to 17:30-18:30"), skip_gate=True, decision_id=DECISION
    )
    made = entries_of(proposal)
    new = next(e for entry_id, e in made.items() if entry_id != "tennis")
    assert new.claim.text == "Tennis moved to 17:30-18:30"
    assert new.active
    assert [(link.kind.value, link.to) for link in new.links] == [("contradicts", "tennis")]
    assert made["tennis"].active
    assert made["tennis"].claim.data["event_id"] == "7A0F6AF9:BCDE3ED5"
    assert "rule 10: kept eventkit's record, contradicted" in proposal.rationale


async def test_a_users_correction_of_an_app_record_keeps_the_apps_until() -> None:
    """#1122: an earlier ``until`` is left out; the user's correction of the claim still applies."""
    tennis = entry(
        "tennis",
        category="commitment",
        text="Tennis match with friends 16:30-17:30",
        origin=Origin.APP,
        source_app="eventkit",
        until=at(3),
    )
    correct = {
        "verb": "replace",
        "args": {"entry": "tennis", "text": "Tennis at 17:00", "until": at(1).isoformat()},
        "reason": "the user corrected the time",
    }
    ingestor, _, state = build({"ingest.intake": intake(apply=(correct,))})
    await seed(state, tennis)
    proposal = await ingestor.ingest(
        SPACE, user_request("Tennis is at 17:00"), skip_gate=True, decision_id=DECISION
    )
    made = entries_of(proposal)["tennis"]
    assert made.claim.text == "Tennis at 17:00"
    assert made.until == at(3)
    assert made.active
    assert "rule 10: kept eventkit's until" in proposal.rationale


async def test_the_users_words_never_give_an_app_record_without_an_end_one() -> None:
    """F5 (#1122): an ``until`` on an app record with none is the app's to set."""
    tennis = entry(
        "tennis", category="commitment", text="Tennis", origin=Origin.APP, source_app="eventkit"
    )
    correct = {
        "verb": "replace",
        "args": {"entry": "tennis", "text": "Tennis at 17:00", "until": at(5).isoformat()},
        "reason": "the user corrected the time",
    }
    ingestor, _, state = build({"ingest.intake": intake(apply=(correct,))})
    await seed(state, tennis)
    proposal = await ingestor.ingest(
        SPACE, user_request("Tennis is at 17:00"), skip_gate=True, decision_id=DECISION
    )
    made = entries_of(proposal)["tennis"]
    assert (made.claim.text, made.until) == ("Tennis at 17:00", None)
    assert "rule 10: kept eventkit's until" in proposal.rationale


def test_the_users_newer_word_keeps_challenging_the_apps_record() -> None:
    """#1154 review F1: rule 14 retires the user's older correction; the newer word takes over
    its ``contradicts`` link to the app's record, so the record stays challenged."""
    correction = (EventSource(app="inbox", type="user.correction"),)
    entries: Entries = {}
    app = Actor(event_id="ev1", at=at(0), source_app="eventkit", user=False)
    add(
        entries,
        app,
        entry_id="cal1",
        text="Tennis 16:30",
        confidence=1.0,
        origin=Origin.APP,
        source_app="eventkit",
        until=at(30),
    )
    first = Actor(event_id="u1", at=at(1), source_app=None, user=True, sources=correction)
    add(
        entries,
        first,
        entry_id="old",
        text="Tennis is at 17:30",
        confidence=1.0,
        origin=Origin.USER,
        until=at(30),
        links=(Link(kind=LinkKind.CONTRADICTS, to="cal1"),),
    )
    before = dict(entries)
    newer = Actor(event_id="u2", at=at(2), source_app=None, user=True, sources=correction)
    add(
        entries,
        newer,
        entry_id="new",
        text="Tennis is at 18:00",
        confidence=1.0,
        origin=Origin.USER,
        until=at(30),
        links=(Link(kind=LinkKind.CONTRADICTS, to="old"),),
    )
    add_evidence(entries, newer, "new", "the user said so")
    supersede_contradicted(entries, before, newer)
    assert not entries["old"].active
    assert challenges(entries.values())["cal1"].by == "new"


def test_a_restatement_merged_away_hands_its_challenge_to_the_entry_kept() -> None:
    """#1162 F4: one correction makes two entries saying the same thing; rule 14 keeps one.
    When the retired one held the ``contradicts`` link to the app's record, the kept entry
    takes it over, so the record stays challenged."""
    correction = (EventSource(app="inbox", type="user.correction"),)
    entries: Entries = {}
    app = Actor(event_id="ev1", at=at(0), source_app="eventkit", user=False)
    add(
        entries,
        app,
        entry_id="cal1",
        text="Tennis 16:30",
        confidence=1.0,
        origin=Origin.APP,
        source_app="eventkit",
        until=at(30),
    )
    before = dict(entries)
    said = Actor(event_id="u1", at=at(1), source_app=None, user=True, sources=correction)
    add(
        entries,
        said,
        entry_id="a",
        text="Tennis with friends is at 17:30",
        confidence=1.0,
        origin=Origin.USER,
        until=at(30),
    )
    add(
        entries,
        said,
        entry_id="b",
        text="The tennis with friends is at 17:30 today",
        confidence=1.0,
        origin=Origin.USER,
        until=at(30),
        links=(Link(kind=LinkKind.CONTRADICTS, to="cal1"),),
    )
    for entry_id in ("a", "b"):
        add_evidence(entries, said, entry_id, "the user said so")
    assert merge_restatements(entries, before, said)
    assert not entries["b"].active
    assert entries["a"].has_link(LinkKind.CONTRADICTS, "cal1")
    assert challenges(entries.values())["cal1"].by == "a"
