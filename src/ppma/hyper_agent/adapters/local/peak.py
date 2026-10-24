"""The arithmetic behind a memory claim, kept in one place so no caller invents its own (#773 D05).

Two functions, both pure: :func:`estimate_peak` prices one candidate at one window and concurrency,
and :func:`memory_requirement` answers the only question a chooser asks — how much memory this
candidate has to be given. The second never returns less than the publisher's guidance for the
model, so adding arithmetic can only ever raise a requirement, never lower one: an estimate is not
evidence that a publisher was too cautious.

A candidate whose :class:`~ppma.hyper_agent.ports.local_peak.KvShape` is unknown gets no estimate
at all rather than one built on a guessed geometry, and ``memory_requirement`` then answers with the
publisher's figure alone. That is the same rule the catalog's media declaration follows: "not known"
is a state the code has to carry, never a zero.
"""

from __future__ import annotations

from ppma.hyper_agent.ports.local_install import Candidate
from ppma.hyper_agent.ports.local_peak import (
    RUNTIME_SCRATCH_BYTES,
    SLOT_SCRATCH_BYTES,
    TRIAL_CONTEXT_TOKENS,
    TRIAL_SLOTS,
    PeakEstimate,
)


def estimate_peak(
    candidate: Candidate,
    *,
    context_tokens: int = TRIAL_CONTEXT_TOKENS,
    slots: int = TRIAL_SLOTS,
) -> PeakEstimate | None:
    """This candidate's worst case at that window and concurrency, or ``None`` when unknown.

    ``None`` means the catalog does not carry the model's attention geometry, so there is nothing
    honest to compute with. The weights term is the pinned file's own size, which is the one figure
    a download size is allowed to stand for (D05).
    """
    shape = candidate.kv
    if shape is None:
        return None
    weights = candidate.download_bytes
    cache = shape.bytes_per_token() * context_tokens * slots
    runtime = RUNTIME_SCRATCH_BYTES
    slot = SLOT_SCRATCH_BYTES * slots
    return PeakEstimate(
        context_tokens=context_tokens,
        slots=slots,
        weights_bytes=weights,
        kv_bytes=cache,
        runtime_bytes=runtime,
        slot_bytes=slot,
        total_bytes=weights + cache + runtime + slot,
    )


def memory_requirement(
    candidate: Candidate,
    *,
    context_tokens: int = TRIAL_CONTEXT_TOKENS,
    slots: int = TRIAL_SLOTS,
) -> int:
    """The bytes this candidate must be given: the larger of two claims, never the smaller.

    The publisher's guidance is a claim at a window it does not name; the estimate is a claim at the
    window this build chose. Taking the larger means a requirement can only grow as the arithmetic
    learns more, so a machine that was refused yesterday is not offered the same load today because
    a formula was added (D05).
    """
    estimate = estimate_peak(candidate, context_tokens=context_tokens, slots=slots)
    if estimate is None:
        return candidate.memory_bytes
    return max(candidate.memory_bytes, estimate.total_bytes)
