"""Deterministic scope-subset checks for mission routes (handoff doc §10.1).

A grant is a matcher ``G = grant_match - grant_except``; a requested route is
``R = route_match - route_except``. A route may be installed only when ``R ⊆ G`` is *proved*.
There are exactly three outcomes and they never merge (doc §10.1):

* :attr:`ScopeVerdict.IN_SCOPE` — proved ``R ⊆ G``; the caller may commit mechanically.
* :attr:`ScopeVerdict.OUT_OF_SCOPE` — a concrete in-``R`` point is provably outside ``G``; the
  caller records a durable re-authorization request instead of installing anything.
* :attr:`ScopeVerdict.UNSUPPORTED` — the checker cannot give a reliable answer (the finite
  abstraction is too large, or a limit is unknown); the caller refuses explicitly. It is never
  optimistic.

The expression language is finite and decidable (ADR-0044 §6.5): a clause is an AND of exact
``app``/``event_type``/``group``/``work_uri``/``resource_id``/``resource_version`` values plus a
multi-value ``labels`` contains; clauses OR together and ``except`` subtracts.

The check is exact rather than sampled. Each identity field ranges over the values mentioned
anywhere in the four clause sets plus one "absent or unmentioned" symbol; every clause only ever
tests equality against a mentioned value, so all events collapsed into that symbol behave
identically. The label field ranges over all subsets of :class:`Sensitivity`. Enumerating the
requested clauses' cells over that finite abstraction is therefore a faithful, complete decision
procedure for ``R ⊆ G``, and every point is a witness a reviewer can read.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from itertools import combinations, product

from ppma.common.mission_protocol import MatchClause, MissionMatcher, RouteRequestPayload
from ppma_contracts.flow import Sensitivity

__all__ = [
    "FIELD_NAMES",
    "OTHER",
    "GrantLimits",
    "MatchPoint",
    "ScopeDecision",
    "ScopeVerdict",
    "check_matcher_subset",
    "check_route_limits",
]

FIELD_NAMES: tuple[str, ...] = (
    "app",
    "event_type",
    "group",
    "work_uri",
    "resource_id",
    "resource_version",
)
"""The single-value identity fields of a :class:`MatchClause`, in report order."""

OTHER = "\x00other"
"""One abstract value standing for "absent, or a value no clause mentions" (doc §10.1)."""

MAX_POINTS = 100_000
"""Above this many abstract points the checker refuses instead of guessing (UNSUPPORTED)."""

_LABEL_VALUES: tuple[Sensitivity, ...] = tuple(Sensitivity)


class ScopeVerdict(StrEnum):
    """The three, mutually exclusive results of a scope check (doc §10.1)."""

    IN_SCOPE = "in_scope"
    OUT_OF_SCOPE = "out_of_scope"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True)
class MatchPoint:
    """One abstract event: a value per identity field plus a set of sensitivity labels."""

    fields: tuple[tuple[str, str], ...]
    labels: frozenset[Sensitivity]

    def value(self, name: str) -> str:
        """The abstract value of identity field ``name`` on this point."""
        for key, value in self.fields:
            if key == name:
                return value
        raise KeyError(name)

    def describe(self) -> str:
        """A stable, human-readable form used in refusal reasons and decision requests."""
        shown = ", ".join(
            f"{name}={value if value != OTHER else '<other>'}" for name, value in self.fields
        )
        labels = ", ".join(sorted(label.value for label in self.labels)) or "<none>"
        return f"{{{shown}; labels=[{labels}]}}"


@dataclass(frozen=True)
class ScopeDecision:
    """A scope verdict with the reason and, for OUT_OF_SCOPE, the concrete witness."""

    verdict: ScopeVerdict
    reason: str
    witness: MatchPoint | None = None

    @property
    def in_scope(self) -> bool:
        """True only for a proved subset."""
        return self.verdict is ScopeVerdict.IN_SCOPE

    @property
    def exceeds_grant(self) -> bool:
        """True only for a provable excess; UNSUPPORTED is deliberately not this."""
        return self.verdict is ScopeVerdict.OUT_OF_SCOPE


@dataclass(frozen=True)
class GrantLimits:
    """The non-matcher half of a grant: expiry, historical access and task quota (doc §11)."""

    expiry: datetime | None = None
    history_permitted: bool | None = None
    history_start_sequence: int | None = None
    history_end_sequence: int | None = None
    task_quota_per_hour: int | None = None


def _clause_values(clause: MatchClause) -> tuple[tuple[str, str], ...]:
    """The identity fields a clause pins, in :data:`FIELD_NAMES` order."""
    pinned = []
    for name in FIELD_NAMES:
        value = getattr(clause, name)
        if value is not None:
            pinned.append((name, value))
    return tuple(pinned)


def _domains(clauses: Iterable[MatchClause]) -> dict[str, tuple[str, ...]]:
    """The abstract value domain of each identity field across ``clauses``."""
    mentioned: dict[str, set[str]] = {name: set() for name in FIELD_NAMES}
    for clause in clauses:
        for name, value in _clause_values(clause):
            mentioned[name].add(value)
    return {
        name: (*sorted(mentioned[name]), OTHER) if mentioned[name] else (OTHER,)
        for name in FIELD_NAMES
    }


def _clause_matches(clause: MatchClause, point: MatchPoint) -> bool:
    """Whether ``point`` is inside the clause's cell: every pinned field equal, all labels held."""
    for name, value in _clause_values(clause):
        if point.value(name) != value:
            return False
    return set(clause.labels) <= point.labels


