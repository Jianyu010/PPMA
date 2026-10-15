"""``Ingestor.trim``: the trimming pass applies verbs as the Core and records the size."""

from typing import Any

import pytest

from ppma.core.surface.entry import Origin, Tier
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.hyper_agent.ports.errors import PermanentInferenceError
from tests.core.ingestor.helpers import (
    DECISION,
    SPACE,
    at,
    build,
    delta,
    entries_of,
    entry,
    seed,
    tasks,
)

pytestmark = pytest.mark.anyio

OVERSIZE = "01J0000000000000000000OS01"


def _trim(request: AskRequest) -> dict[str, Any]:
    return {
        "apply": [
            {"verb": "deactivate", "args": {"entry": "s1", "reason": "stale"}, "reason": "stale"},
            {
                "verb": "reinforce",
                "args": {"entry": "s2", "until": at(1).isoformat(), "summary": "sooner"},
                "reason": "bring until forward",
            },
            {"verb": "deactivate", "args": {"entry": "u1", "reason": "x"}, "reason": "x"},
        ],
        "deviations": [],
    }


async def test_trim_retires_moves_until_and_records_the_size() -> None:
    ingestor, agent, state = build({"ingest.trim": _trim})
    await seed(
        state,
        entry("s1", until=at(5), text="An old situation"),
        entry("s2", until=at(40), text="A long one", origin=Origin.APP, source_app="diet"),
        entry("u1", tier=Tier.PROFILE, origin=Origin.USER, category="preference", text="Mine"),
    )
    proposal = await ingestor.trim(
        SPACE, measured=70_000, threshold=64_000, decision_id=DECISION, caused_by=OVERSIZE
    )
    assert tasks(agent) == ["ingest.trim"]
    labels = [block.label for block in agent.requests[0].context]
    assert labels == ["NOW", "SURFACE_EXTERNAL", "SURFACE_INTERNAL", "VERBS", "SIZE"]
    assert '"tokens": 70000' in agent.requests[0].context[4].content
    assert "grown past its size limit" in agent.requests[0].instructions

    changed = entries_of(proposal)
    assert not changed["s1"].active
    assert changed["s2"].until == at(1)
    assert changed["s2"].active
    assert "u1" not in changed
    assert "dropped deactivate" in proposal.rationale
    assert "stated by the user" in proposal.rationale
    assert delta(proposal, "scheduler/timers/until:s1")["status"] == "discarded"
    assert delta(proposal, "scheduler/timers/until:s2")["due_at"] == at(1).isoformat()
    size = next(ref for ref in proposal.basis if ref.kind == "size")
    assert size.ref.startswith("before=70000 after=")
    assert size.ref.endswith("threshold=64000")
    decision = delta(proposal, f"skeleton/nodes/{DECISION}")
    assert {"kind": "caused", "to": OVERSIZE} in decision["links"]
    assert proposal.external_changed is True
    assert proposal.wake is not None


async def test_a_failed_trim_is_skipped() -> None:
    ingestor, _, _ = build({"ingest.trim": PermanentInferenceError("no")})
    proposal = await ingestor.trim(SPACE, measured=1, threshold=0, decision_id=DECISION)
    assert proposal.skipped == "ingest.trim: no"
    assert proposal.deltas == ()
