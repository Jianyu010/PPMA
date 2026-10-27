"""State layout: the keys and record shapes of authoritative state (Phase 2 plan, decision 4).

One module owns the layout so that the Core's handlers (which propose ``Delta``s), commit (which
writes them) and the read views (which render them as contract models) cannot drift apart.
Builders return ``Delta``s; parsers turn stored values back into contract models. Record
timestamps come from ``StateRecord.updated_at``; the one stored exception is a dispatch's
``created_at``, which must survive rewrites.
"""

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from ppma.core.decisions import BasisRef, DecisionKind, Delta, DispatchRequest
from ppma.core.mission_control.watch import WatchSpec
from ppma.core.surface.entry import UNKNOWN_SOURCE, EventSource
from ppma.core.workers.keys import is_work_key
from ppma.hyper_agent.ports.harness import Budget, ContextItem
from ppma_contracts.dispatches import DispatchStatus
from ppma_contracts.explain import BasisItem
from ppma_contracts.memory import StatementOrigin

SYSTEM_SPACE = "_ppma"
"""Reserved space for global records (app manifests)."""

IMPORTER_APP = "files"
"""The source app id of the PPMA app's importer (``api.imports``, #354)."""

OWNER_SPACE = "me"
"""The space the PPMA app (the GUI, its importer and its inbox) uses: v0 keeps one living memory
per user. The inbox follows only this space, so only here is a ``ui.*`` to it shown to the
owner."""

INBOX_APP = "inbox"
"""The app id of the PPMA app's own feed (``api.inbox``, #599): it shows the standard ``ui.*``
commands sent to it and answers them like any app."""

COULD_NOT_ANSWER = "I could not answer this here."
"""How the inbox's converse answer to a request begins when the engine could not answer it
(ADR-0040): no answer, so the Commander may still tell the user (#810)."""

NOTHING_TO_ADD = "I have nothing to add yet."
"""The inbox's converse answer when the engine returned no text: no answer either (#815 F7)."""

BUILT_IN_APPS = frozenset({IMPORTER_APP, INBOX_APP})
"""App ids PPMA's own server claims: no linked app may register their manifest or hold a token,
so no other app can read their stream or answer for them (#607)."""

NO_USER_APPS = frozenset({IMPORTER_APP})
"""Apps no user sees: they read no ``/stream``, so a ``ui.*`` command to one is never shown or
answered and would wait for its expiry (#508). They are never ``came_in`` and never a ``ui.*``
target."""


# ------------------------------------------------------------------ keys
STREAMS_PREFIX = "streams/"
"""Prefix of the per-space stream records (``streams/<app>``: ``{state, since}``), the Core's copy
of PPMA's latest ``ppma.app_stream_status`` for that app (#609). TOOLS marks an app with none,
or one whose state is not ``ok``, as ``connected: false``."""


def stream_key(app: str) -> str:
    """``streams/<app>``: whether ``app`` holds its ``/stream`` in this space, as PPMA saw it."""
    return f"{STREAMS_PREFIX}{app}"


OUTAGES_PREFIX = "outages/"
"""Prefix of the per-space stream outage records (``outages/<app>``), the Core's list of the
entries a confirmed disconnect of ``app``'s command stream shaped, retired when the stream is
ok again (#603). Not under ``streams/``: that prefix is app -> stream state the Commander
reads (``core/commander/call.py``), where an outage record would pose as a fake app."""


def outage_key(app: str) -> str:
    """``outages/<app>``: the entries ``app``'s last confirmed disconnect surfaced."""
    return f"{OUTAGES_PREFIX}{app}"


def manifest_key(app: str) -> str:
    """``apps/<app>/manifest`` in ``SYSTEM_SPACE``."""
    return f"apps/{app}/manifest"


SPACES_PREFIX = "spaces/"
"""Prefix, in ``SYSTEM_SPACE``, of the spaces the Core has committed to (restart recovery)."""