def _matches_any(clauses: Sequence[MatchClause], point: MatchPoint) -> bool:
    """Whether ``point`` matches at least one clause of the OR-list."""
    return any(_clause_matches(clause, point) for clause in clauses)


def _label_options(clause: MatchClause) -> tuple[frozenset[Sensitivity], ...]:
    """The abstract label sets a point may have while still being inside ``clause``."""
    pinned = set(clause.labels)
    free = [label for label in _LABEL_VALUES if label not in pinned]
    options = [
        frozenset(pinned | set(chosen))
        for size in range(len(free) + 1)
        for chosen in combinations(free, size)
    ]
    return tuple(options)


def _cube_size(clause: MatchClause, domains: dict[str, tuple[str, ...]]) -> int:
    """How many abstract points one clause's cell holds, *without* building them.

    The count is the product of the domains of the fields the clause leaves free, times the
    number of label subsets it admits. Multiplying a handful of integers has to happen *before*
    :data:`MAX_POINTS` can be enforced; materialising the points first (the previous shape) let a
    hostile matcher allocate gigabytes before the cap was ever compared.
    """
    free = [name for name in FIELD_NAMES if getattr(clause, name) is None]
    cells = 1
    for name in free:
        cells *= len(domains[name])
    return cells * len(_label_options(clause))


def _points(clause: MatchClause, domains: dict[str, tuple[str, ...]]) -> Iterator[MatchPoint]:
    """Every abstract point inside one clause's cell (identity fields times labels), lazily."""
    free = [name for name in FIELD_NAMES if getattr(clause, name) is None]
    pinned = dict(_clause_values(clause))
    options = _label_options(clause)
    for values in product(*(domains[name] for name in free)):
        merged = {**pinned, **dict(zip(free, values, strict=True))}
        fields = tuple((name, merged[name]) for name in FIELD_NAMES)
        for labels in options:
            yield MatchPoint(fields=fields, labels=labels)


