"""``Ingestor.trim``: the trimming pass applies verbs as the Core and records the size."""

from typing import Any

import pytest

from ppma.core.surface.entry import Entry, Hold, Origin, Tier, Times
from ppma.core.surface.size import SIZE_KEY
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
    assert agent.requests[0].context[3].content == '{"tokens": 70000}'
    assert "Compress it as much as\nyou can" in agent.requests[0].instructions
    assert "There is no size to reach" in agent.requests[0].instructions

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
    # #953: what the trim left moves the next trigger.
    after = int(size.ref.split("after=")[1].split()[0])
    assert delta(proposal, SIZE_KEY)["after"] == after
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


async def test_a_timed_out_trim_retires_only_the_overdue_situations() -> None:
    """The ``ingest.trim`` ask runs out of time (#835): the Core lets go of every situation past
    its ``until`` and keeps every situation still in its time, however large the surface is
    (#953: no size to reach)."""
    overdue = _aged(entry("old1", until=at(-2), text="A situation whose time passed"), -80)
    app_overdue = _aged(
        entry("old2", until=at(-1), text="Another past one", origin=Origin.APP, source_app="code"),
        -60,
    )
    stale = _aged(entry("old3", until=at(30), text="Untouched for days, still in time"), -90)
    fresh = _aged(entry("new1", until=at(5), text="A situation seen just now"), 0)
    ingestor, agent, state = build(
        {"ingest.trim": BudgetExhaustedError("ask time budget exhausted")}
    )
    await seed(state, fresh, overdue, stale, app_overdue)

    proposal = await ingestor.trim(
        SPACE, measured=200_000, threshold=1, decision_id=DECISION, caused_by=OVERSIZE
    )

    assert tasks(agent) == ["ingest.trim"]
    assert proposal.skipped is None
    changed = entries_of(proposal)
    assert sorted(changed) == ["old1", "old2"]
    assert not changed["old1"].active
    assert not changed["old2"].active
    assert "time had passed" in (changed["old1"].lifecycle.reason or "")
    assert "ask time budget exhausted" in proposal.rationale
    assert "core trim: retired 2 overdue situations" in proposal.rationale
    assert "after" in delta(proposal, SIZE_KEY)


async def test_the_core_trim_never_retires_what_it_may_not() -> None:
    """With nothing overdue but stated, held, lasting or in-time entries, the Core's trim keeps
    them all: the user's and an app's lasting entries, held work, a lasting fact PPMA extracted,
    an extracted episode and a situation still in its time. A held overdue situation stays too."""
    situation = _aged(entry("s1", until=at(10)), -1)
    episode = _aged(entry("e1", category="episode", tier=Tier.PROFILE, text="Ran 5 km"), -99)
    held = _held("h1")
    held_overdue = _aged(entry("h2", until=at(-5)).model_copy(update={"hold": held.hold}), -90)
    protected = (
        entry("u1", tier=Tier.PROFILE, origin=Origin.USER, category="preference", text="Mine"),
        entry("a1", tier=Tier.PROFILE, origin=Origin.APP, source_app="diet", text="Target"),
        entry("f1", tier=Tier.PROFILE, text="Lives in Shenzhen"),
        held,
        held_overdue,
    )
    ingestor, _, state = build({"ingest.trim": {"apply": [], "deviations": []}})
    await seed(state, situation, episode, *protected)

    proposal = await ingestor.trim(
        SPACE, measured=200_000, threshold=1, decision_id=DECISION, caused_by=OVERSIZE
    )

    assert entries_of(proposal) == {}
    assert "core trim" not in proposal.rationale
    # Nothing changed, yet the trim's result is on record: the next trigger moves (#953).
    assert "after" in delta(proposal, SIZE_KEY)
