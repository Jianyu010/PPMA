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
    SHORT_DISK,
    TIGHT_MEMORY,
    TOO_LARGE_MEMORY,
    UNREAD_DISK,
    UNREAD_MEMORY,
    fits,
    recommend,
    withheld,
)
from ppma.hyper_agent.adapters.local.peak import memory_requirement
from ppma.hyper_agent.ports.local_install import Candidate, HardwareSnapshot
from ppma.hyper_agent.ports.local_peak import TRIAL_CONTEXT_TOKENS

GIB = 1024**3


def _machine(
    *,
    memory: int = 16 * GIB,
    free: int = 100 * GIB,
    accelerator: str = "apple-silicon",
    pressure: str = "unknown",
) -> HardwareSnapshot:
    return HardwareSnapshot(
        snapshot_id="snap-1",
        platform="darwin",
        machine="arm64",
        cpu_count=10,
        memory_bytes=memory,
        free_disk_bytes=free,
        accelerator=accelerator,
        memory_pressure=pressure,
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


def test_every_candidate_is_pinned_by_a_manifest_digest() -> None:
    """Each offer names a manifest this build resolved, never a tag to resolve at install time.

    The digests are the sha256 of each tag's registry manifest body — the value a daemon reports as
    the model's own digest in ``/api/tags`` — and the sizes are those manifests' layers plus their
    config blobs, so an offer and a shortfall sentence use the bytes a pull reports rather than a
    rounded "about 2 GB".
    """
    for candidate in CATALOG:
        digest = candidate.digest or ""
        assert digest.startswith("sha256:"), candidate.catalog_id
        assert len(digest.removeprefix("sha256:")) == 64, candidate.catalog_id
        assert candidate.download_bytes > 0, candidate.catalog_id
    digests = [candidate.digest for candidate in CATALOG]
    assert len(set(digests)) == len(digests), "two candidates cannot pin the same manifest"


def test_an_unresolved_digest_stays_representable_and_is_never_resolved_here() -> None:
    """The rule outlives this list: a future entry may be listed before its digest is known.

    ``recommend`` passes ``None`` through rather than resolving a tag on the way to an offer, so a
    chooser can still show the name while an install refuses it (§8.3).
    """
    unpinned = CATALOG[0].model_copy(update={"digest": None})
    offered = recommend(_machine(), catalog=(unpinned,))
    assert [candidate.digest for candidate in offered.candidates] == [None]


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


def test_an_offer_carries_the_footprint_a_trial_would_take() -> None:
    """The chooser shows what the model would hold, not a publisher's figure for an unnamed window.

    Every offered candidate is priced at the window an install would start it with, so the number
    the owner reads and the number the fit used are the same number (D05).
    """
    offered = recommend(_machine())
    assert offered.candidates
    for candidate in offered.candidates:
        peak = candidate.trial_peak
        assert peak is not None, candidate.catalog_id
        assert peak.context_tokens == TRIAL_CONTEXT_TOKENS
        assert peak.total_bytes == (
            peak.weights_bytes + peak.kv_bytes + peak.runtime_bytes + peak.slot_bytes
        )
        assert peak.weights_bytes == candidate.download_bytes


def test_a_candidate_without_a_geometry_is_offered_without_a_peak() -> None:
    """No shape, no number: the card falls back to the publisher rather than showing arithmetic."""
    unknown = CATALOG[0].model_copy(update={"kv": None, "catalog_id": "unknown"})
    offered = recommend(_machine(), catalog=(unknown,))
    assert [candidate.trial_peak for candidate in offered.candidates] == [None]


def test_a_small_file_at_a_wide_window_is_refused_rather_than_offered() -> None:
    """D05 in one line: 1.9 GB of weights, 14 GB of cache, and no machine left to hold it.

    The trial window fits this machine, and the window the model's own card advertises does not:
    the same file is offered or refused depending on the window, which is exactly what a file size
    cannot say.
    """
    llama = CATALOG[0]
    machine = _machine()
    assert fits(llama, machine)
    assert not fits(llama, machine, context_tokens=131_072)
    assert memory_requirement(llama) < memory_requirement(llama, context_tokens=131_072)


def test_memory_that_is_tight_right_now_offers_only_the_lightweight_model() -> None:
    """§8.5 line 210: a machine short of memory gets the light model and the API, nothing heavier.

    The machine is the same one that is offered all three sizes when pressure is normal, so the
    narrow answer comes from the pressure reading alone and not from memory or disk.
    """
    assert len(recommend(_machine()).candidates) == 3
    tight = recommend(_machine(pressure="tight"))
    assert [candidate.tier for candidate in tight.candidates] == ["lightweight"]
    assert tight.api_only is False
    assert tight.note is None


def test_an_unread_pressure_withholds_nothing() -> None:
    """A platform that will not report its pressure keeps the answer it gave before the field.

    ``unknown`` is a reading this build could not take, not a machine that is short of memory.
    """
    unread = recommend(_machine(pressure="unknown"))
    normal = recommend(_machine(pressure="normal"))
    assert unread.candidates == normal.candidates
    assert (unread.api_only, unread.note) == (normal.api_only, normal.note)


def test_tight_memory_with_nowhere_to_put_the_light_model_is_api_only_with_a_reason() -> None:
    offered = recommend(_machine(pressure="tight", free=1 * GIB))
    assert offered.candidates == ()
    assert offered.api_only is True
    assert offered.note is not None
    assert "tight" in offered.note.lower()
    assert "\n" not in offered.note


def test_pressure_narrows_the_offer_without_changing_whether_a_model_fits() -> None:
    """``fits`` stays a question about the machine; pressure only decides what may be shown.

    Keeping the two apart is what lets a saved choice still be checked against the hardware it was
    made on, instead of disappearing because the owner was busy in another app at the time.
    """
    tight = _machine(pressure="tight")
    assert all(fits(candidate, tight) for candidate in CATALOG)
    assert len(recommend(tight).candidates) == 1


def _tier(name: str) -> Candidate:
    return next(candidate for candidate in CATALOG if candidate.tier == name)


def test_every_rule_that_withholds_a_candidate_has_its_own_name() -> None:
    """One vocabulary for "why not", so a refusal can name the reading that withheld it.

    The confirm step asks this instead of deriving the rules a second time (``#773`` D1): an
    unnameable reason would reach the owner as "not a candidate this machine can install", which
    is false for a model the machine can hold and is only busy right now.
    """
    balanced = _tier("balanced")
    assert withheld(balanced, _machine()) is None
    assert withheld(balanced, _machine(pressure="tight")) == TIGHT_MEMORY
    assert withheld(balanced, _machine(memory=0)) == UNREAD_MEMORY
    assert withheld(balanced, _machine(memory=4 * GIB)) == TOO_LARGE_MEMORY
    assert withheld(balanced, _machine(free=0)) == UNREAD_DISK
    assert withheld(balanced, _machine(free=1 * GIB)) == SHORT_DISK


def test_the_lightest_tier_is_not_withheld_by_pressure() -> None:
    """§8.5 line 210 narrows the offer to one model; it does not empty it."""
    assert withheld(_tier("lightweight"), _machine(pressure="tight")) is None


def test_a_failed_memory_reading_is_named_before_a_failed_disk_one() -> None:
    """Two readings can fail at once, and the sentence names the one the note names first.

    An unread volume is named before a merely short one so that "free some space" is never said
    about a volume nobody read; a machine that cannot hold the model at all is named before both,
    because freeing space would not help it.
    """
    balanced = _tier("balanced")
    assert withheld(balanced, _machine(memory=0, free=0)) == UNREAD_MEMORY
    assert withheld(balanced, _machine(memory=4 * GIB, free=0)) == TOO_LARGE_MEMORY


def test_a_volume_that_cannot_be_read_is_not_reported_as_a_full_one() -> None:
    """``free_disk_bytes == 0`` is the unreadable sentinel, and the sentence has to say so.

    The refusal is the same one a full disk earns — nothing is offered, because nothing is promised
    to fit a volume nobody read — but "no reviewed model fits the free space and memory this
    machine reports" would send the owner hunting for room that may be there in plenty (§8.5
    安装卷剩余空间).
    """
    offered = recommend(_machine(free=0))
    assert offered.candidates == ()
    assert offered.api_only is True
    assert offered.note is not None
    assert "does not report the free space" in offered.note
    assert "free some space" not in offered.note
    assert "\n" not in offered.note


def test_a_disk_that_was_read_and_is_merely_short_keeps_the_old_sentence() -> None:
    """The new branch must not swallow the case it was carved out of: a readable, short volume."""
    short = recommend(_machine(free=1))
    unread = recommend(_machine(free=0))
    assert short.api_only is True
    assert unread.api_only is True
    assert short.note != unread.note
    assert short.note is not None
    assert "does not report" not in short.note
    assert short.note == "No reviewed model fits the free space and memory this machine reports."


def test_an_unread_volume_still_refuses_rather_than_guessing_it_fits() -> None:
    """Saying why is not the same as letting the download through: the answer stays "no promise"."""
    unread = _machine(free=0)
    assert not any(fits(candidate, unread) for candidate in CATALOG)
