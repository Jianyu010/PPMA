"""Commit & projection — the ONLY code path that writes authoritative state.

Atomically commits accepted deltas with provenance, updates memory views, and emits
``ppma.memory_updated``. The only core module allowed to import ``ppma.storage.ports.write``
(AGENTS.md invariant 3, enforced by import-linter).

``Committer`` also records inbound app events (``record_inbound``; dedupe is the ledger's
contract) and registers app manifests. ``apply`` commits one decision — its deltas, the decision
record, one dispatch record for ``DISPATCH``, and a meta record per touched memory view — in a
single state commit, then appends the resulting commands and projection events
(``ppma.memory_updated``, ``ppma.dispatch_updated``, ``converse.turn``) to the ledger. v0 does
not make the state commit and the ledger appends one transaction: state commits first, so a
crash can lose a notification but never
deliver a command whose decision is unrecorded.
"""

import copy
import hashlib
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from typing import Any

from ppma.core import records
from ppma.core.decisions import (
    ActivationDecision,
    CommandDraft,
    DecisionKind,
    Delta,
    StaleDecision,
)
from ppma.core.memory.hub import Hub
from ppma.core.observations import (
    LedgerObserved,
    Observation,
    Observer,
    StateObserved,
    observed_changes,
)
from ppma.core.plugins import records as plugins
from ppma.core.plugins.validate import problems as plugin_problems
from ppma.storage.ports.read import CommitProvenance, LedgerEntry, StateRecord
from ppma.storage.ports.write import (
    AppendResult,
    CommitResult,
    ConflictError,
    EventLedger,
    StateChange,
    StateStore,
)
from ppma_contracts.dispatches import DispatchStatus
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.manifest import AppManifest
from ppma_contracts.standard import PPMA_DISPATCH_UPDATED, PPMA_MEMORY_UPDATED

logger = logging.getLogger(__name__)

CONVERSE_TURN = "converse.turn"
"""Message type of a recorded converse turn (docs/contract.md §4)."""

PPMA_TRIGGER_FAILED = "ppma.trigger_failed"
"""PPMA-internal ledger event recording a trigger it could not decide (PPMA#109).

It is not a registered standard type, so delivery never streams it to apps; the demo ledger tap
renders it as a ``failure`` entry and its decision record is readable through ``explain``.
"""

_DISPATCHES_PREFIX = "dispatches/"

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def command_id(decision_id: str, index: int) -> str:
    """The stable id of command ``index`` of a decision (docs/contract.md §3).

    Public so a v0 decision can name its commands' records (``surface/work/<id>``) in the
    same commit that issues them.

    A ULID's first 10 chars encode its timestamp and the last 16 its entropy. Reusing the
    decision's timestamp prefix and deriving the entropy from ``sha256(f"{decision_id}:{index}")``
    makes command ids deterministic, so a retried ``apply`` appends the same id and ledger dedupe
    makes the retry idempotent.
    """
    digest = hashlib.sha256(f"{decision_id}:{index}".encode()).digest()
    entropy = int.from_bytes(digest[:10], "big")
    chars: list[str] = []
    for _ in range(16):
        chars.append(_CROCKFORD[entropy & 0x1F])
        entropy >>= 5
    chars.reverse()
    return f"{decision_id[:10]}{''.join(chars)}"


def emitted_id(trigger_ref: str, type_: str, index: int = 0) -> str:
    """A deterministic ULID-shaped id for an event a v0 handler emits for ``trigger_ref``.

    Built like ``command_id``: the entropy is ``sha256(f"{trigger_ref}:{type_}:{index}")``;
    the timestamp prefix is the trigger ref's own when it is a ULID, else a fixed prefix, so a
    retried emit appends the same id and the ledger dedupes it.
    """
    digest = hashlib.sha256(f"{trigger_ref}:{type_}:{index}".encode()).digest()
    entropy = int.from_bytes(digest[:10], "big")
    chars: list[str] = []
    for _ in range(16):
        chars.append(_CROCKFORD[entropy & 0x1F])
        entropy >>= 5
    chars.reverse()
    prefix = trigger_ref[:10] if _is_ulid_prefix(trigger_ref) else "0000000000"
    return f"{prefix}{''.join(chars)}"


def _is_ulid_prefix(ref: str) -> bool:
    return len(ref) >= 10 and all(char in _CROCKFORD for char in ref[:10])


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _ppma_version() -> str:
    try:
        return version("ppma")
    except PackageNotFoundError:
        return "0.0.0"


