"""Typed routing and dependency refs for decision requests (handoff doc §16).

A decision request is durable, so its ``requires_commits`` entries cannot be opaque strings: Core
must be able to say *which* Core-owned source a string names and *whether* that source actually
satisfies the request. This module holds that logic and nothing else — no storage, no clock, no
randomness — so every routing question is decidable from explicit evidence alone.

Three Core-owned reference kinds exist: ``ledger:<seq>`` (an ingested ledger position),
``decision:<id>`` (an answered decision request) and ``entry:<id>`` (an entry that was both ingested
and is visible to review). None of the weaker signals counts: a hold, an unresolved reference, a
merely recorded decision request and a failed ingestion never satisfy a dependency, and a
cross-space reference can never resolve here at all.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ppma.core.mission_control.models import (
    CommitRefKind,
    DecisionStatus,
    DependencyState,
    MissionDependency,
)

__all__ = [
    "REF_SCHEMES",
    "CommitRef",
    "RefEvidence",
    "RequestProgress",
    "dependency_state",
    "is_commit_ref",
    "parse_commit_ref",
    "progress",
]

REF_SCHEMES: tuple[str, ...] = ("ledger", "decision", "entry")
"""The reference schemes Core owns; anything else is a routing error, not an unknown fact."""


@dataclass(frozen=True, slots=True)
class CommitRef:
    """One parsed ``requires_commits`` string: a scheme Core owns plus its opaque value."""

    kind: CommitRefKind
    value: str

    def render(self) -> str:
        """The canonical ``<scheme>:<value>`` form; the inverse of :func:`parse_commit_ref`."""
        return f"{self.kind.value}:{self.value}"


def parse_commit_ref(raw: str) -> CommitRef:
    """Parse a ``<scheme>:<value>`` reference, raising :class:`ValueError` when it is malformed.

    Splitting happens on the *first* colon, so a value may itself contain colons. A ``ledger:``
    value must be a positive decimal integer: ``0``, a sign, a space or a non-digit is rejected
    rather than silently coerced, because a bad sequence number would otherwise read as a real
    ledger position (§16, case I02).
    """
    scheme, separator, value = raw.partition(":")
    if not separator:
        raise ValueError(f"malformed commit ref {raw!r}: expected '<scheme>:<value>'")
    if scheme not in REF_SCHEMES:
        raise ValueError(f"unknown commit ref scheme {scheme!r} in {raw!r}")
    if not value:
        raise ValueError(f"malformed commit ref {raw!r}: empty value")
    kind = CommitRefKind(scheme)
    if kind is CommitRefKind.LEDGER and not _is_positive_decimal(value):
        raise ValueError(f"malformed ledger commit ref {raw!r}: expected a positive integer")
    return CommitRef(kind=kind, value=value)


def is_commit_ref(raw: str) -> bool:
    """Whether :func:`parse_commit_ref` accepts ``raw``; never raises."""
    try:
        parse_commit_ref(raw)
    except ValueError:
        return False
    return True


def _is_positive_decimal(value: str) -> bool:
    """Whether ``value`` is an ASCII decimal whose integer value is positive."""
    return value.isascii() and value.isdecimal() and int(value) > 0


@dataclass(frozen=True, slots=True)
class RefEvidence:
    """What Core actually found for one reference; every field is an observed fact.

    The flags are deliberately separate rather than one status enum: a reference can be found and
    still held, ingested yet invisible to review, or translated from another space entirely, and
    each of those distinctions changes whether a dependency is satisfied.
    """

    found: bool
    same_space: bool = True
    resolved: bool = False
    ingested: bool = False
    review_visible: bool = False
    held: bool = False
    failed: bool = False


@dataclass(frozen=True, slots=True)
class RequestProgress:
    """A decision request's readiness: the refs Core sorted into four disjoint buckets."""

    ready: bool
    satisfied: tuple[str, ...]
    pending: tuple[str, ...]
    failed: tuple[str, ...]
    unavailable: tuple[str, ...]

    def status(self) -> DecisionStatus:
        """The request's status: ``READY`` only when no dependency is left outstanding.

        ``DecisionStatus`` has no ``PENDING`` member: a request that is neither ready nor provably
        blocked is still merely ``RECORDED``, which is exactly the durable state it was written in
        (§16). Pending dependencies therefore read as ``RECORDED``, never as ``READY``.
        """
        if self.failed or self.unavailable:
            return DecisionStatus.BLOCKED
        if self.pending:
            return DecisionStatus.RECORDED
        return DecisionStatus.READY


def dependency_state(evidence: RefEvidence, *, kind: CommitRefKind) -> DependencyState:
    """Whether one reference's evidence satisfies a dependency of ``kind`` (§16).

    The order matters and is part of the contract: a failure outranks everything, a cross-space
    reference can never resolve, a hold never satisfies, and a reference that is simply not found
    yet stays pending because it may still arrive. Only then does the kind decide what "found"
    means: an ingested ledger position is enough, a decision needs an answer rather than a record,
    and an entry needs both ingestion and review visibility.
    """
    if evidence.failed:
        return DependencyState.FAILED
    if not evidence.same_space:
        return DependencyState.UNAVAILABLE
    if evidence.held:
        return DependencyState.PENDING
    if not evidence.found:
        return DependencyState.PENDING
    if kind is CommitRefKind.LEDGER:
        return DependencyState.SATISFIED
    if kind is CommitRefKind.DECISION:
        return DependencyState.SATISFIED if evidence.resolved else DependencyState.PENDING
    if evidence.ingested and evidence.review_visible:
        return DependencyState.SATISFIED
    return DependencyState.PENDING


def progress(dependencies: Sequence[MissionDependency]) -> RequestProgress:
    """Sort a request's dependencies into readiness buckets, preserving their input order.

    Each dependency carries both its ref and its already-computed state, so this is a pure
    partition. ``ready`` is true only when there is nothing outstanding — including the empty case,
    where a request with no dependencies is ready by construction.
    """
    satisfied: list[str] = []
    pending: list[str] = []
    failed: list[str] = []
    unavailable: list[str] = []
    buckets = {
        DependencyState.SATISFIED: satisfied,
        DependencyState.PENDING: pending,
        DependencyState.FAILED: failed,
        DependencyState.UNAVAILABLE: unavailable,
    }
    for dependency in dependencies:
        buckets[dependency.state].append(dependency.ref)
    return RequestProgress(
        ready=not pending and not failed and not unavailable,
        satisfied=tuple(satisfied),
        pending=tuple(pending),
        failed=tuple(failed),
        unavailable=tuple(unavailable),
    )
