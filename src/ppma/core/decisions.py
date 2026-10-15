"""Activation Decisions: the typed result of a Deliberation (ARCHITECTURE.md §2, 02).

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

from ppma.hyper_agent.ports.harness import Budget, ContextItem
from ppma.hyper_agent.ports.types import ModelProvenance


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


@dataclass(frozen=True, slots=True)
class CommandDraft:
    """A command Deliberation wants to issue, before calibration.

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
    hub_id: str | None = None
    effect_key: str | None = None
    scored_by: str | None = None
    """The adapter whose ``decide`` produced ``confidence`` (invariant 9), when one did."""
    sources: tuple[str, ...] = ()
    """Live statement ids this command relied on (PPMA#115). The Core cites them as ``memory``
    basis refs only if the command survives its final filtering and is actually issued."""
    about: tuple[str, ...] = ()
    """v0: the surface entries this command serves (spec §8.2); stored with the command."""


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
    return_to: str | None = None
    effect_key: str | None = None
    hub_id: str | None = None
    sources: tuple[str, ...] = ()
    """Live statement ids the dispatch relied on (PPMA#115); cited as ``memory`` basis refs."""


@dataclass(frozen=True, slots=True)
class ActivationDecision:
    """The single, typed outcome of handling one trigger.

    Field use by kind: NOOP — none; UPDATE_STATE — ``deltas``; ISSUE_COMMAND — ``commands``
    (and optionally ``deltas`` the commands depend on, and a ``dispatch`` queued by the same
    decision); DISPATCH — ``dispatch`` (and optionally ``deltas``). Every decision has an id, a
    one-line rationale and its basis (invariant 9).
    ``reply`` is the composed answer to a converse turn; any kind may carry one.

    ``fallbacks`` are scored core acknowledgements for unanswered user requests, each
    ``(request event id, requesting app, draft)``. They stay out of ``commands`` so the Core can
    decide, after the Gate and expiry filtering, whether one is still needed (PPMA#141).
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
    fallbacks: tuple[tuple[str, str, CommandDraft], ...] = ()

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


def scored_basis(task: str, provenance: ModelProvenance) -> BasisRef:
    """The basis entry attributing a command's confidence to the ``decide`` call that scored it."""
    return BasisRef(
        "model", provenance.adapter, f"{task}: {provenance.request_id or provenance.model}"
    )
