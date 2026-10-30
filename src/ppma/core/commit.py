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

import asyncio
import copy
import hashlib
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote

from ppma.common.profiling import NO_PROFILING, Component, ProfilingWiring
from ppma.common.version import build_version
from ppma.core import changeability, records
from ppma.core.calibration import tally_deltas
from ppma.core.decisions import (
    ActivationDecision,
    BasisRef,
    CommandDraft,
    DecisionKind,
    Delta,
    Refusal,
    StaleDecision,
)
from ppma.core.failure_runs import FailureRuns
from ppma.core.history import ENTRIES, EVIDENCE, LINKS, externalise
from ppma.core.liveness import STREAM_STATUS, StreamStatus
from ppma.core.mission_control.plan import MissionCommit
from ppma.core.observations import (
    LedgerObserved,
    Observation,
    Observer,
    StateObserved,
    observed_changes,
)
from ppma.core.plugins import records as plugins
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.plugins.validate import problems as plugin_problems
from ppma.core.workers.lifecycle import lifecycle_deltas
from ppma.core.workers.settings import WorkerSettings
from ppma.core.workers.track import track_deltas
from ppma.storage.ports.read import CommitProvenance, FileRef, LedgerEntry, StateRecord
from ppma.storage.ports.write import (
    AppendResult,
    BoundaryStore,
    BoundaryUnavailable,
    CommitResult,
    ConflictError,
    EventLedger,
    FileStore,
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

It is not a registered standard type, so delivery never streams it to apps; the ledger tap
renders it as a ``failure`` entry and its decision record is readable through ``explain``.
"""

_DISPATCHES_PREFIX = "dispatches/"

ASK_REFUSALS_PREFIX = "ask_refusals/"
"""Durable per-decision records of engine-clearance refusals (#559), the home screen's list."""

RECENT_REFUSALS = 50
"""How many of the newest refusal records ``/_local/status`` reads back per space (#559)."""

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def refusal_basis(refusal: Refusal) -> dict[str, Any]:
    """One decision-basis entry naming an engine refusal as data (#559)."""
    return {"kind": "refusal", "ref": refusal.engine, "note": refusal.note()}


def refusal_delta(decision_id: str, *, at: datetime, trigger: str, refusal: Refusal) -> Delta:
    """The durable ``ask_refusals/<decision_id>`` record of one refusal (#559).

    Committed with the failed decision's own record, so it survives a restart; keyed by the
    decision's ULID, so the newest records sort last and a retried commit is idempotent.
    """
    return Delta(
        f"{ASK_REFUSALS_PREFIX}{decision_id}",
        {
            "at": at.isoformat(),
            "decision_id": decision_id,
            "trigger": trigger,
            **refusal.render(),
        },
    )


def refusal_prune_deltas(existing_keys: Sequence[str]) -> list[Delta]:
    """Delete Deltas retiring the oldest ``ask_refusals/`` keys (#559).

    Called from the commit that is about to add one new refusal, so that at most
    ``RECENT_REFUSALS`` records remain afterwards. Keys are decision ULIDs and sort newest last,
    so the oldest ``len(existing_keys) + 1 - RECENT_REFUSALS`` are dropped; a delete is
    ``Delta(key, None)``.
    """
    ordered = sorted(existing_keys)
    excess = len(ordered) + 1 - RECENT_REFUSALS
    if excess <= 0:
        return []
    return [Delta(key, None) for key in ordered[:excess]]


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


PPMA_VERSION = build_version()
"""The build version PPMA records as its ``app_version`` (ADR-0021 Amendment 14)."""


@dataclass(frozen=True, slots=True)
class Applied:
    """Outcome of one ``apply``: the new space version and the appended ledger entries.

    ``commands`` are the PPMA-originated command entries, ``events`` the projection events
    (``ppma.memory_updated``, ``ppma.dispatch_updated``) and any ``converse.turn`` reply.
    """

    version: int
    commands: tuple[LedgerEntry, ...]
    events: tuple[LedgerEntry, ...]


@dataclass(frozen=True, slots=True)
class MissionCommitted:
    """Outcome of one ``commit_mission``.

    ``version`` is the new space version; ``boundary`` is the ledger sequence the commit fixed
    (only when the plan pinned one, handoff §12.3); ``records`` are the written state records in
    key order.
    """

    version: int
    boundary: int | None
    records: tuple[StateRecord, ...]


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
        files: FileStore | None = None,
        workers: bool = False,
        worker_settings: WorkerSettings | None = None,
        boundary: BoundaryStore | None = None,
        profiling: ProfilingWiring = NO_PROFILING,
    ) -> None:
        self._profiler = profiling.profiler
        self._ledger = ledger
        self._workers = workers
        self._worker_settings = worker_settings or WorkerSettings()
        self._state = state
        self._files = files
        self._boundary = boundary
        self._clock = clock
        self._ids = ids
        self._ppma_version = ppma_version
        self._observe = observe
        self._marked: set[str] = set()
        self._failure_runs = FailureRuns()
        self._reports = asyncio.Lock()
        """Serialises the newest-report check-then-write (#1123 review F4): one process commits."""

    @property
    def workers(self) -> bool:
        """Whether mission Workers are on (``PPMA_WORKERS``, ADR-0041)."""
        return self._workers

    @property
    def worker_settings(self) -> WorkerSettings:
        """The Workers' tunables (ADR-0041 points 6 and 8)."""
        return self._worker_settings

    def _observed(self, observation: Observation) -> None:
        """Hand ``observation`` to the configured observer, if any (diagnostic; never mutates)."""
        if self._observe is not None:
            try:
                self._observe(copy.deepcopy(observation))
            except Exception:
                logger.exception("Diagnostic commit observer failed")

    async def record_inbound(self, message: Message) -> AppendResult:
        """Append an inbound app event to the ledger (dedupe is the ledger's responsibility).

        PPMA never feeds commands or projection events back through ingress. The sole
        exception is its typed transport observation, submitted internally by Runtime;
        HTTP ingress still refuses all PPMA sources. Only a fresh entry is observed.
        The space is marked first, so an event accepted in a new space is found by restart
        recovery even when no decision for it was ever committed.
        """
        if message.source.app == "ppma":
            if message.type != STREAM_STATUS or message.kind is not Kind.EVENT:
                raise ValueError("PPMA-originated messages do not enter through record_inbound")
            StreamStatus.model_validate(message.payload)
        await self.mark_space(message.space)
        result = await self._ledger.append(message.space, message)
        if not result.duplicate:
            self._observed(LedgerObserved(entry=result.entry))
        # A duplicate is noted too: a retry repairs a record a failed first attempt left out.
        # The ledger's own copy is noted, never a re-sent payload it refused (review F10).
        await self.note_changeability(result.entry.message)
        return result

    async def note_changeability(self, message: Message) -> None:
        """Keep the newest changeability report of the event's item, before any lane takes the
        event in, so the newest report wins however far intake lags behind (#1123).

        The event is already on the ledger, so a failure here never fails its ingress: it is
        logged, and intake notes the event again before it takes it in, so a record a failed
        write left out is repaired there (review F14). Noting an event twice changes nothing.
        """
        report = changeability.report_of(message)
        if report is None:
            return
        key = changeability.record_key(message.space, report.app, report.item_id)
        try:
            async with self._reports:
                existing = await self._state.get(records.SYSTEM_SPACE, key)
                stored = changeability.parse(existing.value) if existing is not None else None
                if stored is not None and (
                    stored.event_id == report.event_id or not changeability.newer(report, stored)
                ):
                    return
                await self.commit_system(
                    (Delta(key=key, value=changeability.record_value(report)),),
                    trigger=f"event:{message.id}",
                    basis=(message.id,),
                )
        except Exception:
            logger.exception("could not keep the changeability report of %s", message.id)

    async def store_file(
        self, space: str, data: bytes, *, mime_type: str, origin_uri: str | None = None
    ) -> FileRef:
        """Keep an imported file in the content-addressed file store (#354).

        A file is material, not a belief: storing it changes no state and no ledger entry. What
        PPMA learns from it comes from the ``import.item`` event that names it, on the one
        ingestion path. ``RuntimeError`` when this Core was built without a file store.
        """
        if self._files is None:
            raise RuntimeError("this PPMA keeps no files")
        return await self._files.put(space, data, mime_type=mime_type, origin_uri=origin_uri)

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
        extra: Sequence[Delta] = (),
        explain_basis: Sequence[BasisRef] = (),
        refusal: Refusal | None = None,
    ) -> Applied:
        """Record a trigger that could not be handled, so it is never a silent drop (PPMA#109).

        Commits a NOOP decision whose rationale reads ``could not decide on <trigger> because
        <reason>`` (readable through ``explain``) and, when its run of identical failures reports it
        (``failure_event``, #955), a ``ppma.trigger_failed`` event (the ledger tap's ``failure``).
        When ``timer_key`` names a still-pending committed timer, that timer is marked ``failed`` in
        the same commit so it is never stuck ``pending``. ``extra`` is what the caller knows without
        the failed step (an outcome's label, its answered work and its wake, #385): committed with
        the failure, the decision is then ``update_state``. ``refusal`` is an engine-clearance
        refusal (#559): its details go into the decision's basis and a durable ``ask_refusals/``
        record, so the home screen's list survives a restart without changing the decision kind.
        """
        at = self._clock()
        rationale = f"could not decide on {trigger} because {reason}"
        kind = DecisionKind.UPDATE_STATE if extra else DecisionKind.NOOP
        basis: list[dict[str, Any]] = [
            {"kind": "failure", "ref": trigger, "note": reason},
            *[{"kind": item.kind, "ref": item.ref, "note": item.note} for item in explain_basis],
        ]
        if refusal is not None:
            basis.append(refusal_basis(refusal))
        changes: list[StateChange] = [
            StateChange(
                key=records.decision_key(decision_id),
                value={
                    "kind": kind.value,
                    "rationale": rationale,
                    "basis": basis,
                    "trigger": trigger,
                },
            )
        ]
        if refusal is not None:
            changes.append(
                _to_change(refusal_delta(decision_id, at=at, trigger=trigger, refusal=refusal))
            )
        changes.extend(_to_change(delta) for delta in extra)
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
        # Failure records have no decision version. Retry their read-modify-write
        # tally against a fresh version rather than losing a concurrent label.
        base_changes = tuple(changes)
        for _ in range(5):
            version = await self._state.version(space)
            tallies = await tally_deltas(self._state, space, extra)
            # The prune set is read at this version, so a retry never deletes a stale key (#559).
            prune: list[Delta] = []
            if refusal is not None:
                existing = await self._state.list(space, prefix=ASK_REFUSALS_PREFIX)
                prune = refusal_prune_deltas([record.key for record in existing])
            changes = [
                *base_changes,
                *(_to_change(delta) for delta in tallies),
                *(_to_change(delta) for delta in prune),
            ]
            try:
                result = await self._state.commit(
                    space, tuple(changes), provenance, expected_version=version
                )
                break
            except ConflictError:
                continue
        else:
            raise ConflictError(version, await self._state.version(space))
        self._observed(
            StateObserved(
                space=space,
                version=result.version,
                decision_id=decision_id,
                changes=observed_changes([(change.key, change.value) for change in changes], at),
            )
        )
        source = Source(app="ppma", app_version=self._ppma_version)
        event = await self.failure_event(
            space,
            trigger=trigger,
            reason=reason,
            decision_id=decision_id,
            causation_id=causation_id,
            correlation_id=correlation_id,
        )
        # ``extra`` may close a dispatch (a mission report whose intake failed, #385): say so as
        # ``apply`` does. It never touches a memory view, so no ``ppma.memory_updated`` is owed.
        updates = await self._dispatch_updates(space, source, result.records)
        failed = () if event is None else (event,)
        return Applied(version=result.version, commands=(), events=(*failed, *updates))

    async def _track(
        self,
        space: str,
        changes: Sequence[StateChange],
        version: int,
        trigger: str,
        stored: Mapping[str, Mapping[str, Any] | None],
    ) -> list[Delta]:
        """The delta-track record and pruning a commit against ``version`` adds (ADR-0041 point 3).

        The record is keyed to the version the commit will have, one past ``version``; a commit
        that writes a track record always checks ``version``, so the key cannot drift."""
        registry = PluginRegistry(self._state)
        return await track_deltas(
            self._state,
            space,
            [(change.key, change.value) for change in changes],
            sequence=version + 1,
            trigger=trigger,
            thresholds=registry.thresholds,
            stored=stored,
        )

    async def _dispatch_updates(
        self, space: str, source: Source, written: Sequence[StateRecord]
    ) -> list[LedgerEntry]:
        """One ``ppma.dispatch_updated`` per ``dispatches/*`` record a commit wrote."""
        events: list[LedgerEntry] = []
        for record in written:
            if not record.key.startswith(_DISPATCHES_PREFIX) or record.value is None:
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
        return events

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

        One ``core.commit`` span covers the whole logical transaction: the ledger append, the
        projected state writes and the file writes are one unit here, so profiling measures the
        commit rather than every adapter call inside it (#1530 §7).
        """
        with self._profiler.span("core.commit", component=Component.CORE):
            return await self._apply(
                space,
                decision,
                trigger=trigger,
                confidences=confidences,
                dispatch_id=dispatch_id,
                requested_by=requested_by,
                causation_id=causation_id,
                correlation_id=correlation_id,
            )

    async def _apply(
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
        if len(confidences) != len(decision.commands):
            raise ValueError(
                f"expected {len(decision.commands)} calibrated confidences, got {len(confidences)}"
            )

        changes: list[StateChange] = []
        added: dict[str, int] = {}
        for delta in externalise(decision.deltas):
            # Edges never change: preserving their first version also preserves explain order.
            if delta.key.startswith((EVIDENCE, LINKS)):
                existing = await self._state.get(space, delta.key)
                if existing is not None:
                    if delta.key.startswith(EVIDENCE) and existing.value != delta.value:
                        raise ValueError(f"evidence is immutable: {delta.key}")
                    continue
                if delta.key.startswith(EVIDENCE) and delta.value is not None:
                    entry_id = unquote(delta.key.removeprefix(EVIDENCE).split("/", 1)[0])
                    added[entry_id] = added.get(entry_id, 0) + len(delta.value["replicas"])
            changes.append(_to_change(delta))
        stored: dict[str, Mapping[str, Any] | None] = {}
        for index, change in enumerate(changes):
            if change.key.startswith(ENTRIES) and change.value is not None:
                old = await self._state.get(space, change.key)
                stored[change.key] = old.value if old is not None else None
                # Legacy inline replicas become cold in this same transaction: they must
                # not count twice. Hot proposals' counters are not trusted on a replay.
                kept = 0
                if old is not None:
                    inline = len(old.value.get("evidence", []))
                    kept = int(old.value.get("evidence_count", inline)) - inline
                count = kept + added.get(change.key.removeprefix(ENTRIES), 0)
                changes[index] = StateChange(change.key, {**change.value, "evidence_count": count})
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
                            # The whole envelope, so a restart resumes it (#171). No run has
                            # started yet: the runner writes attempt 1 with ``running``.
                            **records.dispatch_request_fields(decision.dispatch),
                            "attempt": 0,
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
                        "about": list(draft.about),
                    },
                )
            )
        changes.extend(
            _to_change(delta) for delta in await tally_deltas(self._state, space, decision.deltas)
        )
        expected = decision.expected_version
        if self._workers:
            # Without a version, commit against the one the track was keyed to (ADR-0041 point 3).
            version = expected if expected is not None else await self._state.version(space)
            # The lifecycle (#917) first: a Worker this commit retires stops holding the track
            # back in this same commit, and one it gives an input re-arms its idle timer.
            lifecycle = await lifecycle_deltas(
                self._state,
                space,
                [(change.key, change.value) for change in changes],
                at=now,
                decision_id=decision.decision_id,
                settings=self._worker_settings,
                stored=stored,
            )
            # A key the lifecycle rewrites (the decision's own wake, joined) replaces that change
            # in place: one commit writes each key once, whatever the store does with repeats.
            at_key = {change.key: i for i, change in enumerate(changes)}
            for delta in lifecycle:
                if delta.key in at_key:
                    changes[at_key[delta.key]] = _to_change(delta)
                else:
                    at_key[delta.key] = len(changes)
                    changes.append(_to_change(delta))
            track = await self._track(space, changes, version, trigger, stored)
            changes.extend(_to_change(delta) for delta in track)
            if any(delta.value is not None for delta in track):
                # Only a written record is keyed to the version; prunes are idempotent (#944 F2).
                expected = version
        try:
            result = await self._state.commit(space, changes, provenance, expected_version=expected)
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
        events.extend(await self._dispatch_updates(space, source, result.records))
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
    async def failure_event(
        self,
        space: str,
        *,
        trigger: str,
        reason: str,
        decision_id: str,
        causation_id: str | None = None,
        correlation_id: str | None = None,
    ) -> LedgerEntry | None:
        """The ``ppma.trigger_failed`` for one failed trigger, when its run reports it (#955).

        Identical failures form a run (``failure_runs``): its 1st, 10th, 100th, … failure appends
        the event, a repeat with ``repeats`` and ``since``; the rest append nothing, since each
        failure is already its own decision. Returns the appended entry, or ``None``.
        """
        count = self._failure_runs.note(space, reason, self._clock())
        run = self._failure_runs.run(space, reason)
        if count is None:
            return None
        payload: dict[str, Any] = {"trigger": trigger, "reason": reason, "decision_id": decision_id}
        since = self._failure_runs.since(space, reason)
        if count > 1 and since is not None:
            payload.update(repeats=count, since=since.isoformat())
        source = Source(app="ppma", app_version=self._ppma_version)
        try:
            result = await self._append_event(
                space,
                source,
                PPMA_TRIGGER_FAILED,
                payload,
                causation_id=causation_id,
                correlation_id=correlation_id,
            )
        except BaseException:
            if run is not None:
                self._failure_runs.owe(run)  # the next failure reports in its place
            raise
        return result.entry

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

    @staticmethod
    def mission_deltas(plan: MissionCommit) -> tuple[Delta, ...]:
        """Render lifecycle writes for the same atomic Commander decision commit.

        Route approval needs the specialized boundary transaction and cannot use this seam.
        """
        if plan.pins_boundary:
            raise ValueError("route approval requires commit_mission's ledger boundary")
        return tuple(Delta(write.key, write.value) for write in plan.writes())

    async def commit_mission(
        self,
        space: str,
        plan: MissionCommit,
        *,
        trigger: str,
        actor: str = "epistemic.commit",
        basis: Sequence[str] = (),
        decision_id: str | None = None,
        expected_version: int | None = None,
    ) -> MissionCommitted:
        """Publish one authorized mission mutation, all-or-nothing (handoff 2026-10-22 §12.2).

        The plan is rendered HERE, not by its caller, so the records, the sender receipt and the
        durable publication intents all become visible in ONE commit: a crash can never leave a
        deliverable record whose authorization is missing. When the plan pins a boundary, a
        route's ``start_sequence`` can only be the sequence the storage capability fixed inside
        this same commit (§12.3), never a ``head`` read in a separate step.

        ``expected_version`` is the CAS token (§12.1 step 6); a conflict raises ``StaleDecision``
        so the caller re-reads the mission state and re-validates before retrying.

        The space is marked first, exactly as ``record_inbound`` does, so a space whose only
        commits are mission commits is still found by restart recovery. Without that marker the
        Runtime never surveys the space, so a task committed there would be neither resumed nor
        delivered after a restart (§17 step 1). The marker is a ``SYSTEM_SPACE`` write, so it
        moves neither the space's version nor the CAS token.
        """
        await self.mark_space(space)
        at = self._clock()
        provenance = CommitProvenance(
            actor=actor,
            trigger=trigger,
            decision_id=decision_id,
            basis=tuple(basis),
            at=at,
        )
        boundary: int | None = None
        if plan.pins_boundary:
            boundary_store = self._boundary
            if boundary_store is None:
                raise BoundaryUnavailable(
                    "this Core was built without a BoundaryStore, so it cannot fix a route's "
                    "start_sequence against the ledger; wire one at construction (§12.3)"
                )

            def build(pinned: int) -> Sequence[StateChange]:
                return [
                    StateChange(key=write.key, value=write.value)
                    for write in plan.writes(boundary=pinned)
                ]

            try:
                pinned_result = await boundary_store.commit_with_boundary(
                    space, build, provenance, expected_version=expected_version
                )
            except ConflictError as exc:
                raise StaleDecision(str(exc)) from exc
            version, records, boundary = (
                pinned_result.version,
                pinned_result.records,
                pinned_result.boundary,
            )
        else:
            changes = [StateChange(key=write.key, value=write.value) for write in plan.writes()]
            try:
                committed = await self._state.commit(
                    space, changes, provenance, expected_version=expected_version
                )
            except ConflictError as exc:
                raise StaleDecision(str(exc)) from exc
            version, records = committed.version, committed.records
        writes = plan.writes(boundary=boundary)
        self._observed(
            StateObserved(
                space=space,
                version=version,
                decision_id=decision_id,
                changes=observed_changes([(write.key, write.value) for write in writes], at),
            )
        )
        return MissionCommitted(version=version, boundary=boundary, records=records)

    async def commit_system(
        self, deltas: Sequence[Delta], *, trigger: str, basis: Sequence[str] = ()
    ) -> CommitResult:
        """Commit ``deltas`` to ``SYSTEM_SPACE`` with provenance (plug-in records, space markers).

        The manifest path (``register_manifest``) stays as it is; this is the generic form for
        the Core's records that live beside the manifests. Observed like a state commit.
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
        if space == records.SYSTEM_SPACE or space in self._marked:
            return
        key = records.space_key(space)
        if await self._state.get(records.SYSTEM_SPACE, key) is not None:
            self._marked.add(space)
            return
        await self.commit_system(
            (
                Delta(
                    key=key,
                    value={
                        "space": space,
                        "first_commit_at": self._clock().isoformat(),
                        "history_version": 1,
                        # Stream records are kept from the space's first event (#609): no backfill.
                        "streams_version": 1,
                    },
                ),
            ),
            trigger=f"space:{space}",
        )
        self._marked.add(space)

    async def update_dispatch(
        self,
        space: str,
        dispatch_id: str,
        *,
        status: DispatchStatus,
        progress: float | None = None,
        summary: str | None = None,
        attempt: int | None = None,
        artifacts: Sequence[Mapping[str, Any]] | None = None,
    ) -> Applied:
        """Rewrite a dispatch record in place and emit ``ppma.dispatch_updated``.

        ``artifacts`` attaches Core-stored file references before result review; later status
        changes retain those references when the argument is omitted.
        Reads the current record (a missing dispatch raises ``KeyError``) and preserves the fields
        it was created with, changing ``status``, ``progress``, ``summary`` and, when given,
        the run ``attempt`` (a resume after a restart, #171) and stored artifact references.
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
                **({"attempt": attempt} if attempt is not None else {}),
                **(
                    {"artifacts": [dict(item) for item in artifacts]}
                    if artifacts is not None
                    else {}
                ),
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
