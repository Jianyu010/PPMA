"""#773 D1: which local models a given machine is offered, and the honest refusals.

Offline and pure: the snapshot is a value the test writes, so no machine's real memory or disk
changes what these assert.
"""

from __future__ import annotations

from ppma.hyper_agent.adapters.local.catalog import (
    CATALOG,
    CATALOG_REVISION,
    MAX_OFFERED,
    MEMORY_HEADROOM,
    fits,
    recommend,
)
from ppma.hyper_agent.ports.local_install import Candidate, HardwareSnapshot

GIB = 1024**3


def _machine(
    *,
    memory: int = 16 * GIB,
    free: int = 100 * GIB,
    accelerator: str = "apple-silicon",
) -> HardwareSnapshot:
    return HardwareSnapshot(
        snapshot_id="snap-1",
        platform="darwin",
        machine="arm64",
        cpu_count=10,
        memory_bytes=memory,
        free_disk_bytes=free,
        accelerator=accelerator,
    )


def test_a_roomy_machine_is_offered_the_three_sizes_smallest_first() -> None:
    offered = recommend(_machine())
    assert [candidate.tier for candidate in offered.candidates] == [
        "lightweight",
        "balanced",
        "stronger",
    ]
    assert offered.api_only is False
    assert offered.note is None
    assert offered.catalog_revision == CATALOG_REVISION


def test_a_modest_machine_is_only_offered_what_it_can_hold() -> None:
    """Eight gigabytes hold the two smaller sizes and not the larger one (#773 §8.2)."""
    offered = recommend(_machine(memory=8 * GIB))
    assert [candidate.model for candidate in offered.candidates] == ["llama3.2:3b", "qwen3:4b"]


def test_memory_headroom_is_respected_rather_than_spent_to_the_last_byte() -> None:
    """The strongest candidate's guidance fits in total RAM but not inside the headroom."""
    snapshot = _machine(memory=10 * GIB)
    assert snapshot.memory_bytes > 9 * GIB
    assert not fits(CATALOG[2], snapshot)
    assert [candidate.model for candidate in recommend(snapshot).candidates] == [
        "llama3.2:3b",
        "qwen3:4b",
    ]


def test_a_machine_with_no_room_is_api_only_with_one_bounded_sentence() -> None:
    offered = recommend(_machine(memory=3 * GIB))
    assert offered.candidates == ()
    assert offered.api_only is True
    assert offered.note is not None
    assert "\n" not in offered.note


def test_an_unreported_memory_is_not_guessed_at() -> None:
    """A platform that will not say how much memory it has gets no memory-hungry offer."""
    offered = recommend(_machine(memory=0))
    assert offered.api_only is True
    assert offered.note is not None
    assert "memory" in offered.note.lower()


def test_free_disk_filters_a_candidate_that_could_not_be_downloaded() -> None:
    offered = recommend(_machine(free=2 * GIB + 1))
    assert [candidate.model for candidate in offered.candidates] == ["llama3.2:3b"]


def test_the_headroom_constant_is_the_share_it_claims_to_be() -> None:
    assert 0 < MEMORY_HEADROOM < 1


def test_no_more_than_three_options_are_offered() -> None:
    crowded = tuple(
        candidate.model_copy(update={"catalog_id": f"c{index}", "model": f"m{index}"})
        for index, candidate in enumerate(CATALOG * 2)
    )
    offered = recommend(_machine(), catalog=crowded)
    assert len(offered.candidates) == MAX_OFFERED == 3


def test_a_candidate_is_pinned_by_a_manifest_digest_or_shown_unresolved() -> None:
    """A digest is pinned from a manifest this build saw, never resolved at install time.

    One candidate was verified against the registry manifest a local daemon resolved; the rest
    carry ``None`` and an install must refuse them rather than pull whatever a tag points at.
    """
    pinned = [candidate for candidate in CATALOG if candidate.digest is not None]
    assert pinned, "nothing could be installed at all"
    for candidate in pinned:
        digest = candidate.digest or ""
        assert digest.startswith("sha256:")
        assert len(digest.removeprefix("sha256:")) == 64
    assert len(pinned) < len(CATALOG), "an unresolved digest must still be representable"


def test_an_advertised_window_is_carried_as_advertised_not_as_a_promise() -> None:
    assert all(candidate.context_tokens > 0 for candidate in CATALOG)
    assert all(candidate.evidence == "unprofiled" for candidate in CATALOG)


def test_a_candidate_with_no_memory_guidance_is_still_weighed_by_disk() -> None:
    thin = Candidate(
        catalog_id="x",
        label="lightweight",
        model="m",
        download_bytes=1,
        memory_bytes=0,
        context_tokens=1,
        tier="lightweight",
    )
    assert fits(thin, _machine(memory=4 * GIB))
    assert not fits(thin, _machine(memory=4 * GIB, free=0))
