"""State layout: the keys and record shapes of authoritative state (Phase 2 plan, decision 4).

One module owns the layout so that Deliberation (which proposes ``Delta``s), commit (which
writes them) and the read views (which render them as contract models) cannot drift apart.
Builders return ``Delta``s; parsers turn stored values back into contract models. Record
timestamps come from ``StateRecord.updated_at``; the one stored exception is a dispatch's
``created_at``, which must survive rewrites.
"""

from collections.abc import Mapping
from typing import Any, Literal

from ppma.core.decisions import BasisRef, DecisionKind, Delta
from ppma_contracts.dispatches import DispatchStatus
from ppma_contracts.explain import BasisItem
from ppma_contracts.memory import StatementOrigin

SYSTEM_SPACE = "_ppma"
"""Reserved space for global records (app manifests)."""


# ------------------------------------------------------------------ keys
def manifest_key(app: str) -> str:
    """``apps/<app>/manifest`` in ``SYSTEM_SPACE``."""
    return f"apps/{app}/manifest"


INBOUND_HOLD_PREFIX = "inbound/held/"

StoredOrigin = Literal["user", "app", "inferred"]
"""A statement's stored origin: the wire ``StatementOrigin`` plus ``app``, an app's own
authoritative record (PPMA#87). The public view shows ``app`` as ``inferred`` (contract v0.2.0);
the demo ledger keeps it."""
"""Prefix, in ``SYSTEM_SPACE``, of accepted inbound messages staged before they are recorded."""


def inbound_hold_key(space: str, message_id: str) -> str:
    """``inbound/held/<space>/<message id>`` in ``SYSTEM_SPACE``."""
    return f"{INBOUND_HOLD_PREFIX}{space}/{message_id}"


def memory_prefix(view: str) -> str:
    """Prefix of every record of one memory view."""
    return f"memory/{view}/"


def statement_key(view: str, statement_id: str) -> str:
    """``memory/<view>/statements/<id>``."""
    return f"{memory_prefix(view)}statements/{statement_id}"


def view_meta_key(view: str) -> str:
    """``memory/<view>/meta``: rewritten on every change to the view; its version is the view's."""
    return f"{memory_prefix(view)}meta"


def dispatch_key(dispatch_id: str) -> str:
    """``dispatches/<dispatch_id>``."""
    return f"dispatches/{dispatch_id}"


def decision_key(decision_id: str) -> str:
    """``decisions/<decision_id>``: what ``explain`` returns."""
    return f"decisions/{decision_id}"


def policy_key(app: str, tool: str) -> str:
    """``policy/<app>/<tool>``: PPMA's mirror of an app's execution-policy entry."""
    return f"policy/{app}/{tool}"


def label_key(command_id: str) -> str:
    """``calibration/labels/<command_id>``: a command's outcome, used as a calibration label."""
    return f"calibration/labels/{command_id}"


def view_of(key: str) -> str | None:
    """The memory view a key belongs to, or None for non-memory keys."""
    parts = key.split("/")
    if (
        len(parts) < 3
        or parts[0] != "memory"
        or not (parts[2] == "meta" or (parts[2] == "statements" and len(parts) == 4))
    ):
        return None
    view, _, _ = key.removeprefix("memory/").partition("/")
    return view or None


# ------------------------------------------------------------------ builders
def statement_delta(
    view: str,
    statement_id: str,
    *,
    text: str,
    origin: StoredOrigin,
    confidence: float,
    editable: bool = True,
) -> Delta:
    """Add or replace one statement in a memory view."""
    value = {
        "text": text,
        "origin": origin,
        "confidence": confidence,
        "editable": editable,
    }
    return Delta(key=statement_key(view, statement_id), value=value)


def view_meta_delta(view: str, *, title: str | None = None) -> Delta:
    """Touch a view's meta record (commit adds one for every view a decision changes)."""
    return Delta(key=view_meta_key(view), value={"title": title})


def dispatch_delta(
    dispatch_id: str,
    *,
    title: str,
    status: DispatchStatus,
    decision_id: str,
    requested_by: str,
    correlation_id: str | None = None,
    progress: float | None = None,
    summary: str | None = None,
    created_at: str | None = None,
) -> Delta:
    """Create or update a dispatch record. ``created_at`` is an ISO-8601 UTC string."""
    value = {
        "title": title,
        "status": status.value,
        "decision_id": decision_id,
        "requested_by": requested_by,
        "correlation_id": correlation_id,
        "progress": progress,
        "summary": summary,
        "created_at": created_at,
    }
    return Delta(key=dispatch_key(dispatch_id), value=value)


def decision_delta(
    decision_id: str,
    *,
    kind: DecisionKind,
    rationale: str,
    basis: tuple[BasisRef, ...],
    trigger: str,
) -> Delta:
    """The decision record behind ``explain`` (invariant 9)."""
    value = {
        "kind": kind.value,
        "rationale": rationale,
        "basis": [{"kind": b.kind, "ref": b.ref, "note": b.note} for b in basis],
        "trigger": trigger,
    }
    return Delta(key=decision_key(decision_id), value=value)


def label_delta(command_id: str, *, status: str, path: str, outcome_id: str) -> Delta:
    """Record a ``command.outcome`` as a calibration label."""
    value = {"status": status, "path": path, "outcome_id": outcome_id}
    return Delta(key=label_key(command_id), value=value)


# ------------------------------------------------------------------ parsers
def public_origin(stored: str) -> StatementOrigin:
    """The wire origin of a stored statement: ``app`` reads as ``inferred`` (contract v0.2.0)."""
    return StatementOrigin.INFERRED if stored == "app" else StatementOrigin(stored)


def basis_items(value: Mapping[str, Any]) -> list[BasisItem]:
    """The ``basis`` of a stored decision record as contract ``BasisItem``s."""
    return [BasisItem.model_validate(item) for item in value.get("basis", [])]
