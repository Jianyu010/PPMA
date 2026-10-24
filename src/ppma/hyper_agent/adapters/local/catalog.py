"""The reviewed candidates this build may offer, and how one is chosen (#773 §8.2, §8.4).

Two rules shape this module.

*Compatibility first, preference second.* A candidate is offered only when the machine can hold
it: its published memory guidance has to fit inside the memory the machine actually has, with
headroom for the system and the context that shares the window, and its download has to fit in
free disk. Nothing is offered "close enough" and nothing is trimmed to fit — an option that would
not answer inside the interactive bound is worse than no option.

*No unpinned download.* A candidate is pulled only at a digest this build resolved beforehand: a
tag can be re-pointed, a digest cannot. Every entry below is pinned; the field stays nullable so a
future one can be listed while its digest is still unknown, and an install must refuse that one
rather than resolve it on the way to the download.

Ordering is by the resource a trial would cost, smallest first. That is deliberate: the doc asks
for ranking by measured latency and task quality, and this build has no measurements on the
owner's hardware, so every candidate reports ``unprofiled`` and the honest order is the cheapest
trial first. A quality claim would need evidence this release does not have.
"""

from __future__ import annotations

from ppma.hyper_agent.ports.local_install import Candidate, CandidateList, HardwareSnapshot

CATALOG_REVISION = "2026-10-24.1"
"""The revision of this list. A saved choice names it so a later build can tell it is stale.

``.2`` (2026-10-23) pinned one digest; this revision pins the other two and replaces the rounded
download figures with the observed totals, so a choice saved against the older list names figures
this build no longer stands behind.
"""

MAX_OFFERED = 3
"""The most options a chooser shows: more than three is a menu, not a choice (§8.2)."""

MEMORY_HEADROOM = 0.8
"""The share of physical memory a model may claim, leaving room for the system and the context.

A model whose guidance exceeds this is not offered: the figures are the publisher's for the
weights, and the window, the prompt and the rest of the app need the remainder.
"""

_GIB = 1024**3

# Where every figure below comes from, so a later build can tell what was observed from what was
# rounded. A digest is the sha256 of the registry manifest body for that tag
# (``registry.ollama.ai/v2/library/<name>/manifests/<tag>``, manifest v2) — the value a daemon
# reports as the model's own digest in ``/api/tags``. That recipe was checked, not assumed: hashing
# the fetched bodies reproduces the digests the store reported for every model this machine held,
# one of them (``llama3.2:3b``) pulled here for the purpose. ``download_bytes`` is that manifest's
# layers plus its config blob, the total a pull reports, and each computed total equals the size the
# store reports for that tag — which is why the round "about 2 GB" figures gave way to the observed
# ones: this number decides whether a download is offered at all and how a shortfall is worded.
# Memory, window and media stay the publisher's guidance, never a measurement of this machine.
TEXT_ONLY: tuple[str, ...] = ("text",)
"""What a model that reads text and nothing else declares (§20 R13): no ``image``, no ``pdf``."""

CATALOG: tuple[Candidate, ...] = (
    Candidate(
        catalog_id="llama32-3b",
        label="lightweight",
        model="llama3.2:3b",
        digest="sha256:a80c4f17acd55265feec403c7aef86be0c25983ab279d83f3bcd3abbcb5b8b72",
        download_bytes=2_019_393_189,
        memory_bytes=4 * _GIB,
        context_tokens=131_072,
        # A text model: the reviewed entry says so, so an ask carrying a picture goes to the API
        # instead of being handed to an engine that would drop it (§20 R13).
        media=TEXT_ONLY,
        tier="lightweight",
        reason="Fits a small machine; the cheapest trial.",
    ),
    Candidate(
        catalog_id="qwen3-4b",
        label="balanced",
        model="qwen3:4b",
        digest="sha256:359d7dd4bcdab3d86b87d73ac27966f4dbb9f5efdfcc75d34a8764a09474fae7",
        download_bytes=2_497_293_931,
        memory_bytes=5 * _GIB,
        context_tokens=40_960,
        media=TEXT_ONLY,
        tier="balanced",
        reason="The usual first trial on a recent laptop.",
    ),
    Candidate(
        catalog_id="qwen3-8b",
        label="stronger",
        model="qwen3:8b",
        digest="sha256:500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41",
        download_bytes=5_225_388_164,
        memory_bytes=9 * _GIB,
        context_tokens=40_960,
        media=TEXT_ONLY,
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
