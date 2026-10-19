"""#697: identity reinforcement must not discard overwrite intent or temporal scope."""

import pytest

from ppma.core.surface.entry import LinkKind, Origin, Tier
from tests.core.ingestor.helpers import (
    DECISION,
    EVENT,
    SPACE,
    at,
    build,
    delta,
    entries_of,
    entry,
    intake,
    observe,
    record,
    seed,
    user_request,
)

pytestmark = pytest.mark.anyio

IDENTITY = {"person": "user", "dimension": "running time", "context": "regular"}
OLD_TEXT = "Prefers morning runs"
NEW_TEXT = "Prefers evening runs"


def _scripts(**observe_args: object) -> dict[str, object]:
    return {
        "ingest.intake": intake(
            record(
                "preference",
                NEW_TEXT,
                person="user",
                dimension="running time",
                context="regular",
            ),
            apply=(observe(0, 1.0, **observe_args),),
        )
    }


async def test_new_user_contradiction_supersedes_same_identity_instead_of_reinforcing() -> None:
    ingestor, _, state = build(_scripts(links=[{"kind": "contradicts", "to": "old"}]))
    await seed(
        state,
        entry(
            "old",
            category="preference",
            text=OLD_TEXT,
            data=IDENTITY,
            origin=Origin.USER,
            confidence=1.0,
            tier=Tier.PROFILE,
        ),
    )
    proposal = await ingestor.ingest(
        SPACE, user_request("I now prefer evening runs"), skip_gate=True, decision_id=DECISION
    )
    made = entries_of(proposal)
    assert made["old"].lifecycle.state == "retired"
    assert made["old"].lifecycle.replaced_by == "e0001"
    assert made["e0001"].active
    assert made["e0001"].has_link(LinkKind.CONTRADICTS, "old")
    assert "rule 14: e0001 supersedes old" in proposal.rationale


async def test_user_contradiction_keeps_app_owned_record_and_link() -> None:
    ingestor, _, state = build(_scripts(links=[{"kind": "contradicts", "to": "old"}]))
    await seed(
        state,
        entry(
            "old",
            category="preference",
            text=OLD_TEXT,
            data=IDENTITY,
            origin=Origin.APP,
            source_app="fitness",
            confidence=1.0,
            tier=Tier.PROFILE,
        ),
    )
    proposal = await ingestor.ingest(
        SPACE, user_request("I now prefer evening runs"), skip_gate=True, decision_id=DECISION
    )
    made = entries_of(proposal)
    assert "old" not in made
    assert made["e0001"].active
    assert made["e0001"].has_link(LinkKind.CONTRADICTS, "old")
    assert "supersedes old" not in proposal.rationale


async def test_temporary_exception_is_not_reinforced_into_profile() -> None:
    ingestor, _, state = build(_scripts(tier="situation", until=at(72).isoformat()))
    await seed(
        state,
        entry(
            "old",
            category="preference",
            text=OLD_TEXT,
            data=IDENTITY,
            origin=Origin.USER,
            confidence=1.0,
            tier=Tier.PROFILE,
        ),
    )
    proposal = await ingestor.ingest(
        SPACE,
        user_request("Only this week, evenings instead"),
        skip_gate=True,
        decision_id=DECISION,
    )
    made = entries_of(proposal)
    assert "old" not in made
    assert made["e0001"].active
    assert made["e0001"].tier is Tier.SITUATION
    assert made["e0001"].until == at(72)


async def test_profile_observation_is_not_reinforced_into_existing_situation() -> None:
    ingestor, _, state = build(_scripts())
    await seed(
        state,
        entry(
            "old",
            category="preference",
            text=NEW_TEXT,
            data=IDENTITY,
            origin=Origin.USER,
            confidence=1.0,
            tier=Tier.SITUATION,
            until=at(24),
        ),
    )
    proposal = await ingestor.ingest(
        SPACE,
        user_request("From now on I prefer evening runs"),
        skip_gate=True,
        decision_id=DECISION,
    )
    made = entries_of(proposal)
    assert "old" not in made
    assert made["e0001"].tier is Tier.PROFILE
    assert made["e0001"].active


async def test_exact_duplicate_without_links_still_reinforces() -> None:
    ingestor, _, state = build(_scripts())
    await seed(
        state,
        entry(
            "old",
            category="preference",
            text=NEW_TEXT,
            data=IDENTITY,
            origin=Origin.USER,
            confidence=1.0,
            tier=Tier.PROFILE,
        ),
    )
    proposal = await ingestor.ingest(
        SPACE, user_request("I prefer evening runs"), skip_gate=True, decision_id=DECISION
    )
    made = entries_of(proposal)
    assert list(made) == ["old"]
    assert [e.event_id for e in made["old"].evidence] == [EVENT]
    assert "same preference as old" in proposal.rationale


