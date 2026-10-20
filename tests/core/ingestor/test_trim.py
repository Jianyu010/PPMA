"""``Ingestor.trim``: the trimming pass applies verbs as the Core and records the size."""

import math
from typing import Any

import pytest

from ppma.core.ingestor.shrink import FALLBACK_TARGET
from ppma.core.ingestor.surfaces import Surfaces, Thresholds
from ppma.core.surface.entry import Entry, Hold, Origin, Tier, Times
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.hyper_agent.ports.errors import BudgetExhaustedError, PermanentInferenceError
from tests.core.ingestor.helpers import (
    DECISION,
    EVENT,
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
    assert labels == ["VERBS", "SURFACE_EXTERNAL", "SURFACE_INTERNAL", "SIZE", "NOW"]
    assert '"tokens": 70000' in agent.requests[0].context[3].content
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


# ---------------------------------------------------------------- the Core's own trim (#835)


def _aged(item: Entry, hours: float) -> Entry:
    """``item`` last seen ``hours`` from now (negative: in the past)."""
    times = Times(first_seen=at(-100), last_seen=at(hours), last_changed=at(hours))
    return item.model_copy(update={"times": times})


def _size(*items: Entry) -> int:
    return Surfaces({item.entry_id: item for item in items}, {}, Thresholds({}, 0.5)).size()


def _held(entry_id: str) -> Entry:
    work = f"code://github/o/r/issues/{entry_id}"
    hold = Hold(work=work, holder="other", who="someone", event_id=EVENT, held_since=at(-50))
    item = entry(
        entry_id,
        category="commitment",
        text="Someone else's issue",
        data={"work": work},
        origin=Origin.APP,
        source_app="code",
    )
    return _aged(item.model_copy(update={"hold": hold}), -90)


async def test_a_timed_out_trim_retires_the_stalest_situations_until_the_surface_fits() -> None:
    """The ``ingest.trim`` ask runs out of time on every attempt (#835): the Core lets go of the
    stalest situations itself, oldest first, and stops once the surfaces fit."""
    oldest = _aged(entry("old1", text="A situation nobody touched for days"), -80)
    older = _aged(
        entry("old2", text="Another stale situation", origin=Origin.APP, source_app="code"), -60
    )
    newer = _aged(entry("new1", text="A situation seen an hour ago"), -1)
    newest = _aged(entry("new2", text="A situation seen just now"), 0)
    kept = (newer, newest)
    threshold = math.ceil(_size(*kept) / FALLBACK_TARGET)
    assert _size(older, *kept) > threshold * FALLBACK_TARGET
    ingestor, agent, state = build(
        {"ingest.trim": BudgetExhaustedError("ask time budget exhausted")}
    )
    await seed(state, newest, oldest, newer, older)

    proposal = await ingestor.trim(
        SPACE, measured=200_000, threshold=threshold, decision_id=DECISION, caused_by=OVERSIZE
    )

    assert tasks(agent) == ["ingest.trim"]
    assert proposal.skipped is None
    changed = entries_of(proposal)
    assert sorted(changed) == ["old1", "old2"]
    assert not changed["old1"].active
    assert not changed["old2"].active
    assert "size limit" in (changed["old1"].lifecycle.reason or "")
    assert "ask time budget exhausted" in proposal.rationale
    size = next(ref for ref in proposal.basis if ref.kind == "size")
    after = int(size.ref.split("after=")[1].split()[0])
    assert after <= threshold * FALLBACK_TARGET


async def test_the_core_trim_never_retires_what_it_may_not() -> None:
    """Even with nothing left to retire but stated or held entries, the Core's trim keeps them:
    the user's and an app's lasting entries, held work, a lasting fact PPMA extracted. An
    extracted profile episode goes, after every situation."""
    situation = _aged(entry("s1", until=at(10)), -1)
    episode = _aged(entry("e1", category="episode", tier=Tier.PROFILE, text="Ran 5 km"), -99)
    protected = (
        entry("u1", tier=Tier.PROFILE, origin=Origin.USER, category="preference", text="Mine"),
        entry("a1", tier=Tier.PROFILE, origin=Origin.APP, source_app="diet", text="Target"),
        entry("f1", tier=Tier.PROFILE, text="Lives in Shenzhen"),
        _held("h1"),
    )
    ingestor, _, state = build({"ingest.trim": {"apply": [], "deviations": []}})
    await seed(state, situation, episode, *protected)

    proposal = await ingestor.trim(
        SPACE, measured=200_000, threshold=1, decision_id=DECISION, caused_by=OVERSIZE
    )

    changed = entries_of(proposal)
    assert sorted(changed) == ["e1", "s1"]
    assert delta(proposal, "scheduler/timers/until:s1")["status"] == "discarded"
    assert "still over" in proposal.rationale
