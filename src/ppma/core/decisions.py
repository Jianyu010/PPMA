"""Activation Decisions: the typed result of one ``Core.handle`` (ARCHITECTURE.md §2, 02).

The Epistemic Core returns exactly one ``ActivationDecision`` per trigger. The Core itself
commits what the decision accepts (state deltas, issued commands, the decision record); the
Runtime then executes the lifecycle part (delivery, expiry timers, queueing a dispatch). Nothing
touches storage: ``Delta`` is the Core's own vocabulary, translated to persistence write types
only inside ``epistemic.commit`` (invariant 3).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from ppma.core.surface.entry import EventSource
from ppma.hyper_agent.ports.harness import Budget, ContextItem


class StaleDecision(Exception):
    """The state version read by a proposal changed; recompute it before committing."""


class DecisionKind(StrEnum):
    """The four Activation Decisions."""

    NOOP = "noop"
    UPDATE_STATE = "update_state"
    ISSUE_COMMAND = "issue_command"
    DISPATCH = "dispatch"


@dataclass(frozen=True, slots=True)
class BasisRef:
    """One piece of evidence behind a decision; becomes an ``explain`` BasisItem."""

    kind: str
    ref: str
    note: str | None = None


@dataclass(frozen=True, slots=True)
class Delta:
    """One accepted change to authoritative state. ``value=None`` deletes the key.

    Keys follow the state layout in docs/plans/2026-10-09-phase2-fake-backend.md (decision 4).
    """

    key: str
    value: Mapping[str, Any] | None


MODEL_ORIGIN = "model"
"""A command a model proposed (the Commander, rule 15's claims): calibrated by its raw band."""
PLAN_ORIGIN = "plan"
"""A plan's pre-approved effect step (no model call): calibrated from plan-step labels (#821)."""


@dataclass(frozen=True, slots=True)
class CommandDraft:
    """A command the Core wants to issue, before calibration.

    ``confidence`` is the source's own estimate and ``calibrated`` says whether it already is a
    calibrated probability. The Core's Calibrator turns it into the emitted confidence; a raw
    value never reaches an app (invariant 10).
    """

    target: str
    type: str
    args: Mapping[str, Any]
    confidence: float
    calibrated: bool
    rationale: str
    expires_at: datetime | None = None
    about: tuple[str, ...] = ()
    """The surface entries this command serves (spec §8.2); stored with the command."""
    asks_in_row: int = 0
    """For a ``ui.ask``: how many asks in a row, this one included, each decided on the answer to
    the one before (#494); stored on its work record. ``0`` for every other command."""
    origin: str = MODEL_ORIGIN
    """Who decided it, set by the Core (never a source): ``MODEL_ORIGIN`` or ``PLAN_ORIGIN``.
    The calibrator learns each origin from its own labels (#821)."""


@dataclass(frozen=True, slots=True)
class DispatchRequest:
    """What a DISPATCH asks for. The Runtime turns it into a sandboxed ``DispatchEnvelope``."""

    title: str
    goal: str
    completion_criteria: tuple[str, ...]
    context: tuple[ContextItem, ...]
    budget: Budget
    tool_scope: tuple[str, ...] = ()
    stop_conditions: tuple[str, ...] = ()
    deadline: datetime | None = None
    sources: tuple[str, ...] = ()
    """The surface entries the dispatch serves (its ``about``, spec §8.6)."""
    flow_sources: tuple[EventSource, ...] = ()
    """The events whose information the dispatch carries (ADR-0033): its entries' and its wake's.
    The mission's report shapes entries as these, not as a PPMA event."""
    sensitivity: frozenset[str] | None = None
    """The labels of ``flow_sources``: what the mission's engine must be cleared for (#159).
    ``None`` (a record that predates it) counts as every sensitive label."""
    difficulty: str = "medium"
    """How hard the work is for an agent (``easy`` / ``medium`` / ``hard``, #855): the Core's
    judgement, carried to the envelope; HyperAgent picks the engine, model and effort by it."""


@dataclass(frozen=True, slots=True)
class ActivationDecision:
    """The single, typed outcome of handling one trigger.

    Field use by kind: NOOP — none; UPDATE_STATE — ``deltas``; ISSUE_COMMAND — ``commands``
    (and optionally ``deltas`` the commands depend on, and a ``dispatch`` queued by the same
    decision); DISPATCH — ``dispatch`` (and optionally ``deltas``). Every decision has an id, a
    one-line rationale and its basis (invariant 9).
    ``reply`` is the composed answer to a converse turn; any kind may carry one.
    """

    decision_id: str
    kind: DecisionKind
    rationale: str
    basis: tuple[BasisRef, ...] = ()
    deltas: tuple[Delta, ...] = ()
    commands: tuple[CommandDraft, ...] = ()
    dispatch: DispatchRequest | None = None
    reply: str | None = None
    expected_version: int | None = None

    def __post_init__(self) -> None:
        if self.kind is DecisionKind.NOOP and (self.deltas or self.commands or self.dispatch):
            raise ValueError("NOOP carries no deltas, commands or dispatch")
        if self.kind is DecisionKind.UPDATE_STATE and not self.deltas:
            raise ValueError("UPDATE_STATE needs at least one delta")
        if self.kind is DecisionKind.ISSUE_COMMAND and not self.commands:
            raise ValueError("ISSUE_COMMAND needs at least one command")
        if self.kind is DecisionKind.DISPATCH and self.dispatch is None:
            raise ValueError("DISPATCH needs a dispatch request")
        if self.kind is not DecisionKind.ISSUE_COMMAND and self.commands:
            raise ValueError("only ISSUE_COMMAND carries commands")
        if self.dispatch is not None and self.kind not in (
            DecisionKind.DISPATCH,
            DecisionKind.ISSUE_COMMAND,
        ):
            raise ValueError("only DISPATCH or ISSUE_COMMAND carries a dispatch request")
