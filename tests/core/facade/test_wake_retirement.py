"""A retirement under the ask reruns it exactly as a rewrite does (§15, A21's other verb).

A21's row names two things that can happen to an entry the Commander already read: it is modified,
or it is retired. ``tests/core/facade/test_wake_reruns.py`` pins the first — the agent rewrites the
entry's text after answering — and the second is not the same event. A retirement is not new text
written over the old one: the record keeps its claim and gains a retired lifecycle, so the read the
answer was reached on is not merely out of date, it is about something the space no longer holds.

Both verbs reach the commit-time re-check through one line: ``Wake._versions`` compares each
relied-on record's version, and a state store stamps the space's next version on every record a
commit writes, so a retirement — a write like any other — moves it exactly as a rewrite would. That
is worth pinning rather than inferring. An implementation that compared the entry's *text* would see
nothing change in a retirement — the claim is untouched — and would publish the answer reached on an
entry the space has already let go.

What the second ask may still show is the other half of the same fact. The entry left the surface,
so it is no longer listed or expanded as live; but the wake itself named it, and ``WOKE_BY`` says
which state it is in and why (spec §8.1), which is how the model can answer "it was retired"
instead of guessing from an absence.
"""

from datetime import timedelta

import pytest

from ppma.core.surface.entry import Entry
from ppma.core.surface.layout import SURFACE_EXTERNAL
from ppma.core.surface.primitives import Actor, retire
from tests.core.facade.test_wake_reruns import (
    DECIDE,
    NOW,
    SPACE,
    THURSDAY,
    Built,
    _build,
    _decide,
    _entry,
    _run,
)

pytestmark = pytest.mark.anyio

WOKE_BY = "WOKE_BY"
"""The label ``commander.prompts`` renders the wake description under (spec §8.1)."""


def _retired(item: Entry) -> Entry:
    """``item`` after the Core's own let-go, through the primitive that writes it.

    ``retire`` stamps ``last_changed`` with the actor's time, so the entry's version moves with the
    lifecycle — which is the only thing the commit-time re-check compares.
    """
    entries = {item.entry_id: item}
    return retire(
        entries,
        Actor(
            event_id="timer:" + item.entry_id,
            at=NOW + timedelta(minutes=1),
            source_app=None,
            user=False,
            core=True,
        ),
        item.entry_id,
        "the plan was cancelled",
    )


def _block(index: int, label: str, built: Built) -> str:
    """The content of the ``label`` block of decide ask ``index``."""
    asks = [request for request in built.agent.inner.requests if request.task == DECIDE]
    for block in asks[index].context:
        if block.label == label:
            return block.content
    raise AssertionError(f"decide ask {index} has no {label} block")


async def test_an_entry_retired_during_the_ask_is_not_decided_on_the_read() -> None:
    # A21: the entry the ask read is retired while the model is thinking. The first answer was
    # reached on an entry the space no longer holds, so it must not be published: the wake asks
    # again, the retired entry is no longer read as live, and what it commits is the second
    # answer's.
    built = await _build(
        {
            DECIDE: [
                _decide("Nothing to change on e1: Thursday stands."),
                _decide("Nothing to change: e1 was retired."),
            ]
        },
        _retired(_entry("e1", THURSDAY)),
        times=1,
    )

    handled = await _run(built)

    assert handled is not None
    assert built.agent.asked == 2, "a retirement under the ask reruns it, as a rewrite does"
    assert '"e1"' in _block(0, SURFACE_EXTERNAL, built), "the first ask read it on the surface"
    assert '"e1"' not in _block(1, SURFACE_EXTERNAL, built), "the second does not read it as live"
    assert '"state": "retired"' in _block(1, WOKE_BY, built), (
        "the wake named it, so the model is told what became of it and why"
    )
    assert "the plan was cancelled" in _block(1, WOKE_BY, built), "the reason, not just the state"
    assert "retired" in handled.decision.rationale, "the committed decision is the second answer's"
    assert "Thursday stands" not in handled.decision.rationale, "the stale answer was not published"
    assert await built.state.list(SPACE, prefix="surface/wake/") == [], "the wake record is spent"
