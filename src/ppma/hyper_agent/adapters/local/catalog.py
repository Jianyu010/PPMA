"""The reviewed candidates this build may offer, and how one is chosen (#773 §8.2, §8.4).

Two rules shape this module.

*Compatibility first, preference second.* A candidate is offered only when the machine can hold
it: the memory it has to be given has to fit inside the memory the machine actually has, with
headroom for the system and the context that shares the window, and its download has to fit in
free disk. Nothing is offered "close enough" and nothing is trimmed to fit — an option that would
not answer inside the interactive bound is worse than no option.

What the memory has to be given is not a flat publisher figure: :func:`memory_requirement` prices
the weights, the cache the *chosen* window needs and the runtime's own overheads, and keeps the
publisher's guidance as a floor (D05). A model whose file is small can still be too large for a
machine at the window its own card advertises, and that is the state this filter has to catch.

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

from ppma.hyper_agent.adapters.local.peak import estimate_peak, memory_requirement
from ppma.hyper_agent.ports.local_install import Candidate, CandidateList, HardwareSnapshot
from ppma.hyper_agent.ports.local_peak import TRIAL_CONTEXT_TOKENS, TRIAL_SLOTS, KvShape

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

_LIGHTEST = "lightweight"
"""The only tier a machine short of memory may be offered (§8.5 line 210)."""

_PRESSURE_TIGHT = "tight"
"""The ``memory_pressure`` reading that narrows the offer; ``unknown`` deliberately does not."""

UNREAD_MEMORY = "unread-memory"
"""The machine did not say how much memory it has, so no candidate can be sized against it."""

TOO_LARGE_MEMORY = "too-large-memory"
"""The machine said, and this candidate at this window still does not fit inside it."""

UNREAD_DISK = "unread-disk"
"""The volume did not answer, so no download is promised to fit the room it may or may not have."""

SHORT_DISK = "short-disk"
"""The volume answered and this download is larger than the room left on it."""

TIGHT_MEMORY = "tight-memory"
"""Memory is short right now, so only the lightest tier is offered until it clears (§8.5 210)."""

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

# The attention geometry D05's arithmetic needs, read on 2026-10-24 rather than recalled. Every
# entry keeps 8 key/value heads of 128 elements over its layers, so one token of context costs
# 112 KiB for the 28-layer model and 144 KiB for the two 36-layer ones — the KV cache a window
# multiplies, and the term a download size cannot stand for. llama3.2:3b is installed on this
# machine, so its numbers are its own GGUF metadata: `POST /api/show` reports block_count 28,
# attention.head_count_kv 8, key_length 128, value_length 128, and the publisher's config agrees.
# The two qwen3 entries are not installed here, so their shape comes from the published config of
# the same family (huggingface.co/Qwen/Qwen3-4B and Qwen3-8B, config.json: num_hidden_layers 36,
# num_key_value_heads 8, head_dim 128) — a claim about the weights, cited in `source`, not a
# measurement of this machine. A conversion that changed the attention shape would make these
# wrong, which is why the estimate is a floor on the requirement and never a promise of a fit.
LLAMA32_3B_KV = KvShape(
    layers=28,
    kv_heads=8,
    key_length=128,
    value_length=128,
    source="this machine's GGUF metadata for sha256:a80c4f17, read with POST /api/show",
)
QWEN3_KV = KvShape(
    layers=36,
    kv_heads=8,
    key_length=128,
    value_length=128,
    source="huggingface.co/Qwen/Qwen3-4B|8B config.json: layers, kv heads, head_dim",
)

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
        kv=LLAMA32_3B_KV,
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
        kv=QWEN3_KV,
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
        kv=QWEN3_KV,
        tier="stronger",
        reason="Needs a roomy machine; slower on battery.",
    ),
)

_TIERS = {"lightweight": 0, "balanced": 1, "stronger": 2}


def _order(candidate: Candidate) -> tuple[int, int, str]:
    """Cheapest trial first: tier, then the memory it asks for, then the tag as a tiebreak."""
    return (_TIERS[candidate.tier], candidate.memory_bytes, candidate.model)


def withheld(
    candidate: Candidate,
    snapshot: HardwareSnapshot,
    *,
    context_tokens: int = TRIAL_CONTEXT_TOKENS,
    slots: int = TRIAL_SLOTS,
) -> str | None:
    """Which rule keeps this candidate off the list right now, or ``None`` when it is on it.

    One decision with two readers: :func:`recommend` builds the list with it, and the confirm step
    asks it again to say *why* a choice is not on the list. Answering both from one function is the
    point — the sentence an owner reads then names the same reading the list applied, so a refusal
    cannot contradict the note under an empty list or deny a model the machine can hold.

    Where several rules apply the first one named here wins, and the order is
    :func:`_no_candidates_note`'s: memory before disk, and unread before merely short, because an
    unread volume is the larger promise to break. Pressure comes last and narrows only what may be
    *offered*: :func:`fits` asks this same question and ignores that answer, because whether a
    machine can hold a model is a fact about the machine and not about this minute.
    """
    if snapshot.memory_bytes <= 0:
        return UNREAD_MEMORY
    needed = memory_requirement(candidate, context_tokens=context_tokens, slots=slots)
    if needed > snapshot.memory_bytes * MEMORY_HEADROOM:
        return TOO_LARGE_MEMORY
    if snapshot.free_disk_bytes <= 0:
        return UNREAD_DISK
    if disk_shortfall(candidate, snapshot):
        return SHORT_DISK
    if snapshot.memory_pressure == _PRESSURE_TIGHT and candidate.tier != _LIGHTEST:
        return TIGHT_MEMORY
    return None


def fits(
    candidate: Candidate,
    snapshot: HardwareSnapshot,
    *,
    context_tokens: int = TRIAL_CONTEXT_TOKENS,
    slots: int = TRIAL_SLOTS,
) -> bool:
    """Whether this machine can hold the candidate at the window a trial would run at.

    Memory and disk are both required: a machine that will not report its memory (``0``) gets no
    memory-hungry offer rather than a guess, and free disk is checked because the download lands
    before anything can be started. The memory figure is :func:`memory_requirement`, so a small
    file at a window that needs a large cache is refused here rather than at the first long prompt
    (D05) — and a candidate whose geometry is unknown is weighed by the publisher's guidance alone.

    Pressure is deliberately not consulted: a machine busy with another app can still hold this
    model, and a saved choice is checked against the hardware it was made on.
    """
    return withheld(candidate, snapshot, context_tokens=context_tokens, slots=slots) in {
        None,
        TIGHT_MEMORY,
    }


def recommend(
    snapshot: HardwareSnapshot,
    *,
    limit: int = MAX_OFFERED,
    catalog: tuple[Candidate, ...] = CATALOG,
) -> CandidateList:
    """The candidates worth offering this machine, at most ``limit`` of them.

    An empty answer is a normal outcome, not an error: the app keeps working on the API alone and
    ``note`` says why in one sentence, without a stack trace or a demand to free disk. Memory that
    is tight right now narrows the offer to the lightweight model (:func:`withheld`); it never
    widens it, so a snapshot written before that field existed is offered what it was before.

    Every offer carries ``trial_peak``: what the model's weights, its cache at the trial window and
    the runtime's own overheads add up to, so the chooser shows the footprint it is recommending
    rather than a publisher's figure for a window nobody named (D05).
    """
    window = TRIAL_CONTEXT_TOKENS
    slots = TRIAL_SLOTS
    priced = (
        candidate.model_copy(
            update={"trial_peak": estimate_peak(candidate, context_tokens=window, slots=slots)}
        )
        for candidate in sorted(catalog, key=_order)
        if withheld(candidate, snapshot) is None
    )
    offered = tuple(priced)[:limit]
    return CandidateList(
        snapshot=snapshot,
        catalog_revision=CATALOG_REVISION,
        candidates=offered,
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
    if snapshot.free_disk_bytes <= 0:
        # ``0`` is the unreadable sentinel rather than a full disk, so the sentence must not
        # send the owner looking for space that may be there in plenty (§8.5's 安装卷剩余空间).
        return (
            "This system does not report the free space on the volume a model would land on, so no "
            "download is promised to fit it."
        )
    if snapshot.memory_pressure == _PRESSURE_TIGHT:
        return (
            "Memory is tight right now, so only the lightweight model is offered, and it does not "
            "fit this machine's free space."
        )
    return "No reviewed model fits the free space and memory this machine reports."