async def test_benign_link_on_repeat_still_reinforces_without_duplicate() -> None:
    ingestor, _, state = build(_scripts(links=[{"kind": "about", "to": "anchor"}]))
    await seed(
        state,
        entry(
            "old",
            category="preference",
            text=NEW_TEXT,
            data=IDENTITY,
            origin=Origin.USER,
            confidence=1.0,
            tier=Tier.PROFILE,
        ),
        entry("anchor", text="The running schedule", tier=Tier.SITUATION),
    )
    proposal = await ingestor.ingest(
        SPACE, user_request("I prefer evening runs"), skip_gate=True, decision_id=DECISION
    )
    made = entries_of(proposal)
    assert list(made) == ["old"]
    assert [e.event_id for e in made["old"].evidence] == [EVENT]


async def test_same_tier_situation_reinforces_and_moves_until() -> None:
    ingestor, _, state = build(_scripts(tier="situation", until=at(96).isoformat()))
    await seed(
        state,
        entry(
            "old",
            category="preference",
            text=NEW_TEXT,
            data=IDENTITY,
            origin=Origin.USER,
            confidence=1.0,
            tier=Tier.SITUATION,
            until=at(24),
        ),
    )
    proposal = await ingestor.ingest(
        SPACE,
        user_request("Keep evening runs for this week"),
        skip_gate=True,
        decision_id=DECISION,
    )
    made = entries_of(proposal)
    assert list(made) == ["old"]
    assert made["old"].until == at(96)
    assert delta(proposal, "scheduler/timers/until:old")["due_at"] == at(96).isoformat()


async def test_identity_match_finds_profile_after_earlier_situation() -> None:
    """A wrong-tier identity match cannot hide an existing same-tier entry (F3)."""
    ingestor, _, state = build(_scripts())
    await seed(
        state,
        entry(
            "a_situation",
            category="preference",
            text=NEW_TEXT,
            data=IDENTITY,
            origin=Origin.USER,
            confidence=1.0,
            tier=Tier.SITUATION,
            until=at(24),
        ),
        entry(
            "z_profile",
            category="preference",
            text=NEW_TEXT,
            data=IDENTITY,
            origin=Origin.USER,
            confidence=1.0,
            tier=Tier.PROFILE,
        ),
    )
    proposal = await ingestor.ingest(
        SPACE, user_request("I prefer evening runs"), skip_gate=True, decision_id=DECISION
    )
    made = entries_of(proposal)
    assert list(made) == ["z_profile"]
    assert [e.event_id for e in made["z_profile"].evidence] == [EVENT]
    assert "same preference as z_profile" in proposal.rationale


async def test_until_without_tier_is_a_temporary_situation_not_a_dropped_profile() -> None:
    """F4: until without tier means a bounded correction, not a bad profile observation."""
    ingestor, agent, state = build(_scripts(until=at(72).isoformat()))
    await seed(
        state,
        entry(
            "old",
            category="preference",
            text=OLD_TEXT,
            data=IDENTITY,
            origin=Origin.USER,
            confidence=1.0,
            tier=Tier.PROFILE,
        ),
    )
    proposal = await ingestor.ingest(
        SPACE, user_request("Only this week, evenings"), skip_gate=True, decision_id=DECISION
    )
    made = entries_of(proposal)
    assert "old" not in made
    assert made["e0001"].tier is Tier.SITUATION
    assert made["e0001"].until == at(72)
    assert [request.task for request in agent.requests] == ["ingest.intake"]


async def test_explicit_profile_with_until_is_rejected_by_primitive() -> None:
    """Explicitly conflicting tier and until must not be silently transformed."""
    ingestor, _, state = build(_scripts(tier="profile", until=at(72).isoformat()))
    await seed(
        state,
        entry(
            "old",
            category="preference",
            text=OLD_TEXT,
            data=IDENTITY,
            origin=Origin.USER,
            confidence=1.0,
            tier=Tier.PROFILE,
        ),
    )
    proposal = await ingestor.ingest(
        SPACE, user_request("Conflicting temporal profile"), skip_gate=True, decision_id=DECISION
    )
    assert "dropped observe:" in proposal.rationale
    assert "until is set only on a situation" in proposal.rationale
    assert "old" not in entries_of(proposal)
