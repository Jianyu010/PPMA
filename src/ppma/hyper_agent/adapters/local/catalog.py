"""The reviewed candidates this build may offer, and how one is chosen (#773 §8.2, §8.4).

Two rules shape this module.

*Compatibility first, preference second.* A candidate is offered only when the machine can hold
it: its published memory guidance has to fit inside the memory the machine actually has, with
headroom for the system and the context that shares the window, and its download has to fit in
free disk. Nothing is offered "close enough" and nothing is trimmed to fit — an option that would
not answer inside the interactive bound is worse than no option.

*No unpinned download.* A candidate whose digest this build has not resolved carries ``None`` and
is offered as a name the chooser knows but the installer must refuse. A tag can be re-pointed; a
digest cannot, so an unresolved one is shown, not silently resolved at install time.

Ordering is by the resource a trial would cost, smallest first. That is deliberate: the doc asks
for ranking by measured latency and task quality, and this build has no measurements on the
owner's hardware, so every candidate reports ``unprofiled`` and the honest order is the cheapest
trial first. A quality claim would need evidence this release does not have.
"""

from __future__ import annotations

from ppma.hyper_agent.ports.local_install import Candidate, CandidateList, HardwareSnapshot

CATALOG_REVISION = "2026-10-23.2"
"""The revision of this list. A saved choice names it so a later build can tell it is stale."""

MAX_OFFERED = 3
"""The most options a chooser shows: more than three is a menu, not a choice (§8.2)."""

MEMORY_HEADROOM = 0.8
"""The share of physical memory a model may claim, leaving room for the system and the context.

A model whose guidance exceeds this is not offered: the figures are the publisher's for the
weights, and the window, the prompt and the rest of the app need the remainder.
"""

_GIB = 1024**3

CATALOG: tuple[Candidate, ...] = (
    # Digest left unresolved on purpose: this build pins no manifest, so an install must refuse
    # the candidate rather than pull whatever the tag points at today.
    Candidate(
        catalog_id="llama32-3b",
        label="lightweight",
        model="llama3.2:3b",
        digest=None,
        download_bytes=2 * _GIB,
        memory_bytes=4 * _GIB,
        context_tokens=131_072,
        tier="lightweight",
        reason="Fits a small machine; the cheapest trial.",
    ),
    Candidate(
        catalog_id="qwen3-4b",
        label="balanced",
        model="qwen3:4b",
        digest=None,
        download_bytes=3 * _GIB,
        memory_bytes=5 * _GIB,
        context_tokens=40_960,
        tier="balanced",
        reason="The usual first trial on a recent laptop.",
    ),
    # The one digest this build could verify: read from the registry manifest a local daemon
    # resolved for this tag (``GET /api/tags``), not from a page's short hash, with the size the
    # store reported. A pinned digest keeps its meaning when the tag is re-pointed upstream, which
    # is the whole reason to pin one; the entries above stay unresolved because no manifest for
    # them was seen here, and an install must refuse those rather than pull a moving tag.
    Candidate(
        catalog_id="qwen3-8b",
        label="stronger",
        model="qwen3:8b",
        digest="sha256:500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41",
        download_bytes=5_225_388_164,
        memory_bytes=9 * _GIB,
        context_tokens=40_960,
        tier="stronger",
        reason="Needs a roomy machine; slower on battery.",
    ),
)

_TIERS = {"lightweight": 0, "balanced": 1, "stronger": 2}


def fits(candidate: Candidate, snapshot: HardwareSnapshot) -> bool:
    """Whether this machine can hold the candidate at all.

    Memory and disk are both required: a machine that will not report its memory (``0``) gets no
    memory-hungry offer rather than a guess, and free disk is checked because the download lands
    before anything can be started.
    """
    if snapshot.memory_bytes <= 0:
        return False
    if candidate.memory_bytes > snapshot.memory_bytes * MEMORY_HEADROOM:
        return False
    return candidate.download_bytes <= snapshot.free_disk_bytes


def recommend(
    snapshot: HardwareSnapshot,
    *,
    limit: int = MAX_OFFERED,
    catalog: tuple[Candidate, ...] = CATALOG,
) -> CandidateList:
    """The candidates worth offering this machine, at most ``limit`` of them.

    An empty answer is a normal outcome, not an error: the app keeps working on the API alone and
    ``note`` says why in one sentence, without a stack trace or a demand to free disk.
    """
    offered = sorted(
        (candidate for candidate in catalog if fits(candidate, snapshot)),
        key=lambda candidate: (_TIERS[candidate.tier], candidate.memory_bytes, candidate.model),
    )[:limit]
    return CandidateList(
        snapshot=snapshot,
        catalog_revision=CATALOG_REVISION,
        candidates=tuple(offered),
        api_only=not offered,
        note=None if offered else _no_candidates_note(snapshot),
    )


def entry(catalog_id: str, *, catalog: tuple[Candidate, ...] = CATALOG) -> Candidate | None:
    """The reviewed candidate with this id, whether or not it fits this machine."""
    return next((candidate for candidate in catalog if candidate.catalog_id == catalog_id), None)


def disk_shortfall(candidate: Candidate, snapshot: HardwareSnapshot) -> int:
    """How many bytes this machine is short of the download, or ``0`` when it fits.

    Read after a choice, against the disk as it is *now*: free space is not part of the snapshot id,
    so the moment of confirming is the moment to check it (§8.5 "重新核对磁盘/兼容性").
    """
    return max(0, candidate.download_bytes - snapshot.free_disk_bytes)


def _no_candidates_note(snapshot: HardwareSnapshot) -> str:
    """One bounded sentence: what was missing, so the owner can tell whether to bother."""
    if snapshot.memory_bytes <= 0:
        return "This system does not report its memory, so no local model can be sized safely."
    if snapshot.memory_bytes < 4 * _GIB:
        return "This machine has too little memory for the models this build reviewed."
    return "No reviewed model fits the free space and memory this machine reports."