PPMA_VERSION = _ppma_version()


@dataclass(frozen=True, slots=True)
class Applied:
    """Outcome of one ``apply``: the new space version and the appended ledger entries.

    ``commands`` are the PPMA-originated command entries, ``events`` the projection events
    (``ppma.memory_updated``, ``ppma.dispatch_updated``) and any ``converse.turn`` reply.
    """

    version: int
    commands: tuple[LedgerEntry, ...]
    events: tuple[LedgerEntry, ...]


def _to_change(delta: Delta) -> StateChange:
    return StateChange(key=delta.key, value=delta.value)


def _touched_views(deltas: Sequence[Delta]) -> tuple[str, ...]:
    views = {view for delta in deltas if (view := records.view_of(delta.key)) is not None}
    return tuple(sorted(views))


class Committer:
    """The sole commit authority (AGENTS.md invariant 3; ARCHITECTURE.md §2, 02)."""

    def __init__(
        self,
        ledger: EventLedger,
        state: StateStore,
        *,
        clock: Callable[[], datetime] = _utcnow,
        ids: Callable[[], str] = new_ulid,
        ppma_version: str = PPMA_VERSION,
        observe: Observer | None = None,
    ) -> None:
        self._ledger = ledger
        self._state = state
        self._clock = clock
        self._ids = ids
        self._ppma_version = ppma_version
        self._observe = observe

    def _observed(self, observation: Observation) -> None:
        """Hand ``observation`` to the configured observer, if any (diagnostic; never mutates)."""
        if self._observe is not None:
            try:
                self._observe(copy.deepcopy(observation))
            except Exception:
                logger.exception("Diagnostic commit observer failed")

    async def record_inbound(self, message: Message) -> AppendResult:
        """Append an inbound app event to the ledger (dedupe is the ledger's responsibility).

        PPMA never feeds its own messages back through the ingress path, so a
        ``source.app == "ppma"`` message is rejected. Only a newly recorded entry is observed.
        """
        if message.source.app == "ppma":
            raise ValueError("PPMA-originated messages do not enter through record_inbound")
        result = await self._ledger.append(message.space, message)
        if not result.duplicate:
            self._observed(LedgerObserved(entry=result.entry))
        return result

    # ------------------------------------------------------------ inbound stage (demo sequencer)
    # Accepted messages the demo profile records later, in a canonical order, are staged here
    # first, so ``accepted`` means durably kept (docs/contract.md §8). The stage is transport
    # bookkeeping in ``SYSTEM_SPACE``, not take state: it is never observed (the ledger tap and
    # the clock never see it) and never touches a user space's version.

    async def hold_inbound(self, message: Message, arrival: int) -> bool:
        """Durably stage an accepted ``message``; ``False`` if it is already staged."""
        key = records.inbound_hold_key(message.space, message.id)
        if await self._state.get(records.SYSTEM_SPACE, key) is not None:
            return False
        value = {"arrival": arrival, "message": message.model_dump(mode="json")}
        await self._commit_stage(StateChange(key=key, value=value), f"hold:{message.id}")
        return True

    async def release_inbound(self, space: str, message_id: str) -> None:
        """Drop a staged message once the ledger has recorded it (idempotent)."""
        key = records.inbound_hold_key(space, message_id)
        if await self._state.get(records.SYSTEM_SPACE, key) is not None:
            await self._commit_stage(StateChange(key=key, value=None), f"release:{message_id}")

    async def held_inbound(self) -> list[tuple[int, Message]]:
        """Every staged message with its arrival number, in arrival order (for recovery)."""
        staged = await self._state.list(records.SYSTEM_SPACE, prefix=records.INBOUND_HOLD_PREFIX)
        held = [
            (int(record.value["arrival"]), Message.model_validate(record.value["message"]))
            for record in staged
        ]
        return sorted(held, key=lambda pair: pair[0])

    async def _commit_stage(self, change: StateChange, trigger: str) -> None:
        provenance = CommitProvenance(
            actor="epistemic.commit", trigger=trigger, decision_id=None, basis=(), at=self._clock()
        )
        await self._state.commit(records.SYSTEM_SPACE, (change,), provenance)

    async def register_manifest(self, manifest: AppManifest) -> StateRecord:
        """Store an app manifest under ``records.manifest_key(app)`` in ``SYSTEM_SPACE``."""
        change = StateChange(
            key=records.manifest_key(manifest.app),
            value=manifest.model_dump(mode="json"),
        )
        at = self._clock()
        result = await self._state.commit(
            records.SYSTEM_SPACE,
            (change,),
            CommitProvenance(
                actor="epistemic.commit",
                trigger=f"manifest:{manifest.app}",
                decision_id=None,
                basis=(),
                at=at,
            ),
        )
        self._observed(
            StateObserved(
                space=records.SYSTEM_SPACE,
                version=result.version,
                decision_id=None,
                changes=observed_changes([(change.key, change.value)], at),
            )
        )
        return result.records[0]

    async def record_failure(
        self,
        space: str,
        *,
        decision_id: str,
        trigger: str,
        reason: str,
        timer_key: str | None = None,
        timer_version: int | None = None,
        causation_id: str | None = None,
        correlation_id: str | None = None,
    ) -> Applied:
        """Record a trigger that could not be handled, so it is never a silent drop (PPMA#109).

        Commits a NOOP decision whose rationale reads ``could not decide on <trigger> because
        <reason>`` (readable through ``explain``) and appends a ``ppma.trigger_failed`` event
        (rendered by the demo tap as ``failure``). When ``timer_key`` names a still-pending
        committed timer, that timer is marked ``failed`` in the same commit so it is never stuck
        ``pending``.
        """
        at = self._clock()
        rationale = f"could not decide on {trigger} because {reason}"
        changes: list[StateChange] = [
            StateChange(
                key=records.decision_key(decision_id),
                value={
                    "kind": DecisionKind.NOOP.value,
                    "rationale": rationale,
                    "basis": [{"kind": "failure", "ref": trigger, "note": reason}],
                    "trigger": trigger,
                },
            )
        ]
        if timer_key is not None:
            timer = await self._state.get(space, timer_key)
            # Only the version that fired may be marked failed: a timer rescheduled meanwhile (same
            # key, newer version) keeps its fresh schedule.
            fired = timer_version is None or (timer is not None and timer.version == timer_version)
            if timer is not None and fired and timer.value.get("status") == "pending":
                changes.append(
                    StateChange(
                        key=timer_key,
                        value={
                            **timer.value,
                            "status": "failed",
                            "failure": reason,
                            "failed_at": at.isoformat(),
                        },
                    )
                )
        provenance = CommitProvenance(
            actor="epistemic.commit",
            trigger=trigger,
            decision_id=decision_id,
            basis=(trigger,),
            at=at,
        )
        result = await self._state.commit(space, tuple(changes), provenance)
        self._observed(
            StateObserved(
                space=space,
                version=result.version,
                decision_id=decision_id,
                changes=observed_changes([(change.key, change.value) for change in changes], at),
            )
        )
        source = Source(app="ppma", app_version=self._ppma_version)
        event = await self._append_event(
            space,
            source,
            PPMA_TRIGGER_FAILED,
            {"trigger": trigger, "reason": reason, "decision_id": decision_id},
            causation_id=causation_id,
            correlation_id=correlation_id,
        )
        return Applied(version=result.version, commands=(), events=(event.entry,))

    async def apply(
        self,
        space: str,
        decision: ActivationDecision,
        *,
        trigger: str,
        confidences: Sequence[float] = (),
        dispatch_id: str | None = None,
        requested_by: str | None = None,
        causation_id: str | None = None,
        correlation_id: str | None = None,
    ) -> Applied:
        """Commit one decision and project its commands and projection events.

        ``confidences[i]`` is the CALIBRATED confidence of ``decision.commands[i]``; its length
        must match the command count or a ``ValueError`` is raised (a draft's raw confidence is
        never emitted — invariant 10).
        """
        if len(confidences) != len(decision.commands):
            raise ValueError(
                f"expected {len(decision.commands)} calibrated confidences, got {len(confidences)}"
            )

        changes: list[StateChange] = [_to_change(delta) for delta in decision.deltas]
        views = _touched_views(decision.deltas)
        now = self._clock()
        for view in views:
            if any(delta.key == records.view_meta_key(view) for delta in decision.deltas):
                continue
            changes.append(
                _to_change(records.view_meta_delta(view, title=await self._meta_title(space, view)))
            )
        changes.append(
            _to_change(
                records.decision_delta(
                    decision.decision_id,
                    kind=decision.kind,
                    rationale=decision.rationale,
                    basis=decision.basis,
                    trigger=trigger,
                )
            )
        )
        if decision.dispatch is not None:
            if dispatch_id is None:
                raise ValueError("a dispatch request requires a dispatch_id")
            if requested_by is None:
                raise ValueError("a dispatch request requires requested_by")
            changes.append(
                _to_change(
                    records.dispatch_delta(
                        dispatch_id,
                        title=decision.dispatch.title,
                        status=DispatchStatus.QUEUED,
                        decision_id=decision.decision_id,
                        requested_by=requested_by,
                        correlation_id=correlation_id,
                        created_at=now.isoformat(),
                    )
                )
            )

        if decision.dispatch is not None and dispatch_id is not None:
            key = records.dispatch_key(dispatch_id)
            for index, change in enumerate(changes):
                if change.key == key and change.value is not None:
                    changes[index] = StateChange(
                        key=key,
                        value={
                            **change.value,
                            "effect_key": decision.dispatch.effect_key,
                            "hub_id": decision.dispatch.hub_id,
                            "tool_scope": list(decision.dispatch.tool_scope),
                            "context": [
                                {"ref": item.ref, "content": item.content}
                                for item in decision.dispatch.context
                            ],
                        },
                    )
        provenance = CommitProvenance(
            actor="epistemic.commit",
            trigger=trigger,
            decision_id=decision.decision_id,
            basis=tuple(ref.ref for ref in decision.basis),
            at=now,
        )
        for index, draft in enumerate(decision.commands):
            issued_id = command_id(decision.decision_id, index)
            changes.append(
                StateChange(
                    key=f"commands/{issued_id}",
                    value={
                        "command_id": issued_id,
                        "decision_id": decision.decision_id,
                        "issued_at": now.isoformat(),
                        "confidence": draft.confidence,
                        "calibrated": draft.calibrated,
                        "rationale": draft.rationale,
                        "target": draft.target,
                        "type": draft.type,
                        "args": dict(draft.args),
                        "expires_at": draft.expires_at.isoformat() if draft.expires_at else None,
                        "hub_id": draft.hub_id,
                        "effect_key": draft.effect_key,
                        "scored_by": draft.scored_by,
                        "about": list(draft.about),
                    },
                )
            )
        if decision.dispatch is not None and decision.dispatch.hub_id and dispatch_id:
            hub_key = f"surface/hubs/{decision.dispatch.hub_id}"
            current = next(
                (change.value for change in reversed(changes) if change.key == hub_key), None
            )
            if current is None:
                hub_record = await self._state.get(space, hub_key)
                current = hub_record.value if hub_record else None
            if current is not None:
                hub = Hub.model_validate(current).with_dispatch(dispatch_id)
                changes = [change for change in changes if change.key != hub_key]
                changes.append(StateChange(key=hub_key, value=hub.model_dump(mode="json")))
        for draft_index, draft in enumerate(decision.commands):
            if draft.hub_id is None:
                continue
            hub_key = f"surface/hubs/{draft.hub_id}"
            current = next(
                (change.value for change in reversed(changes) if change.key == hub_key), None
            )
            if current is None:
                record = await self._state.get(space, hub_key)
                current = record.value if record else None
            if current is not None:
                hub = Hub.model_validate(current).with_command(
                    command_id(decision.decision_id, draft_index)
                )
                changes = [change for change in changes if change.key != hub_key]
                changes.append(StateChange(key=hub_key, value=hub.model_dump(mode="json")))
        try:
            result = await self._state.commit(
                space, changes, provenance, expected_version=decision.expected_version
            )
        except ConflictError as exc:
            raise StaleDecision(str(exc)) from exc
        observed = observed_changes([(change.key, change.value) for change in changes], now)
        self._observed(
            StateObserved(
                space=space,
                version=result.version,
                decision_id=decision.decision_id,
                changes=observed,
                command_ids=tuple(
                    command_id(decision.decision_id, i) for i in range(len(decision.commands))
                ),
            )
        )

        source = Source(app="ppma", app_version=self._ppma_version)
        commands = [
            (
                await self._append_command(
                    space,
                    source,
                    decision.decision_id,
                    draft,
                    index,
                    confidences[index],
                    causation_id,
                    correlation_id,
                )
            ).entry
            for index, draft in enumerate(decision.commands)
        ]

        events: list[LedgerEntry] = []
        for view in views:
            events.append(
                (
                    await self._append_event(
                        space,
                        source,
                        PPMA_MEMORY_UPDATED,
                        {"view": view, "version": result.version},
                    )
                ).entry
            )
        for record in result.records:
            if not record.key.startswith(_DISPATCHES_PREFIX):
                continue
            events.append(
                (
                    await self._append_event(
                        space,
                        source,
                        PPMA_DISPATCH_UPDATED,
                        {
                            "dispatch_id": record.key.removeprefix(_DISPATCHES_PREFIX),
                            "status": record.value["status"],
                            "progress": record.value.get("progress"),
                        },
                    )
                ).entry
            )
        if decision.reply is not None:
            events.append(
                (
                    await self._append_event(
                        space,
                        source,
                        CONVERSE_TURN,
                        {"role": "assistant", "text": decision.reply},
                        causation_id=causation_id,
                        correlation_id=correlation_id,
                    )
                ).entry
            )

        return Applied(
            version=result.version,
            commands=tuple(commands),
            events=tuple(events),
        )

    async def _meta_title(self, space: str, view: str) -> str | None:
        """The stored meta title of ``view`` (or ``None``) so auto meta touches don't clobber it."""
        record = await self._state.get(space, records.view_meta_key(view))
        if record is None:
            return None
        title = record.value.get("title")
        return title if isinstance(title, str) else None

    async def _append_command(
        self,
        space: str,
        source: Source,
        decision_id: str,
        draft: CommandDraft,
        index: int,
        confidence: float,
        causation_id: str | None,
        correlation_id: str | None,
    ) -> AppendResult:
        message = Message(
            id=command_id(decision_id, index),
            kind=Kind.COMMAND,
            type=draft.type,
            space=space,
            source=source,
            target=draft.target,
            occurred_at=self._clock(),
            causation_id=causation_id,
            correlation_id=correlation_id,
            payload=dict(draft.args),
            confidence=confidence,
            rationale=draft.rationale,
            decision_id=decision_id,
            expires_at=draft.expires_at,
        )
        result = await self._ledger.append(space, message)
        if not result.duplicate:
            self._observed(LedgerObserved(entry=result.entry))
        return result

    async def _append_event(
        self,
        space: str,
        source: Source,
        type_: str,
        payload: Mapping[str, Any],
        *,
        causation_id: str | None = None,
        correlation_id: str | None = None,
        target: str | None = None,
        message_id: str | None = None,
    ) -> AppendResult:
        message = Message(
            id=message_id or self._ids(),
            kind=Kind.EVENT,
            type=type_,
            space=space,
            source=source,
            target=target,
            occurred_at=self._clock(),
            causation_id=causation_id,
            correlation_id=correlation_id,
            payload=dict(payload),
        )
        result = await self._ledger.append(space, message)
        if not result.duplicate:
            self._observed(LedgerObserved(entry=result.entry))
        return result

    # ------------------------------------------------------------------ v0 seams (plan §9.2)
    async def emit(
        self,
        space: str,
        type_: str,
        payload: Mapping[str, Any],
        *,
        target: str | None = None,
        causation_id: str | None = None,
        correlation_id: str | None = None,
        message_id: str | None = None,
    ) -> LedgerEntry:
        """Append one PPMA-originated event to the ledger (``ppma.*``: progress, reports, …).

        Observed like every other append; ``target`` addresses one app's stream (delivery filters
        on it), ``None`` reaches every app. ``message_id`` makes the append idempotent: a v0
        handler derives it from its trigger (``emitted_id``), so a lane retry that emits again
        is a ledger duplicate, not a second event (plan §9.1 rule 2).
        """
        source = Source(app="ppma", app_version=self._ppma_version)
        result = await self._append_event(
            space,
            source,
            type_,
            payload,
            causation_id=causation_id,
            correlation_id=correlation_id,
            target=target,
            message_id=message_id,
        )
        return result.entry

    async def commit_system(
        self, deltas: Sequence[Delta], *, trigger: str, basis: Sequence[str] = ()
    ) -> CommitResult:
        """Commit ``deltas`` to ``SYSTEM_SPACE`` with provenance (plug-in records, space markers).

        The manifest path (``register_manifest``) stays as it is; this is the generic form for
        the v0 records that live beside the manifests. Observed like a state commit.
        """
        if not deltas:
            raise ValueError("commit_system needs at least one delta")
        at = self._clock()
        changes = [_to_change(delta) for delta in deltas]
        result = await self._state.commit(
            records.SYSTEM_SPACE,
            changes,
            CommitProvenance(
                actor="epistemic.commit",
                trigger=trigger,
                decision_id=None,
                basis=tuple(basis),
                at=at,
            ),
        )
        self._observed(
            StateObserved(
                space=records.SYSTEM_SPACE,
                version=result.version,
                decision_id=None,
                changes=observed_changes([(change.key, change.value) for change in changes], at),
            )
        )
        return result

    async def register_plugin(
        self,
        kind: plugins.PluginKind,
        name: str,
        body: Mapping[str, Any],
        *,
        registered_by: str,
    ) -> StateRecord:
        """Register (or re-register) one plug-in: the record and its skeleton node, one commit.

        Validates with ``plugins.validate.problems`` (a ``ValueError`` lists every problem),
        bumps ``version`` (1 for a new record), appends to ``history`` and commits the record
        under ``plugins/...`` with its ``plugin_version`` node under ``skeleton/nodes/<ref>`` in
        ``SYSTEM_SPACE``, trigger ``plugin:<kind>/<name>`` (spec §12, plan §5).
        """
        key = plugins.plugin_key(kind, name)
        stored = await self._state.get(records.SYSTEM_SPACE, key)
        existing = plugins.PluginRecord.model_validate(stored.value) if stored else None
        found = plugin_problems(kind, name, body, existing=existing, registered_by=registered_by)
        if found:
            raise ValueError(f"cannot register {kind.value} {name!r}: " + "; ".join(found))
        at = self._clock()
        record = plugins.bumped(
            existing, kind=kind, name=name, body=body, registered_by=registered_by, at=at
        )
        result = await self.commit_system(
            (
                Delta(key=key, value=record.model_dump(mode="json")),
                Delta(
                    key=plugins.plugin_node_key(record.ref),
                    value=plugins.node_value(record, at=at),
                ),
            ),
            trigger=plugins.plugin_trigger(kind, name),
            basis=(record.ref,),
        )
        return next(written for written in result.records if written.key == key)

    async def mark_space(self, space: str) -> None:
        """Record ``space`` under ``spaces/`` in ``SYSTEM_SPACE`` once, for restart recovery."""
        if space == records.SYSTEM_SPACE:
            return
        key = records.space_key(space)
        if await self._state.get(records.SYSTEM_SPACE, key) is not None:
            return
        await self.commit_system(
            (Delta(key=key, value={"space": space, "first_commit_at": self._clock().isoformat()}),),
            trigger=f"space:{space}",
        )

    async def update_dispatch(
        self,
        space: str,
        dispatch_id: str,
        *,
        status: DispatchStatus,
        progress: float | None = None,
        summary: str | None = None,
    ) -> Applied:
        """Rewrite a dispatch record in place and emit ``ppma.dispatch_updated``.

        Reads the current record (a missing dispatch raises ``KeyError``) and preserves the fields
        it was created with, changing only ``status``, ``progress`` and ``summary``.
        """
        record = await self._state.get(space, records.dispatch_key(dispatch_id))
        if record is None:
            raise KeyError(f"no dispatch {dispatch_id!r} in space {space!r}")
        value = record.value
        change = StateChange(
            key=records.dispatch_key(dispatch_id),
            value={
                **value,
                "title": value["title"],
                "status": status.value,
                "decision_id": value["decision_id"],
                "requested_by": value["requested_by"],
                "correlation_id": value.get("correlation_id"),
                "progress": progress,
                "summary": summary,
                "created_at": value.get("created_at"),
            },
        )
        at = self._clock()
        result = await self._state.commit(
            space,
            (change,),
            CommitProvenance(
                actor="epistemic.commit",
                trigger=f"dispatch:{dispatch_id}",
                decision_id=None,
                basis=(),
                at=at,
            ),
        )
        self._observed(
            StateObserved(
                space=space,
                version=result.version,
                decision_id=None,
                changes=observed_changes([(change.key, change.value)], at),
            )
        )
        source = Source(app="ppma", app_version=self._ppma_version)
        event = await self._append_event(
            space,
            source,
            PPMA_DISPATCH_UPDATED,
            {"dispatch_id": dispatch_id, "status": status.value, "progress": progress},
        )
        return Applied(version=result.version, commands=(), events=(event.entry,))