def check_matcher_subset(
    grant: MissionMatcher,
    requested: MissionMatcher,
    *,
    max_points: int = MAX_POINTS,
) -> ScopeDecision:
    """Prove ``requested ⊆ grant`` exactly, or refuse (doc §10.1).

    Returns IN_SCOPE when every point the requested matcher admits is inside the grant, for both
    the grant's own clauses and the objects it excepts. Enumerates hosts across clauses including
    an "absent or unmentioned value" cell, so an under-specified route is refused rather than
    optimistically allowed.
    """
    all_clauses = (*grant.clauses, *grant.except_, *requested.clauses, *requested.except_)
    domains = _domains(all_clauses)
    total = 0
    for clause in requested.clauses:
        total += _cube_size(clause, domains)
        if total > max_points:
            return ScopeDecision(
                ScopeVerdict.UNSUPPORTED,
                f"matcher is too broad to decide: {total} abstract points exceed the"
                f" {max_points} cap (refused before enumerating them)",
            )
    for clause in requested.clauses:
        for point in _points(clause, domains):
            if not _matches_any(requested.clauses, point):
                continue  # unreachable, but keeps the OR semantics honest
            if _matches_any(requested.except_, point):
                continue
            if _matches_any(grant.clauses, point) and not _matches_any(grant.except_, point):
                continue
            return ScopeDecision(
                ScopeVerdict.OUT_OF_SCOPE,
                f"requested {_describe(clause)} admits {point.describe()}, which the grant"
                " matcher does not cover",
                witness=point,
            )
    return ScopeDecision(
        ScopeVerdict.IN_SCOPE,
        f"every point of the requested matcher ({total} abstract points,"
        f" {len(requested.clauses)} clause(s)) is covered by the grant",
    )


def _describe(clause: MatchClause) -> str:
    """A stable rendering of one clause for reasons and logs."""
    parts = [f"{name}={value}" for name, value in _clause_values(clause)]
    if clause.labels:
        parts.append("labels⊇[" + ",".join(sorted(label.value for label in clause.labels)) + "]")
    return "{" + ", ".join(parts) + "}"


def check_route_limits(
    grant: GrantLimits,
    requested: RouteRequestPayload,
) -> ScopeDecision:
    """Check expiry, historical access and quota separately from the matcher (doc §10.1, §14.1).

    These dimensions cannot widen a grant either, so each is compared against the grant's own
    stated bound. A limit the grant does not state is unbounded for the route (the task default
    still applies); a limit the grant states but the checker cannot size (an unknown historical
    permit) is UNSUPPORTED, never an optimistic pass.
    """
    if (
        requested.requested_expiry is not None
        and grant.expiry is not None
        and requested.requested_expiry > grant.expiry
    ):
        return ScopeDecision(
            ScopeVerdict.OUT_OF_SCOPE,
            f"requested expiry {requested.requested_expiry.isoformat()} is later than the"
            f" grant's {grant.expiry.isoformat()}",
        )

    if requested.backfill_start_sequence is not None or requested.backfill_end_sequence is not None:
        if grant.history_permitted is None:
            return ScopeDecision(
                ScopeVerdict.UNSUPPORTED,
                "the request asks for bounded backfill but the grant's historical permit is"
                " unknown",
            )
        if not grant.history_permitted:
            return ScopeDecision(
                ScopeVerdict.OUT_OF_SCOPE,
                "the request asks for bounded backfill but the grant carries no historical access",
            )
        start = requested.backfill_start_sequence
        end = requested.backfill_end_sequence
        if (
            start is not None
            and grant.history_start_sequence is not None
            and start < grant.history_start_sequence
        ) or (
            end is not None
            and grant.history_end_sequence is not None
            and end > grant.history_end_sequence
        ):
            return ScopeDecision(
                ScopeVerdict.OUT_OF_SCOPE,
                f"backfill window [{start}, {end}] reaches outside the grant's"
                f" [{grant.history_start_sequence}, {grant.history_end_sequence}]",
            )

    # The task-wide data quota is a per-task cap shared by every route (doc §15, §18); a route
    # request cannot raise it, and the delivery ledger enforces the effective minimum.
    return ScopeDecision(ScopeVerdict.IN_SCOPE, "expiry and historical access are within the grant")
