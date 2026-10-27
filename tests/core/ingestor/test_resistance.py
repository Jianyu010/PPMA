"""Resistance to new entries (#953): jurisdiction is told more firmly, as the surface grows past
each stick, to update what PPMA holds rather than add to it. Adding is never refused."""

import pytest

from ppma.core.ingestor import prompts
from tests.core.ingestor.helpers import (
    DECISION,
    SPACE,
    build,
    entries_of,
    entry,
    extract,
    gate,
    jurisdiction,
    message,
    observe,
    record,
    seed,
)

pytestmark = pytest.mark.anyio

SCRIPT = {
    "ingest.gate": gate("digest", ["episode"], "a logged meal"),
    "ingest.extract": extract(record("episode", "Lunch of 1200 kcal", kcal=1200)),
    "ingest.jurisdiction": jurisdiction(observe(0, 0.8)),
}


async def _framing(size_base: int, *, reason: str = "new") -> tuple[str, dict[str, object]]:
    script = {
        **SCRIPT,
        "ingest.jurisdiction": jurisdiction(observe(0, 0.8, reason=reason)),
    }
    ingestor, agent, state = build(script, size_base=size_base)
    await seed(state, entry("s1", text="Breakfast of 400 kcal"))
    proposal = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    request = next(r for r in agent.requests if r.task == "ingest.jurisdiction")
    size = next(ref.ref for ref in proposal.basis if ref.kind == "size")
    return request.instructions, {"size": size, "entries": entries_of(proposal)}


async def test_a_small_surface_meets_no_resistance() -> None:
    instructions, seen = await _framing(size_base=1_000_000)
    assert prompts.RESISTANCE_ADDITIONS[1] not in instructions
    assert prompts.RESISTANCE_ADDITIONS[2] not in instructions
    assert "level=0 after=" in str(seen["size"])
    assert str(seen["size"]).endswith("created=1 changed=0 model_created=1 new_reason=0")


async def test_a_creation_with_the_new_reason_is_counted_as_admitted() -> None:
    """#697: the admission criterion the top level asks for is recorded, not judged."""
    _, seen = await _framing(size_base=1, reason="new: no entry records the meal")
    assert str(seen["size"]).endswith("model_created=1 new_reason=1")


async def test_a_creation_with_a_full_width_colon_counts_too() -> None:
    _, seen = await _framing(size_base=1, reason="New：  no entry records the meal")  # noqa: RUF001
    assert str(seen["size"]).endswith("model_created=1 new_reason=1")


async def test_a_creation_with_any_other_reason_is_not_counted() -> None:
    _, seen = await _framing(size_base=1, reason="the closest entry is a different meal")
    assert str(seen["size"]).endswith("model_created=1 new_reason=0")


async def test_a_large_surface_is_told_to_update_and_still_may_add() -> None:
    instructions, seen = await _framing(size_base=1)
    assert instructions.endswith(prompts.RESISTANCE_ADDITIONS[2])
    assert "Adding is never refused" in instructions
    assert " level=2 " in str(seen["size"])
    assert "created=1" in str(seen["size"])
    assert "e0001" in seen["entries"]  # type: ignore[operator]  # a dict of entries


def test_the_wording_is_fixed_per_level_and_the_last_level_holds() -> None:
    framing = prompts.SINGLE_JURISDICTION_FRAMING
    assert prompts.resisted(framing, 0) == framing
    assert prompts.resisted(framing, 1).endswith(prompts.RESISTANCE_ADDITIONS[1])
    assert prompts.resisted(framing, 9) == prompts.resisted(framing, 2)


async def test_the_recorded_level_is_the_one_the_framing_was_given() -> None:
    """The basis keeps the size and level the ask saw, before the run's own entries (F2)."""
    _, seen = await _framing(size_base=1_000_000)
    size = str(seen["size"])
    before = int(size.split("before=")[1].split()[0])
    after = int(size.split("after=")[1].split()[0])
    assert after > before
