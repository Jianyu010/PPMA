"""Core-defined state keys for mission records (handoff doc §11).

Every key is built here and every dynamic segment is percent-encoded, so no two modules can
assemble a subtly different key for the same record and a ``list(prefix=...)`` scan can never
be confused by a separator inside a work URI or a task-scoped message id. The record names are
the ones the handoff document fixes; they are internal state keys, not a public API.
"""

from __future__ import annotations

from urllib.parse import quote, unquote

__all__ = [
    "INPUTS_PREFIX",
    "INPUT_ATTEMPTS_PREFIX",
    "MISSION_PREFIX",
    "UNKNOWN_RESOURCE",
    "attempt_key",
    "binding_key",
    "control_key",
    "decision_request_key",
    "delivery_key",
    "input_attempt_key",
    "input_key",
    "input_key_of",
    "input_task_of",
    "inputs_prefix",
    "is_mission_key",
    "lock_key",
    "locks_conflict",
    "outbox_key",
    "quota_key",
    "receipt_key",
    "route_key",
    "scan_key",
    "scope_key",
    "task_key",
]

MISSION_PREFIX = "mission_"
"""All mission records share this prefix, so one scan can find them and none collide."""

TASKS_PREFIX = f"{MISSION_PREFIX}tasks/"
SCOPES_PREFIX = f"{MISSION_PREFIX}scopes/"
ROUTES_PREFIX = f"{MISSION_PREFIX}routes/"
ATTEMPTS_PREFIX = f"{MISSION_PREFIX}attempts/"
INPUTS_PREFIX = f"{MISSION_PREFIX}inputs/"
INPUT_ATTEMPTS_PREFIX = f"{MISSION_PREFIX}input_attempts/"
CONTROLS_PREFIX = f"{MISSION_PREFIX}controls/"
OUTBOX_PREFIX = f"{MISSION_PREFIX}outbox/"
RECEIPTS_PREFIX = f"{MISSION_PREFIX}receipts/"
DECISION_REQUESTS_PREFIX = f"{MISSION_PREFIX}decision_requests/"
LOCKS_PREFIX = f"{MISSION_PREFIX}resource_locks/"
SCANS_PREFIX = f"{MISSION_PREFIX}scans/"
QUOTA_PREFIX = f"{MISSION_PREFIX}quota/"

UNKNOWN_RESOURCE = "unknown-resource"
"""The canonical key of the space-wide lock taken when a resource cannot be canonicalized."""


def _segment(value: str) -> str:
    """Percent-encode one dynamic key segment so it can never contain a separator."""
    if not value:
        raise ValueError("mission key segments must not be empty")
    return quote(value, safe="")


def is_mission_key(key: str) -> bool:
    """Whether a state key belongs to a mission record."""
    return key.startswith(MISSION_PREFIX)


def task_key(task_id: str) -> str:
    """The continuing task record (work identity, revisions, lifecycle, refs)."""
    return f"{TASKS_PREFIX}{_segment(task_id)}"


def scope_key(scope_id: str) -> str:
    """One granted scope: allowed matcher, exceptions, expiry, historical access, quota."""
    return f"{SCOPES_PREFIX}{_segment(scope_id)}"


def route_key(route_id: str) -> str:
    """One committed route: matcher, revision, state and start boundary."""
    return f"{ROUTES_PREFIX}{_segment(route_id)}"


def attempt_key(attempt_id: str) -> str:
    """One recorded execution attempt, including fenced old epochs kept for reconciliation."""
    return f"{ATTEMPTS_PREFIX}{_segment(attempt_id)}"


def control_key(control_id: str) -> str:
    """One committed control: its operation, target pair, fenced epoch and stop deadline."""
    return f"{CONTROLS_PREFIX}{_segment(control_id)}"


def outbox_key(message_id: str) -> str:
    """One durable send intent; the outbox rows are what a restart resumes."""
    return f"{OUTBOX_PREFIX}{_segment(message_id)}"


def decision_request_key(request_id: str) -> str:
    """One durable decision request and its dependency progress."""
    return f"{DECISION_REQUESTS_PREFIX}{_segment(request_id)}"


def scan_key(route_id: str) -> str:
    """The per-route scan cursor, unregistered backlog and installation progress."""
    return f"{SCANS_PREFIX}{_segment(route_id)}"


def quota_key(task_id: str) -> str:
    """The task-wide data-delivery budget, shared by every route the task installs."""
    return f"{QUOTA_PREFIX}{_segment(task_id)}"


def receipt_key(sender_key: str, message_id: str) -> str:
    """The first result computed for ``message_id`` in the sender's own namespace (§12.1).

    Reads and writes go through this key so one sender can never observe or overwrite another
    sender's receipt for a colliding message id.
    """
    return f"{RECEIPTS_PREFIX}{_segment(sender_key)}/{_segment(message_id)}"


