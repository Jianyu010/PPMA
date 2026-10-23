"""Which committed ledger events one installed route registers as mission input (ADR-0044 §6.3).

A route is a committed subscription: a :class:`MissionMatcher` over the facts of an event, whose
matched events become durable task input. This module is the pure half of that decision — the
facts one ledger message exposes and the predicate that answers "does this matcher match this
event" — so a registration pass needs no clock, no storage and no model to decide it, and the same
event over the same matcher always gives the same answer.

The matcher language is the one :class:`~ppma.common.mission_protocol.MissionMatcher` and
:class:`~ppma.common.mission_protocol.MatchClause` define, and nothing beyond it: a clause is an AND
of the fields it pins, ``clauses`` OR together, and ``except_`` is subtracted. A clause that names
no field is the universal clause; a matcher always names at least one clause (the model refuses an
empty ``clauses`` tuple outright, so there is no "match everything by accident" shape).

**Where the facts come from.** A committed ledger ``Message`` is an envelope plus an arbitrary,
per-app payload, so exactly one mapping is defined here and the registration pass never derives
its own:

* ``app`` is the producing app, ``source.app``.
* ``event_type`` is the message's ``type``.
* ``groups`` is how the event's own grouping fields render, in the ``name=value`` form a pattern
  uses (``repo=A``, ``sender_domain=shop.example``). :class:`MatchClause` pins "the existing
  grouping field", and the existing definition of that is
  :func:`ppma.core.filters.grouping_fields` — the same reading an intake filter groups an event by
  — so a route and a filter can never disagree about how one event is grouped. The field is plural
  on the fact side because one event carries several of them (its sender, list, labels, repo,
  kind); a clause matches when the one field it pins is among them.
* ``work_uri`` is the envelope's own ``resources``: the contract's home for "a reference to
  app-owned content instead of the bytes" (``docs/contract.md`` §3), first reference first. The
  payload entry of that name is read as a fallback, for an event whose schema declares the work
  under ``work_uri`` rather than as a resource reference.
* ``resource_id`` and ``resource_version`` are the top-level ``payload`` entries of that name when
  they hold a string. :class:`MatchClause` calls these "the event schema's" facts: the contract has
  no envelope field for them, so an event that wants a revision-scoped subscription declares them
  in its payload under these names. Nothing here guesses a mapping from an app's own field names
  (``pull``, ``sha``) — a guess would silently match, or silently stop matching, on a schema this
  code cannot see. A non-string value is not a matchable identity and is treated as absent rather
  than stringified, so a clause that pins one fails closed.
* ``labels`` has no source on the envelope: flow sensitivity is Core policy, not an app fact, so
  ``facts_of`` reports no labels and a clause that requires any can never match a raw ledger
  message. The mapping **fails closed** in every such case — a field the envelope does not carry
  matches no clause that names it. Ignoring the field instead would make a matcher broader than it
  was authorized to be, and over-delivery is the one direction that cannot be undone.

``kind`` is carried as a fact too because only a fact (``Kind.EVENT``) is registerable input: a
command is an intent addressed to an app, and handing one to a Mission as an observed event would
invent a fact. The predicate still answers purely from the clause fields, so ``kind`` is the
caller's gate, not a hidden clause field.

There is deliberately no I/O here: the batch bounds live in
:mod:`ppma.core.mission_control.inputs` and the reading/writing in
:mod:`ppma.core.facade.mission_inputs`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ppma.common.mission_protocol import MatchClause, MissionMatcher
from ppma.core.filters import grouping_fields
from ppma_contracts.envelope import Kind, Message
from ppma_contracts.flow import Sensitivity

__all__ = [
    "PAYLOAD_FIELDS",
    "EventFacts",
    "clause_matches",
    "excludes_on_labels",
    "facts_of",
    "matcher_matches",
    "requires_labels",
]

PAYLOAD_FIELDS: tuple[str, ...] = ("work_uri", "resource_id", "resource_version")
"""The matchable facts an event's own payload may carry, in the order they are read.

