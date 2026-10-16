"""Epistemic Core facade — the single public handle the Runtime holds (ARCHITECTURE.md §2, 02).

``EpistemicCore`` wires the four Core collaborators into one object: ``Deliberation`` (the single
reasoning entry point, ADR-0009), the ``Gate`` (command/dispatch-proposal validation), a
(emitted confidence, invariant 10) and the ``Committer`` (the sole commit authority, invariant 3).
``handle`` runs a trigger through Deliberation, re-gates any outgoing commands, calibrates their
confidence and commits the resulting decision; the Runtime then executes only the lifecycle part.
The Core never imports or touches Runtime.
"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Protocol

from ppma.core.calibration import Calibrator
from ppma.core.commit import Applied, Committer
from ppma.core.decisions import ActivationDecision, DecisionKind, StaleDecision
from ppma.core.deliberation import Deliberation
from ppma.core.expiry import ExpiryPolicy
from ppma.core.gate import Gate
from ppma.core.pipeline.sources import with_memory_basis
from ppma.core.triggers import (
    DispatchResultTrigger,
    EventTrigger,
    Profile,
    SurfaceChangedTrigger,
    TimerTrigger,
    Trigger,
    UserMessageTrigger,
)
from ppma.storage.ports.read import LedgerEntry, StateRecord
from ppma_contracts.dispatches import DispatchStatus
from ppma_contracts.envelope import Message
from ppma_contracts.ids import new_ulid
from ppma_contracts.manifest import AppManifest, ManifestReceipt


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class Ingested:
    """The outcome of ``ingest``: the recorded ledger entry and whether it was a duplicate."""

    entry: LedgerEntry
    duplicate: bool


@dataclass(frozen=True, slots=True)
class Handled:
    """The outcome of one ``handle``: the decision, what commit appended, any dispatch started."""

    decision: ActivationDecision
    applied: Applied
    dispatch_id: str | None = None


class EpistemicCore:
    """The Core's public facade, called by the Runtime (ARCHITECTURE.md §2, 02)."""

    def __init__(
        self,
        deliberation: Deliberation,
        gate: Gate,
        calibrator: Calibrator,
        committer: Committer,
        *,
        ids: Callable[[], str] = new_ulid,
        expiry: ExpiryPolicy | None = None,
        clock: Callable[[], datetime] = _utcnow,
        horizon: Callable[[], datetime] | None = None,
    ) -> None:
        """``horizon`` is the earliest instant an app can see a command issued now (default: the
        clock). The demo clock reports a move's destination while it steps through due timers,
        because the apps already live there.
        """
        self._deliberation = deliberation
        self._gate = gate
        self._calibrator = calibrator
        self._committer = committer
        self._ids = ids
        self._expiry = ExpiryPolicy() if expiry is None else expiry
        self._clock = clock
        self._horizon = clock if horizon is None else horizon
        self._space_locks: dict[str, asyncio.Lock] = {}

    async def start(self) -> None:
        """Nothing to restore: the legacy pipeline keeps no in-memory flags (the v0 facade does)."""

    async def ingest(self, message: Message) -> Ingested:
        """Record an inbound app event through the ledger (dedupe is the ledger's concern)."""
        result = await self._committer.record_inbound(message)
        return Ingested(entry=result.entry, duplicate=result.duplicate)

    async def hold_inbound(self, message: Message, arrival: int) -> bool:
        """Durably stage an accepted message before it is recorded; ``False`` if already staged."""
        return await self._committer.hold_inbound(message, arrival)

    async def release_inbound(self, space: str, message_id: str) -> None:
        """Drop a staged message the ledger has recorded."""
        await self._committer.release_inbound(space, message_id)

    async def held_inbound(self) -> list[tuple[int, Message]]:
        """Staged messages not yet released, in arrival order."""
        return await self._committer.held_inbound()

    async def register_manifest(self, manifest: AppManifest) -> ManifestReceipt:
        """Store an app manifest and return its receipt (docs/contract.md §8)."""
        record = await self._committer.register_manifest(manifest)
        return ManifestReceipt(
            app=manifest.app, version=manifest.version, registered_at=record.updated_at
        )

    async def register_plugin(
        self, kind: str, name: str, body: Mapping[str, Any], *, registered_by: str
    ) -> StateRecord:
        """Plug-ins are a v0 feature (spec §12); the legacy core has none."""
        raise NotImplementedError("the legacy core has no plug-ins; run with --core v0")

    def import_open(self, space: str) -> bool:
        """Import sessions are a v0 feature (spec §6.6); the legacy core holds none."""
        return False

    def open_import_id(self, space: str) -> str | None:
        """The open session's id; the legacy core holds none."""
        return None

    async def handle(
        self,
        trigger: Trigger,
        profile: Profile,
        *,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
    ) -> Handled:
        """Serialize a space's phases; retry externally invalidated proposals."""
        async with self._space_locks.setdefault(trigger.space, asyncio.Lock()):
            for attempt in range(8):
                try:
                    return await self._handle_once(trigger, profile, on_delta=on_delta)
                except StaleDecision:
                    if attempt == 7:
                        raise
        raise AssertionError("unreachable")

    async def _handle_once(
        self,
        trigger: Trigger,
        profile: Profile,
        *,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
    ) -> Handled:
        """Reason about ``trigger``, then gate, calibrate and commit the resulting decision.

        Commands the Gate rejects are dropped and never emitted (invariant 1: PPMA decides). A
        ``DISPATCH`` decision is assigned a fresh ``dispatch_id`` before commit.
        """
        decision = await self._deliberation.run(trigger, profile, on_delta=on_delta)

        space, requested_by, causation_id, correlation_id, trigger_ref = self._context(trigger)

        if decision.commands:
            reasons = await self._gate.check_commands(space, decision.commands)
            if reasons:
                kind = (
                    DecisionKind.DISPATCH
                    if decision.dispatch is not None
                    else DecisionKind.UPDATE_STATE
                    if decision.deltas
                    else DecisionKind.NOOP
                )
                decision = ActivationDecision(
                    decision_id=decision.decision_id,
                    kind=kind,
                    rationale=f"{decision.rationale} — not issued: {'; '.join(reasons)}",
                    basis=decision.basis,
                    deltas=decision.deltas,
                    dispatch=decision.dispatch,
                    reply=decision.reply,
                    expected_version=decision.expected_version,
                    fallbacks=decision.fallbacks,
                )

        decision = self._withhold_expired(self._fill_expiries(decision))
        # A request counts as answered only by a command that survives the Gate and expiry, so the
        # core fallback is decided here, after filtering (PPMA#141).
        decision = await self._add_fallbacks(space, decision)
        # Cite memory only for what is actually issued: after the Gate and the deadline filter.
        decision = with_memory_basis(decision)
        confidences = [self._calibrator.calibrate(command) for command in decision.commands]
        dispatch_id = self._ids() if decision.dispatch is not None else None
        if decision.dispatch is not None and decision.dispatch.return_to is not None:
            requested_by = decision.dispatch.return_to

        applied = await self._committer.apply(
            space,
            decision,
            trigger=trigger_ref,
            confidences=confidences,
            dispatch_id=dispatch_id,
            requested_by=requested_by,
            causation_id=causation_id,
            correlation_id=correlation_id,
        )
        return Handled(decision=decision, applied=applied, dispatch_id=dispatch_id)

    async def record_failure(self, trigger: Trigger, reason: str, *, permanent: bool) -> Applied:
        """Record a trigger handling could not decide, so the failure is never silent (PPMA#109).

        Called by the Runtime's lane failure handler after retries are exhausted. The record is a
        NOOP decision (visible through ``explain``) plus a ``ppma.trigger_failed`` ledger event;
        a permanent failure of a committed timer also marks that timer ``failed`` so it cannot
        stay stuck ``pending``.
        """
        space, _, causation_id, correlation_id, trigger_ref = self._context(trigger)
        timer_key: str | None = None
        timer_version: int | None = None
        if permanent and isinstance(trigger, TimerTrigger):
            raw = trigger.payload.get("timer_key")
            timer_key = str(raw) if raw else None
            fired = trigger.payload.get("timer_version")
            timer_version = fired if isinstance(fired, int) else None
        return await self._committer.record_failure(
            space,
            decision_id=self._ids(),
            trigger=trigger_ref,
            reason=reason,
            timer_key=timer_key,
            timer_version=timer_version,
            causation_id=causation_id,
            correlation_id=correlation_id,
        )

    async def dispatch_status(
        self,
        space: str,
        dispatch_id: str,
        status: DispatchStatus,
        *,
        progress: float | None = None,
        summary: str | None = None,
    ) -> Applied:
        """Advance a dispatch record to ``status`` and emit ``ppma.dispatch_updated``."""
        return await self._committer.update_dispatch(
            space, dispatch_id, status=status, progress=progress, summary=summary
        )

    def _fill_expiries(self, decision: ActivationDecision) -> ActivationDecision:
        """Give every command without a deadline one, before commit (ADR-0011)."""
        now = self._clock()
        commands = tuple(
            replace(draft, expires_at=self._expiry.deadline(draft, now))
            if draft.expires_at is None
            else draft
            for draft in decision.commands
        )
        return replace(decision, commands=commands)

    def _withhold_expired(self, decision: ActivationDecision) -> ActivationDecision:
        """Drop commands already past their deadline; the decision records why (ADR-0011)."""
        reasons = self._gate.expired(decision.commands, self._horizon())
        if not any(reasons):
            return decision
        kept = tuple(
            command
            for command, reason in zip(decision.commands, reasons, strict=True)
            if reason is None
        )
        kind = (
            decision.kind
            if kept
            else DecisionKind.DISPATCH
            if decision.dispatch is not None
            else DecisionKind.UPDATE_STATE
            if decision.deltas
            else DecisionKind.NOOP
        )
        withheld = "; ".join(reason for reason in reasons if reason is not None)
        return replace(
            decision,
            kind=kind,
            commands=kept,
            rationale=f"{decision.rationale} — not issued: {withheld}",
        )

    async def _add_fallbacks(self, space: str, decision: ActivationDecision) -> ActivationDecision:
        """Add a scored core acknowledgement only for a request the surviving commands leave open.

        A request is answered when a command that passed the Gate and expiry filtering targets the
        requesting app or is any ``ui.*`` command. Otherwise the fallback is gated and expired like
        any command, and dropped when it is rejected (PPMA#141).
        """
        if not decision.fallbacks:
            return decision
        kept = list(decision.commands)
        # Answered by the plan's own surviving commands only: an acknowledgement added for one
        # request never counts as the answer to another (two pending requests after a restart).
        answered = tuple(decision.commands)
        added = False
        for event_id, app, draft in decision.fallbacks:
            if any(c.type.startswith("ui.") or c.target == app for c in answered):
                continue
            if draft.effect_key is None:
                draft = replace(draft, effect_key=f"request:{event_id}")
            if draft.expires_at is None:
                draft = replace(draft, expires_at=self._expiry.deadline(draft, self._clock()))
            reasons = await self._gate.check_commands(space, (draft,))
            if reasons:
                continue
            if any(self._gate.expired((draft,), self._horizon())):
                continue
            kept.append(draft)
            added = True
        if not added:
            return replace(decision, fallbacks=())
        return replace(
            decision,
            kind=DecisionKind.ISSUE_COMMAND,
            commands=tuple(kept),
            fallbacks=(),
        )

    @staticmethod
    def _context(
        trigger: Trigger,
    ) -> tuple[str, str | None, str | None, str | None, str]:
        """The commit provenance derived from ``trigger`` (invariant 9).

        Returns ``(space, requested_by, causation_id, correlation_id, trigger_ref)``.
        """
        match trigger:
            case EventTrigger(space=space, message=message):
                return (
                    space,
                    message.source.app,
                    message.id,
                    message.correlation_id,
                    message.id,
                )
            case UserMessageTrigger(space=space, turn_id=turn_id, request=request):
                return space, request.app, turn_id, request.correlation_id, turn_id
            case DispatchResultTrigger(space=space, dispatch_id=dispatch_id):
                return space, None, None, None, f"dispatch:{dispatch_id}"
            case TimerTrigger(space=space, timer_id=timer_id):
                return space, None, None, None, f"timer:{timer_id}"
            case SurfaceChangedTrigger(space=space, version=version):
                return space, None, None, None, f"surface:{version}"
            case _:
                raise TypeError(f"unhandled trigger type: {type(trigger).__name__}")