def input_key(event_id: str, input_kind: str) -> str:
    """The stable logical input identity inside a task: ``(task_id, event_id, input_kind)``.

    ``task_id`` is the record's path segment, so the key itself holds the other two. Overlapping
    routes and repeated scan/live reads converge on this one key (ADR-0044 §6.3).
    """
    return f"{_segment(event_id)}:{_segment(input_kind)}"


def inputs_prefix(task_id: str) -> str:
    """The prefix that lists exactly one task's inputs."""
    return f"{INPUTS_PREFIX}{_segment(task_id)}/"


def input_record_key(task_id: str, event_id: str, input_kind: str) -> str:
    """The full record key of one task input."""
    return f"{inputs_prefix(task_id)}{input_key(event_id, input_kind)}"


def parse_input_key(input_key_value: str) -> tuple[str, str]:
    """The ``(event_id, input_kind)`` a composed input key encodes, refusing anything else.

    :func:`input_key` percent-encodes each part and joins them with a literal colon, and the
    encoding escapes a colon inside a part, so a composed key holds exactly one. A value without
    that shape is not an input identity: a bare event id, or a whole value re-quoted as one piece,
    composes a logical record key that never exists, and a settlement would then silently no-op
    (§321). Refusing at the model boundary keeps that a loud error instead.

    The shape alone is not enough: a part that is not itself encoded (``"a b"``, ``"input%2D4"``)
    has the shape and still composes a different logical key, and a raw ``/`` would add a path
    segment to a state key. The value is therefore decoded and re-composed, and only what
    :func:`input_key` would produce is accepted.
    """
    parts = input_key_value.split(":")
    if len(parts) != 2 or not all(parts):
        raise ValueError(
            f"an input key is '<event>:<kind>', not {input_key_value!r}; "
            "compose it with input_key()"
        )
    event_id, input_kind = unquote(parts[0]), unquote(parts[1])
    if input_key(event_id, input_kind) != input_key_value:
        raise ValueError(
            f"{input_key_value!r} is not a composed input key; "
            f"input_key({event_id!r}, {input_kind!r}) is"
        )
    return event_id, input_kind


def input_record_key_of(task_id: str, input_key_value: str) -> str:
    """The logical input an assignment names, from its composed ``input_key`` value.

    ``MissionInputAttempt.input_key`` already holds what :func:`input_key` returns — each part
    encoded, joined by a literal colon, an invariant the model enforces — so it is appended as it
    stands. Encoding it again would double-escape it and address a record that never exists
    (§11 ``mission_inputs``, §321).
    """
    return f"{inputs_prefix(task_id)}{input_key_value}"


def input_key_of(record_key: str) -> str:
    """The ``event_id:input_kind`` part of an input record key."""
    return record_key.rsplit("/", 1)[1]


def input_task_of(record_key: str) -> str:
    """The encoded task segment of an input record key."""
    return record_key[len(INPUTS_PREFIX) :].split("/", 1)[0]


def binding_key(owner_epoch: int, dispatch_id: str, attempt_id: str) -> str:
    """One assignment of an input to a specific execution (§11 ``mission_input_attempts``).

    A new binding gets a new key, so a late acknowledgement for an old attempt can never clear
    or overwrite the current assignment's progress.
    """
    return f"e{owner_epoch}:{_segment(dispatch_id)}:{_segment(attempt_id)}"


def input_attempt_key(input_key_value: str, binding: str) -> str:
    """One input's progress under one execution assignment."""
    return f"{INPUT_ATTEMPTS_PREFIX}{_segment(input_key_value)}/{_segment(binding)}"


def lock_key(canonical_resource: str) -> str:
    """The canonical resource lock; ``UNKNOWN_RESOURCE`` conflicts with every other lock."""
    return f"{LOCKS_PREFIX}{_segment(canonical_resource)}"


def locks_conflict(one: str, other: str) -> bool:
    """Whether two canonical resource locks must not be held by different active tasks.

    An unknown or non-canonical resource takes the space-wide lock, which conflicts with every
    active task — including another unknown one (handoff doc §13.3).
    """
    return one == other or UNKNOWN_RESOURCE in (one, other)


def delivery_key(task_id: str, event_id: str, kind: str) -> str:
    """The stable delivery key ``(task_id, event_id, input_kind)`` used for deduplication.

    Retries reuse it; rebinding an input to a new attempt keeps it and allocates a new send
    message id instead (handoff doc §15).
    """
    return f"{_segment(task_id)}|{input_key(event_id, kind)}"