``work_uri`` is only the fallback for it: the envelope's ``resources`` is the primary source.
"""


def requires_labels(matcher: MissionMatcher) -> bool:
    """Whether EVERY clause of ``matcher`` pins labels, so nothing can ever satisfy it.

    Flow sensitivity is Core policy rather than an app fact (see the module docstring), so a clause
    that pins labels matches no ledger event. Clauses are alternatives — any one of them matching
    is enough — so one such clause does not make the route inert: the other clauses still fire.
    Only when every clause pins labels is there no way to match, and that is the case this helper
    reports, so an installer or a registration pass can say so out loud instead of leaving an
    authorized-but-inert route in place. Only ``clauses`` count: a matcher whose ``except_`` pins
    labels still fires, which is :func:`excludes_on_labels`'s problem — the two are different
    mistakes and one message for both would misreport one of them.
    """
    return all(clause.labels for clause in matcher.clauses)


def excludes_on_labels(matcher: MissionMatcher) -> bool:
    """Whether an exception of ``matcher`` pins labels, so it can never subtract anything.

    This is the opposite failure from :func:`requires_labels`: the route does fire, and because no
    ledger event carries flow labels its exception never applies, so it registers events it was
    authorized *not* to register. Over-delivery cannot be undone, so a caller must refuse to lean
    on such an exception rather than leave it looking protective.

    A caller reports this only for a matcher that can fire at all
    (:func:`requires_labels`): warning that a route registers too much is wrong for one that
    registers nothing.
    """
    return any(clause.labels for clause in matcher.except_)


@dataclass(frozen=True, slots=True)
class EventFacts:
    """What one committed ledger message can be matched on.

    The field names are :class:`MatchClause`'s own, so the predicate is a field-by-field
    comparison and no clause field is invented or silently dropped. ``groups`` is a set because
    one event groups many ways (see the module docstring); ``labels`` is empty for a raw ledger
    message and exists so a clause that requires labels is answered honestly — it matches nothing.
    ``kind`` is not a clause field: the caller gates on it, because only ``Kind.EVENT`` is a fact.
    """

    app: str
    event_type: str
    kind: Kind
    groups: frozenset[str] = frozenset()
    work_uri: str | None = None
    resource_id: str | None = None
    resource_version: str | None = None
    labels: frozenset[Sensitivity] = frozenset()


def _payload_str(payload: Mapping[str, Any], name: str) -> str | None:
    """The top-level ``name`` entry of an event payload, when it is a non-empty string."""
    value = payload.get(name)
    if isinstance(value, str) and value:
        return value
    return None


def facts_of(message: Message) -> EventFacts:
    """The facts one committed ledger ``Message`` exposes to a route matcher.

    This is the single mapping the registration pass uses (§6.3); a field the message does not
    carry stays absent so a clause that names it matches nothing.
    """
    return EventFacts(
        app=message.source.app,
        event_type=message.type,
        kind=message.kind,
        groups=frozenset(f"{name}={value}" for name, value in grouping_fields(message.payload)),
        work_uri=_work_uri(message),
        resource_id=_payload_str(message.payload, "resource_id"),
        resource_version=_payload_str(message.payload, "resource_version"),
    )


def _work_uri(message: Message) -> str | None:
    """The work this event is about: its first resource reference, else a payload entry.

    ``Message.resources`` is the contract's own field for "app-owned content this message refers
    to", so it is read first; the payload fallback keeps an event that declares the work inside
    its schema matchable too.
    """
    if message.resources:
        # ``ResourceRef.uri`` is a non-empty string by contract, so the first reference is the
        # answer; there is no "present but empty" case to skip past.
        return message.resources[0].uri
    return _payload_str(message.payload, "work_uri")


def clause_matches(clause: MatchClause, facts: EventFacts) -> bool:
    """Whether ``facts`` is inside one clause: every pinned field equal, all labels present.

    A field the clause does not pin constrains nothing; a field the clause pins but the event does
    not carry is a mismatch, never a pass.
    """
    if clause.app is not None and clause.app != facts.app:
        return False
    if clause.event_type is not None and clause.event_type != facts.event_type:
        return False
    if clause.group is not None and clause.group not in facts.groups:
        return False
    if clause.work_uri is not None and clause.work_uri != facts.work_uri:
        return False
    if clause.resource_id is not None and clause.resource_id != facts.resource_id:
        return False
    if clause.resource_version is not None and clause.resource_version != facts.resource_version:
        return False
    return set(clause.labels) <= facts.labels


def matcher_matches(matcher: MissionMatcher, facts: EventFacts) -> bool:
    """Whether a committed route's matcher matches one event (clauses OR, ``except_`` subtracted).

    The subtraction happens after the OR, exactly as ADR-0044 §6.3 states: an event matched by a
    clause and also matched by an exception is not registered.
    """
    if not any(clause_matches(clause, facts) for clause in matcher.clauses):
        return False
    return not any(clause_matches(clause, facts) for clause in matcher.except_)