class Core(Protocol):
    """What the Runtime and the API need from a Core (plan 2026-10-16 §9.2).

    Implemented by ``EpistemicCore`` (the legacy pipeline) and ``ppma.core.v0.EpistemicCoreV0``;
    ``bootstrap`` picks one per ``--core``. Everything here commits through the ``Committer``.
    """

    async def start(self) -> None: ...

    async def ingest(self, message: Message) -> Ingested: ...

    async def hold_inbound(self, message: Message, arrival: int) -> bool: ...

    async def release_inbound(self, space: str, message_id: str) -> None: ...

    async def held_inbound(self) -> list[tuple[int, Message]]: ...

    async def register_manifest(self, manifest: AppManifest) -> ManifestReceipt: ...

    async def register_plugin(
        self, kind: str, name: str, body: Mapping[str, Any], *, registered_by: str
    ) -> StateRecord: ...

    def import_open(self, space: str) -> bool: ...

    def open_import_id(self, space: str) -> str | None: ...

    async def handle(
        self,
        trigger: Trigger,
        profile: Profile,
        *,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
    ) -> Handled: ...

    async def record_failure(
        self, trigger: Trigger, reason: str, *, permanent: bool
    ) -> Applied: ...

    async def dispatch_status(
        self,
        space: str,
        dispatch_id: str,
        status: DispatchStatus,
        *,
        progress: float | None = None,
        summary: str | None = None,
    ) -> Applied: ...
