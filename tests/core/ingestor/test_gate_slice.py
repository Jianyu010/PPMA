"""The gate's surface slice (#950): a small, relevance-picked view under a token budget.

The gate used to read both whole surfaces for every event; on a busy space that was most of its
input tokens. The slice keeps the entries closest to the event, stays under ``GATE_SLICE_TOKENS``,
keeps the external/internal split and never varies between two calls for the same input.
"""

import pytest

from ppma.core.ingestor.gate_slice import GATE_SLICE_TOKENS, blocks, content_words
from ppma.core.ingestor.surfaces import Surfaces, Thresholds
from ppma.core.surface.entry import Entry, Link, LinkKind
from ppma.core.surface.size import measure
from tests.core.ingestor.helpers import (
    DECISION,
    EVENT,
    SPACE,
    build,
    entry,
    gate,
    message,
    seed,
    tasks,
)

pytestmark = pytest.mark.anyio


def _linked(entry_id: str, *, to: str, text: str) -> Entry:
    base = entry(entry_id, text=text, confidence=0.9)
    return base.model_copy(update={"links": (Link(kind=LinkKind.ABOUT, to=to),)})


def _filler(count: int) -> list[Entry]:
    return [
        entry(
            f"f{index:04d}",
            text=f"Unrelated note number {index} about all sorts of matters and errands",
            confidence=0.9,
        )
        for index in range(count)
    ]


def _surface(*entries: Entry) -> Surfaces:
    return Surfaces({item.entry_id: item for item in entries}, {}, Thresholds({}, 0.5))


def test_the_slice_stays_under_the_budget_and_keeps_the_related_entries() -> None:
    related = entry("related", text="Lunch of 1200 kcal", confidence=0.9)
    same_app = entry("same_app", text="A quiet diary page", confidence=0.9, source_app="diet")
    linked = _linked("linked", to=EVENT, text="A note about the plan")
    internal = entry("internal", text="Lunch of 1200 kcal", confidence=0.2)
    surfaces = _surface(related, same_app, linked, internal, *_filler(400))

    external_block, internal_block = blocks(surfaces, message())

    assert measure(external_block.content, internal_block.content) <= GATE_SLICE_TOKENS
    assert '"id": "related"' in external_block.content
    assert '"id": "same_app"' in external_block.content
    assert '"id": "linked"' in external_block.content
    assert '"id": "internal"' in internal_block.content
    assert '"id": "internal"' not in external_block.content


def test_the_slice_is_deterministic() -> None:
    surfaces = _surface(
        entry("a", text="Lunch of 1200 kcal"),
        entry("b", text="A hypothesis", confidence=0.2),
        *_filler(50),
    )
    assert [block.content for block in blocks(surfaces, message())] == [
        block.content for block in blocks(surfaces, message())
    ]


def test_a_small_surface_is_unchanged() -> None:
    surfaces = _surface(
        entry("hi", confidence=0.9, text="On the external surface"),
        entry("lo", confidence=0.2, text="A hypothesis"),
    )
    assert [block.content for block in blocks(surfaces, message())] == [
        block.content for block in surfaces.blocks()
    ]


async def test_run_gate_reads_the_slice_not_the_whole_surface() -> None:
    ingestor, agent, state = build({"ingest.gate": gate("noise", [], "nothing new")})
    await seed(
        state,
        entry("related", text="Lunch of 1200 kcal", confidence=0.9),
        *_filler(400),
    )

    await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)

    assert tasks(agent) == ["ingest.gate"], "the slice is the gate's, not another stage's"
    external = next(b for b in agent.requests[0].context if b.label == "SURFACE_EXTERNAL")
    internal = next(b for b in agent.requests[0].context if b.label == "SURFACE_INTERNAL")
    assert measure(external.content, internal.content) <= GATE_SLICE_TOKENS
    assert '"id": "related"' in external.content


@pytest.mark.parametrize("pad", range(0, 40, 3))
def test_a_surface_that_measures_under_the_budget_is_whole_even_near_it(pad: int) -> None:
    """Review F1: the per-entry sum over-counts the joined measure; a fitting surface is whole."""
    from ppma.core.ingestor.gate_slice import select

    def padded(count: int) -> Surfaces:
        return _surface(
            *(
                item.model_copy(
                    update={
                        "claim": item.claim.model_copy(update={"text": item.claim.text + "x" * pad})
                    }
                )
                for item in _filler(count)
            )
        )

    count = 1
    while padded(count + 1).size() <= GATE_SLICE_TOKENS:
        count += 1
    external, internal = select(padded(count), message())
    assert len(external) + len(internal) == count


def test_the_closest_entry_stays_even_when_every_entry_is_over_the_budget() -> None:
    """Review F3: a surface of oversize entries still gives the gate its closest entry."""
    from ppma.core.ingestor.gate_slice import select

    big = [
        entry(f"b{index}", text=f"long note {index} " + "word " * 5000, confidence=0.9)
        for index in range(3)
    ]
    external, internal = select(_surface(*big), message())
    assert len(external) + len(internal) == 1


def test_common_words_and_contractions_are_not_content_words() -> None:
    """#1187: ``has``, ``not`` and the like carry grammar, not a claim, and a contraction
    counts as its stem (``it's`` → ``it``, ``don't`` → ``do``), so a shared ``don't`` is
    filler; a possessive stem ("john's" → "john") still matches its plain form."""
    assert content_words(("Package has not arrived",)) == frozenset({"package", "arrived"})
    contraction = "It's the parcel\u2019s fault, don't blame me; she can\u2019t, won\u2019t"
    assert content_words((contraction,)) == frozenset({"parcel", "fault", "blame"})
    assert content_words(("John's car", "john")) == frozenset({"john", "car"})


def test_claims_sharing_only_a_modal_share_no_content_word() -> None:
    """#1215: ``cannot``, ``can`` and ``may`` carry grammar, not a claim, so two claims that
    share only such a word are unrelated for the gate's and the exit check's closeness score."""
    assert (
        content_words(("Package cannot be delivered",))
        & content_words(("We cannot find the receipt",))
        == frozenset()
    )
    assert content_words(("We can attend",)) & content_words(("They can decline",)) == frozenset()
    assert (
        content_words(("The parcel may arrive",)) & content_words(("The fee may rise",))
        == frozenset()
    )
