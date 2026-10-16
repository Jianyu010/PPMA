"""``let_go``, ``keep`` (the Core actor after an exit check) and ``reapply`` (a stale commit)."""

import pytest

from ppma.core.surface.entry import Origin, Tier
from tests.core.ingestor.helpers import (
    DECISION,
    SPACE,
    at,
    build,
    delta,
    entries_of,
    entry,
    extract,
    gate,
    jurisdiction,
    keys,
    message,
    observe,
    record,
    seed,
)

pytestmark = pytest.mark.anyio


async def test_let_go_retires_an_app_asserted_situation_and_discards_its_timer() -> None:
    ingestor, agent, state = build()
    await seed(
        state,
        entry("s1", origin=Origin.APP, source_app="health", confidence=1.0, until=at(-1)),
    )
    proposal = await ingestor.let_go(SPACE, "s1", "no longer matters", decision_id=DECISION)
    assert agent.requests == []
    retired = entries_of(proposal)["s1"]
    assert not retired.active
    assert retired.lifecycle.reason == "no longer matters"
    assert delta(proposal, "scheduler/timers/until:s1")["status"] == "discarded"
    decision = delta(proposal, f"skeleton/nodes/{DECISION}")
    assert {"kind": "caused", "to": "timer:until:s1"} in decision["links"]
    assert keys(proposal, "skeleton/nodes/") == sorted(
        [f"skeleton/nodes/{DECISION}", "skeleton/nodes/s1"]
    )
    assert ("timer", "until:s1") in [(ref.kind, ref.ref) for ref in proposal.basis]
    assert proposal.external_changed is True
    assert proposal.wake is not None
    assert "let go: no longer matters" in proposal.rationale
    assert proposal.cost.calls == 0


async def test_keep_moves_the_until_and_re_arms_the_timer() -> None:
    ingestor, _, state = build()
    await seed(state, entry("s1", origin=Origin.APP, source_app="health", until=at(-1)))
    proposal = await ingestor.keep(
        SPACE, "s1", at(30), "the week is not over", decision_id=DECISION
    )
    kept = entries_of(proposal)["s1"]
    assert kept.active
    assert kept.until == at(30)
    assert kept.tier is Tier.SITUATION
    timer = delta(proposal, "scheduler/timers/until:s1")
    assert timer["due_at"] == at(30).isoformat()
    assert timer["status"] == "pending"
    assert "keep until" in proposal.rationale


async def test_keep_on_a_profile_entry_is_dropped_not_raised() -> None:
    ingestor, _, state = build()
    await seed(state, entry("p1", tier=Tier.PROFILE, category="goal"))
    proposal = await ingestor.keep(SPACE, "p1", at(30), "?", decision_id=DECISION)
    assert proposal.changed == ()
    assert proposal.skipped is None
    assert "dropped core.keep" in proposal.rationale


async def test_the_model_cannot_use_the_core_verbs() -> None:
    ingestor, _, state = build(
        {
            "ingest.gate": gate(),
            "ingest.extract": extract(record("fact")),
            "ingest.jurisdiction": jurisdiction(
                {"verb": "core.let_go", "args": {"entry": "s1", "reason": "x"}, "reason": "x"}
            ),
        }
    )
    await seed(state, entry("s1", until=at(2)))
    proposal = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    assert proposal.changed == ()
    assert "dropped core.let_go: not a registered verb" in proposal.rationale


async def test_reapply_runs_the_same_applications_on_fresh_entries_without_asking() -> None:
    ingestor, agent, state = build(
        {
            "ingest.gate": gate(),
            "ingest.extract": extract(record("fact", "Weight 78 kg")),
            "ingest.jurisdiction": jurisdiction(
                observe(0, 0.7),
                {"verb": "reinforce", "args": {"entry": "s1", "record": 0}, "reason": "more"},
            ),
        }
    )
    await seed(state, entry("s1", until=at(12)))
    first = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    assert set(first.changed) == {"e0001", "s1"}
    calls = len(agent.requests)

    # Meanwhile another commit changed s1's claim and added s2.
    fresh = {
        "s1": entry("s1", text="Weight 79 kg", until=at(12), confidence=0.85),
        "s2": entry("s2", text="Runs at 07:00", category="pattern", tier=Tier.PROFILE),
    }
    second = await ingestor.reapply(first, fresh=fresh)
    assert len(agent.requests) == calls
    created = entries_of(second)
    assert created["s1"].claim.text == "Weight 79 kg"
    assert created["s1"].confidence == 0.85
    assert len(created["s1"].evidence) == 1
    new_id = next(entry_id for entry_id in second.changed if entry_id.startswith("e"))
    assert created[new_id].claim.text == "Weight 78 kg"
    assert second.cost == first.cost
    assert second.rationale == first.rationale.replace("e0001", new_id)
    assert second.wake is not None


async def test_reapply_of_a_skipped_proposal_is_the_proposal() -> None:
    ingestor, _, _ = build({"ingest.gate": {"verdict": "maybe"}})
    skipped = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    assert skipped.skipped is not None
    assert await ingestor.reapply(skipped, fresh={}) is skipped