def space_key(space: str) -> str:
    """``spaces/<space>`` in ``SYSTEM_SPACE``: written on a space's first v0 commit."""
    return f"{SPACES_PREFIX}{space}"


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
    origin: StatementOrigin,
    confidence: float,
    editable: bool = True,
) -> Delta:
    """Add or replace one statement in a memory view."""
    value = {
        "text": text,
        "origin": origin.value,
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


def dispatch_request_fields(request: DispatchRequest) -> dict[str, Any]:
    """The envelope a dispatch record keeps, so a restart can run it again (ADR-0029 point 1)."""
    return {
        "goal": request.goal,
        "completion_criteria": list(request.completion_criteria),
        "context": [{"ref": item.ref, "content": item.content} for item in request.context],
        "budget": {
            "max_wall_seconds": request.budget.max_wall_seconds,
            "max_cost_usd": request.budget.max_cost_usd,
            "max_tokens": request.budget.max_tokens,
        },
        "tool_scope": list(request.tool_scope),
        "stop_conditions": list(request.stop_conditions),
        "deadline": request.deadline.isoformat() if request.deadline is not None else None,
        "sources": list(request.sources),
        "answers_to": list(request.answers_to),
        "flow_sources": [source.model_dump() for source in request.flow_sources],
        "sensitivity": (sorted(request.sensitivity) if request.sensitivity is not None else None),
        "difficulty": request.difficulty,
        "work": request.work,
        "watch": request.watch.model_dump(mode="json") if request.watch else None,
        "preferred_engine": request.preferred_engine,
        "preferred_trust_generation": request.preferred_trust_generation,
    }


def dispatch_request(value: Mapping[str, Any]) -> DispatchRequest | None:
    """The envelope a dispatch record keeps, or ``None`` for a record that predates it (#171)."""
    goal = value.get("goal")
    budget = value.get("budget")
    if not isinstance(goal, str) or not isinstance(budget, Mapping):
        return None
    deadline = value.get("deadline")
    difficulty = value.get("difficulty")
    work = value.get("work")
    preferred = value.get("preferred_engine")
    preferred_generation = value.get("preferred_trust_generation")
    try:
        return DispatchRequest(
            watch=WatchSpec.model_validate(value["watch"]) if value.get("watch") else None,
            title=str(value.get("title", "")),
            goal=goal,
            completion_criteria=tuple(str(c) for c in value.get("completion_criteria", ())),
            context=tuple(
                ContextItem(ref=str(item["ref"]), content=str(item["content"]))
                for item in value.get("context", ())
            ),
            budget=Budget(
                max_wall_seconds=int(budget["max_wall_seconds"]),
                max_cost_usd=budget.get("max_cost_usd"),
                max_tokens=budget.get("max_tokens"),
            ),
            tool_scope=tuple(str(t) for t in value.get("tool_scope", ())),
            stop_conditions=tuple(str(c) for c in value.get("stop_conditions", ())),
            deadline=datetime.fromisoformat(deadline) if isinstance(deadline, str) else None,
            sources=tuple(str(s) for s in value.get("sources", ())),
            answers_to=tuple(str(a) for a in value.get("answers_to", ())),
            flow_sources=flow_sources(value),
            sensitivity=_sensitivity(value.get("sensitivity")),
            difficulty=(
                difficulty
                if isinstance(difficulty, str) and difficulty in ("easy", "medium", "hard")
                else "medium"
            ),
            work=work if isinstance(work, str) and is_work_key(work) else None,
            preferred_engine=(
                preferred if isinstance(preferred, str) and preferred.strip() else None
            ),
            preferred_trust_generation=(
                preferred_generation
                if isinstance(preferred_generation, int)
                and not isinstance(preferred_generation, bool)
                else None
            ),
        )
    except (KeyError, TypeError, ValueError, ValidationError):
        return None


def _sensitivity(value: Any) -> frozenset[str] | None:
    return frozenset(str(label) for label in value) if isinstance(value, list) else None


def flow_sources(value: Mapping[str, Any]) -> tuple[EventSource, ...]:
    """The event sources a dispatch record carries; none (or a record that predates them) is
    unknown, so a report never shapes an entry that counts as carrying nothing."""
    kept = value.get("flow_sources")
    if not isinstance(kept, list) or not kept:
        return (UNKNOWN_SOURCE,)
    return tuple(EventSource.model_validate(item) for item in kept)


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
def basis_items(value: Mapping[str, Any]) -> list[BasisItem]:
    """The ``basis`` of a stored decision record as contract ``BasisItem``s."""
    return [BasisItem.model_validate(item) for item in value.get("basis", [])]
