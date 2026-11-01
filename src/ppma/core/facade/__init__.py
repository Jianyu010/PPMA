"""Epistemic Core v0: the facade the Runtime holds (spec; plan §9.1).

``EpistemicCore`` duck-types the legacy ``EpistemicCore`` (the ``Core`` Protocol) and routes
every trigger to one handler: events to the Ingestor side (``events``, ``imports``), timers to
``timers``, a surface change to one Commander wake (``wake``), a dispatch result to the mission
report path. Two locks per space keep intake sequential and wakes one at a time; every handler
commits once through the ``Committer`` with an optimistic version (``commits``). It never imports
an adapter or a write port, and it never issues a raw model confidence (the ``Commit`` toolbox
calibrates every command).
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from ppma.common.mission_protocol import (
    MissionReportPayload,
    SnapshotRead,
    SubmitReceipt,
    SubmitStatus,
    body_digest,
)
from ppma.common.profiling import NO_PROFILING, Component, ProfilingWiring
from ppma.common.space import ASK_SPACE
from ppma.core.calibration import Calibrator
from ppma.core.commander.commander import Commander
from ppma.core.commander.plan_timers import PLAN_END, PLAN_STEP
from ppma.core.commit import (
    ASK_REFUSALS_PREFIX,
    RECENT_REFUSALS,
    Applied,
    Committer,
    emitted_id,
)
from ppma.core.core import FilterLift, Handled, Ingested, ResumedDispatch
from ppma.core.credentials import ROTATION_GRACE, Credentials, Issued, Revoked
from ppma.core.decisions import ActivationDecision, BasisRef, Delta, Refusal
from ppma.core.expiry import ExpiryPolicy
from ppma.core.facade.bursts import Bursts
from ppma.core.facade.catch_up import CatchUp
from ppma.core.facade.commits import Commit, decision
from ppma.core.facade.default_until import DECISION as DEFAULT_UNTIL_DECISION
from ppma.core.facade.default_until import MIGRATION as DEFAULT_UNTIL_MIGRATION
from ppma.core.facade.default_until import backfill as backfill_default_until
from ppma.core.facade.episode_until import DECISION as EPISODE_DECISION
from ppma.core.facade.episode_until import MIGRATION as EPISODE_MIGRATION
from ppma.core.facade.episode_until import backfill as backfill_episode_until
from ppma.core.facade.events import PPMA_MISSION_REPORTED, REFUSALS_PREFIX, Events, mission_message
from ppma.core.facade.filtering import Filtering
from ppma.core.facade.flow import Flows
from ppma.core.facade.holding_policy import HoldingPolicies
from ppma.core.facade.imports import IMPORT_IDLE, LATE_OPEN, Imports
from ppma.core.facade.interruptions import Interruptions
from ppma.core.facade.locks import UrgentFirstLock
from ppma.core.facade.mission_messages import MissionMessages
from ppma.core.facade.mission_recovery import MissionRecovery
from ppma.core.facade.proactivity import Proactivity
from ppma.core.facade.reads import INTAKE_RESUME, IntakeReads
from ppma.core.facade.recovery import Recovery
from ppma.core.facade.streams import MIGRATION as STREAMS_MIGRATION
from ppma.core.facade.streams import backfill as backfill_streams
from ppma.core.facade.timers import Timers
from ppma.core.facade.wake import Wake
from ppma.core.facade.workers import settle_interrupted
from ppma.core.facade.write_scope import WriteScopes
from ppma.core.facade.zones import Zones
from ppma.core.filters import HoldResult, IntakeFilter
from ppma.core.history import legacy_deltas
from ppma.core.ingestor.ingestor import Ingestor
from ppma.core.ingestor.surfaces import load_entries
from ppma.core.interruptions import Needs, OwnerSetting, QuietHours
from ppma.core.mission_control.evidence import MissionEvidence
from ppma.core.mission_control.operations import MissionOperation, MissionOperations
from ppma.core.mission_control.survey import MissionResumption
from ppma.core.plugins.records import PluginKind, plugin_key
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.records import SPACES_PREFIX, SYSTEM_SPACE
from ppma.core.surface.size import DEFAULT_TRIM_THRESHOLD
from ppma.core.triggers import (
    COMMAND_EXPIRY,
    ContinuationTrigger,
    DispatchResultTrigger,
    EventTrigger,
    MissionMessageTrigger,
    Profile,
    SurfaceChangedTrigger,
    TimerTrigger,
    Trigger,
    UserMessageTrigger,
)
from ppma.core.user_zone import USER_ZONE, UserZone
from ppma.core.workers.lifecycle import WORKER_IDLE
from ppma.hyper_agent.ports.ask import Agent
from ppma.hyper_agent.ports.shadow import OutcomeJoin
from ppma.storage.ports.read import (
    EventLedgerReader,
    FileReader,
    FileRef,
    LedgerEntry,
    StateReader,
    StateRecord,
)
from ppma_contracts.dispatches import DispatchStatus
from ppma_contracts.envelope import Message
from ppma_contracts.flow import Clearance, ClearanceLevel, FlowPolicy, LabelSetting, Sensitivity
from ppma_contracts.holding import HoldingPolicy, TakeOpenSetting
from ppma_contracts.ids import new_ulid
from ppma_contracts.manifest import AppManifest, ManifestReceipt
from ppma_contracts.standard import COMMAND_OUTCOME, IMPORT_FINISHED, IMPORT_STARTED
from ppma_contracts.write_scope import WriteScope, WriteTarget, WriteTargetInfo

logger = logging.getLogger(__name__)

UNTIL = "until"
WAKE_ROUNDS = 5
"""How many consecutive wakes one surface-change trigger may run (coalesced records)."""


JOINED_WAKE = "a wake is running; this change joins the next one"
"""The rationale of the NOOP a surface change records when it joins a running wake: scheduling,
not a decision about the change (it is decided in the next wake round)."""
NO_WAKE_DUE = "no wake is due"
"""The rationale of the NOOP a surface change records when an earlier wake already took its wake
records: scheduling too."""
SCHEDULING_NOOPS = frozenset({JOINED_WAKE, NO_WAKE_DUE, LATE_OPEN})
"""NOOP rationales that record scheduling, not a decision: how surface changes were coalesced into
wakes, or an ``import.started`` handled after its finish had opened the session. How many a run
has depends on timing."""


@dataclass(frozen=True, slots=True)
class PluginSeed:
    """A plug-in the Core registers at every start (``--plugins``, the suite guide)."""

    kind: str
    name: str
    body: Mapping[str, Any]
    registered_by: str


def _utcnow() -> datetime:
    return datetime.now(UTC)


class EpistemicCore:
    """The Core: Ingestor and Commander behind the ``Core`` Protocol."""

    def __init__(
        self,
        committer: Committer,
        state: StateReader,
        ledger: EventLedgerReader,
        ingestor: Ingestor,
        commander: Commander,
        registry: PluginRegistry,
        agent: Agent,
        *,
        calibrator: Calibrator,
        expiry: ExpiryPolicy | None = None,
        clock: Callable[[], datetime] = _utcnow,
        ids: Callable[[], str] = new_ulid,
        horizon: Callable[[], datetime] | None = None,
        trim_threshold: int = DEFAULT_TRIM_THRESHOLD,
        import_idle: timedelta = timedelta(minutes=10),
        plugins: Sequence[PluginSeed] = (),
        fast_events: bool = False,
        default_zone: str = "UTC",
        files: FileReader | None = None,
        missions_enabled: bool = False,
        mission_live_input: bool = False,
        rotation_grace: timedelta = ROTATION_GRACE,
        profiling: ProfilingWiring = NO_PROFILING,
        join_outcome: OutcomeJoin | None = None,
    ) -> None:
        self._profiler = profiling.profiler
        self._committer = committer
        self._state = state
        self._clock = clock
        self._ids = ids
        self._plugins = tuple(plugins)
        self._credentials = Credentials(committer, state, clock=clock, grace=rotation_grace)
        commit = Commit(
            committer,
            state,
            registry,
            calibrator=calibrator,
            expiry=expiry or ExpiryPolicy(),
            clock=clock,
            horizon=horizon or clock,
        )
        self._commit = commit
        self._mission_messages = MissionMessages(
            committer, state, ids=ids, clock=clock, evidence=MissionEvidence(state, ledger)
        )
        self._mission_operations = MissionOperations(
            committer,
            state,
            ledger,
            ids=ids,
            clock=clock,
            live_input=mission_live_input,
        )
        self._mission_review_locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._mission_review_waiters: dict[tuple[str, str], int] = {}
        reads = IntakeReads(commit, ingestor)
        self._bursts = Bursts()
        self._events = Events(
            commit,
            ingestor,
            agent,
            ids=ids,
            trim_threshold=trim_threshold,
            ledger=ledger,
            bursts=self._bursts,
            lock=self._ingest_lock,
            reads=reads,
            fast=fast_events,
            files=files,
            missions_enabled=missions_enabled,
            profiling=profiling,
            join_outcome=join_outcome,
        )
        self._wake = Wake(
            commit, commander, ids=ids, ledger=ledger, missions=self._mission_operations
        )
        self._flows = Flows(commit, ids=ids)
        self._holding = HoldingPolicies(commit, ids=ids)
        self._write_scopes = WriteScopes(commit, ids=ids)
        self._zones = Zones(commit, ids=ids, default=default_zone)
        self._proactivity = Proactivity(commit, ids=ids)
        self._interruptions = Interruptions(commit, self._zones, ids=ids)
        self._timers = Timers(commit, ingestor, commander, self._wake, ids=ids, reads=reads)
        self._catch_up = CatchUp(commit, self._timers)
        self._imports = Imports(
            commit,
            ingestor,
            ledger,
            ids=ids,
            idle=import_idle,
            after_entries=self._after_entries,
            owed_hooks=self._owed_hooks,
            between_chunks=self._let_urgent_in,
        )
        self._ingest_locks: dict[str, UrgentFirstLock] = {}
        self._command_locks: dict[str, asyncio.Lock] = {}
        self._recovery = Recovery(committer, state, ledger)
        self._mission_recovery = MissionRecovery(committer, state, ids=ids, clock=clock)
        self._filtering = Filtering(commit, ledger, ids=ids)
        self._ledger = ledger
        self._rewake: set[str] = set()
        self._resumed: list[ResumedDispatch] = []

    # ------------------------------------------------------------------ Core Protocol
    async def start(self) -> None:
        """Rebuild what lives in memory from state and seed the configured plug-ins.

        The Runtime calls this before it routes anything, on every start: an import session left
        open (a restart) holds the apps' events again from the first message, and the plug-ins
        exist in the store. A seed whose stored record already carries the same body is left
        alone, so a restart does not grow a plug-in version; a rejected seed is logged and
        skipped. Then each space catches up on what fell due while PPMA was down (ADR-0031 point
        4, ``catch_up``) and an import whose close a restart interrupted is set to resume at
        once. A dispatch a restart cut off is re-queued as its next run attempt; the Runtime
        collects it with ``resumed_dispatches`` and runs it again (#171). A Worker still
        ``running`` a dispatch whose record is final (its review commit was cut off after the
        report's) is settled once from that record, its next mission handed over the same way
        (ADR-0041 point 10, #917). No model is asked.
        """
        # A start that raised before the Runtime took its hand-over must not hand it out twice.
        self._resumed = []
        spaces = [
            record.key.removeprefix(SPACES_PREFIX)
            for record in await self._state.list(SYSTEM_SPACE, prefix=SPACES_PREFIX)
        ]
        for space in spaces:
            await self._externalise_history(space)
            await self._backfill_streams(space)
            await self._backfill_episode_until(space)
            await self._backfill_default_until(space)
            await self._imports.restore(space)
            self._resumed.extend(await self._recovery.resume_dispatches(space))
            # A Worker still ``running`` a dispatch whose record is final: its review commit was
            # cut off after the report's; settle it once from that record (ADR-0041 point 10).
            for key, dispatch_id in await self._recovery.owed_worker_reviews(space):
                try:
                    found = await settle_interrupted(
                        self._commit, self._ids, space, key, dispatch_id
                    )
                except Exception:
                    # One bad Worker never stops the start; it stays running until a review.
                    logger.exception("recovery: could not settle the Worker on %s", key)
                    continue
                if found is not None:
                    self._resumed.append(found)
        for seed in self._plugins:
            try:
                await self._seed(seed)
            except ValueError:
                logger.exception("core: plug-in %s/%s was rejected", seed.kind, seed.name)
        for space in spaces:
            await self._catch_up.run(space)
            await self._imports.resume_interrupted(space)

    async def _externalise_history(self, space: str) -> None:
        """Upgrade legacy inline history atomically, before recovery reads surfaces (#294)."""
        marker = "migrations/core-history-v1"
        registration = await self._state.get(SYSTEM_SPACE, f"{SPACES_PREFIX}{space}")
        if registration is not None and registration.value.get("history_version") == 1:
            return
        if await self._state.get(space, marker) is not None:
            return
        decision_id = self._ids()

        async def build(version: int) -> ActivationDecision:
            return decision(
                decision_id,
                rationale="move inline evidence and skeleton links to independent history records",
                basis=(BasisRef("migration", "core-history-v1"),),
                deltas=(
                    *await legacy_deltas(self._state, space),
                    Delta(marker, {"complete": True}),
                ),
                expected_version=version,
            )

        await self._commit.apply(space, build, trigger="migration:core-history-v1")

    async def _backfill_streams(self, space: str) -> None:
        """Fill the stream records the space's ledger implies once (#609, ``facade.streams``)."""
        deltas = await backfill_streams(self._state, self._ledger, space)
        if not deltas:
            return
        decision_id = self._ids()

        async def build(version: int) -> ActivationDecision:
            return decision(
                decision_id,
                rationale="copy each app's latest stream state from the ledger",
                basis=(BasisRef("migration", STREAMS_MIGRATION),),
                deltas=deltas,
                expected_version=version,
            )

        await self._commit.apply(space, build, trigger=f"migration:{STREAMS_MIGRATION}")

    async def _backfill_episode_until(self, space: str) -> None:
        """Give each app episode with no ``until`` one, once (``facade.episode_until``): the
        owner's one-time exemption from rule 10, decided on #1148."""
        # The marker first, so a done store never lists its entries for it again (#1178 F2). No
        # wall-clock expiry: a late upgrade still gets its one backfill (#1184 F1).
        if await self._state.get(space, EPISODE_MIGRATION) is not None:
            return
        now = self._commit.clock()
        # The tolerant reader: an unparseable record is skipped and logged, never a failed start.
        deltas = await backfill_episode_until(
            self._state, space, await load_entries(self._state, space), now
        )
        if not deltas:
            return
        decision_id = self._ids()
        episodes = (len(deltas) - 1) // 2

        async def build(version: int) -> ActivationDecision:
            return decision(
                decision_id,
                rationale=(
                    f"the owner's one-time backfill ({EPISODE_DECISION}): {episodes} app "
                    "episodes with no until get first seen + 7 days, as situations, so they can "
                    "leave the surfaces"
                ),
                basis=(BasisRef("migration", EPISODE_MIGRATION),),
                deltas=deltas,
                expected_version=version,
            )

        await self._commit.apply(space, build, trigger=f"migration:{EPISODE_MIGRATION}")

    async def _backfill_default_until(self, space: str) -> None:
        """Give each open situation the Core's default ``until``, once
        (``facade.default_until``): the pass that sets it only covers what a model's answer
        touches after #1279, and these are already open."""
        # The marker first, so a done store never lists its entries for it again (#1178 F2).
        if await self._state.get(space, DEFAULT_UNTIL_MIGRATION) is not None:
            return
        now = self._commit.clock()
        # The tolerant reader: an unparseable record is skipped and logged, never a failed start.
        deltas = await backfill_default_until(
            self._state, space, await load_entries(self._state, space), now
        )
        if not deltas:
            return
        decision_id = self._ids()
        situations = (len(deltas) - 1) // 2

        async def build(version: int) -> ActivationDecision:
            return decision(
                decision_id,
                rationale=(
                    f"the one-time backfill ({DEFAULT_UNTIL_DECISION}): {situations} open "
                    "situations with no until get the Core's default end of a week, marked "
                    "until_default so rule 16 never reads it as a deadline someone stated"
                ),
                basis=(BasisRef("migration", DEFAULT_UNTIL_MIGRATION),),
                deltas=deltas,
                expected_version=version,
            )

        await self._commit.apply(space, build, trigger=f"migration:{DEFAULT_UNTIL_MIGRATION}")

    async def _seed(self, seed: PluginSeed) -> None:
        stored = await self._state.get(SYSTEM_SPACE, plugin_key(PluginKind(seed.kind), seed.name))
        if (
            stored is not None
            and stored.value.get("body") == dict(seed.body)
            and stored.value.get("registered_by") == seed.registered_by
        ):
            return
        await self.register_plugin(
            seed.kind, seed.name, seed.body, registered_by=seed.registered_by
        )

    async def ingest(self, message: Message) -> Ingested:
        """Record an inbound app event; note an import session's start or end."""
        result = await self._committer.record_inbound(message)
        if not result.duplicate:
            self._imports.note_recorded(message, seq=result.entry.seq)
        # An explicitly reported daily sleep interval is detected data, never an owner pin.
        # Replayed inbound events retry this hook; the ledger sequence rejects older patterns.
        message = result.entry.message  # retries use the ledger copy, never a re-sent payload
        if message.type.endswith(".sleep_pattern") and "quiet_hours" in message.payload:
            try:
                hours = QuietHours.model_validate(message.payload["quiet_hours"])
            except ValueError:
                pass  # malformed optional pattern does not discard the observation
            else:
                await self._interruptions.detect(message.space, hours, message.id, result.entry.seq)
        return Ingested(entry=result.entry, duplicate=result.duplicate)

    async def register_manifest(self, manifest: AppManifest) -> ManifestReceipt:
        """Store an app manifest and return its receipt (docs/contract.md §8)."""
        record = await self._committer.register_manifest(manifest)
        return ManifestReceipt(
            app=manifest.app, version=manifest.version, registered_at=record.updated_at
        )

    async def issue_app_token(self, app: str, *, revoke_previous: bool) -> Issued:
        """Mint (or rotate) a registered app's token (ADR-0030); ``LookupError`` if unregistered."""
        return await self._credentials.issue(app, revoke_previous=revoke_previous)

    async def revoke_app_tokens(self, app: str) -> Revoked:
        """Revoke every still-valid token of ``app`` at once (ADR-0030)."""
        return await self._credentials.revoke(app)

    async def app_for_token(self, token: str) -> str | None:
        """The app a still-valid token is bound to, read from committed records (ADR-0030)."""
        return await self._credentials.app_for(token)

    async def flow_policy(self, space: str) -> FlowPolicy:
        """The space's clearances, labels and pending flows (ADR-0033; owner only)."""
        return await self._flows.policy(space)

    async def set_clearance(
        self, space: str, label: Sensitivity, target: str, level: ClearanceLevel
    ) -> Clearance:
        """Pin whether ``label`` may reach ``target`` in ``space`` (owner only)."""
        return await self._flows.set_clearance(space, label, target, level)

    async def set_flow_label(
        self, space: str, event_type: str, sensitivity: Sensitivity
    ) -> LabelSetting:
        """Set the label ``event_type`` carries in ``space`` (owner only)."""
        return await self._flows.set_label(space, event_type, sensitivity)

    async def holding_policy(self, space: str) -> HoldingPolicy:
        """Whether PPMA may take open work, per app (ADR-0039 point 7; owner only)."""
        return await self._holding.policy(space)

    async def set_take_open(self, space: str, app: str, take_open: bool) -> TakeOpenSetting:
        """Pin ``take_open`` for ``app`` in ``space`` (owner only; never changed by learning)."""
        return await self._holding.pin(space, app, take_open)

    async def write_scope(self, space: str, *, only_app: str | None = None) -> WriteScope:
        """The targets PPMA may change per app, with the owner's pins (ADR-0037 Amendment 1)."""
        return await self._write_scopes.scope(space, only_app=only_app)

    async def report_write_targets(
        self, space: str, app: str, targets: list[WriteTargetInfo]
    ) -> WriteScope:
        """Record the targets ``app`` reports it can write to."""
        return await self._write_scopes.report(space, app, targets)

    async def set_write_target(
        self, space: str, app: str, target: str, allowed: bool
    ) -> WriteTarget:
        """Pin one target on or off (owner only; raises ``UnknownTarget`` when unreported)."""
        return await self._write_scopes.pin(space, app, target, allowed)

    async def timezone(self, space: str) -> UserZone:
        """The user's timezone in ``space``: pinned, else detected, else the host's (#668)."""
        return await self._zones.get(space)

    async def detect_timezone(self, space: str, name: str) -> UserZone:
        """Record the zone the PPMA app detected (``ValueError``: not an IANA zone)."""
        return await self._zones.detect(space, name)

    async def pin_timezone(self, space: str, name: str | None) -> UserZone:
        """Pin the user's zone in ``space`` (``None`` unpins; owner only)."""
        return await self._zones.pin(space, name)

    async def interruption_budget(self, space: str) -> dict[str, Any]:
        """The owner's effective quiet hours and daily interruption cap."""
        return await self._interruptions.get(space)

    async def pin_interruptions(self, space: str, setting: OwnerSetting) -> dict[str, Any]:
        """Pin or unpin fields only on an owner action."""
        return await self._interruptions.pin(space, setting)

    async def release_interruptions(
        self, space: str, *, needs: Needs | None = None
    ) -> dict[str, Any]:
        """The durable, budgeted allowances for the desktop's release timer."""
        return await self._interruptions.release(space, needs=needs)

    async def proactivity(self, space: str) -> dict[str, Any]:
        """How readily PPMA acts on its own in ``space``, and the last week's counts (#820)."""
        return await self._proactivity.get(space)

    async def set_proactivity(self, space: str, value: float) -> dict[str, Any]:
        """Set the dial to the stop nearest ``value`` (``ValueError`` outside [0, 1]; owner)."""
        return await self._proactivity.pin(space, value)

    async def label_import(
        self, space: str, messages: Sequence[Message], sensitivity: Sensitivity
    ) -> None:
        await self._flows.label_import(space, messages, sensitivity)

    async def register_plugin(
        self, kind: str, name: str, body: Mapping[str, Any], *, registered_by: str
    ) -> StateRecord:
        """Register or update a plug-in (spec §12); each version is recorded."""
        return await self._committer.register_plugin(
            PluginKind(kind), name, dict(body), registered_by=registered_by
        )

    def import_open(self, space: str) -> bool:
        """Whether ``space`` has an open import session (the router holds its app events)."""
        return self._imports.is_open(space)

    def open_import_id(self, space: str) -> str | None:
        """The open import session's id (the router tracks a batch's markers against it)."""
        return self._imports.open_id(space)

    async def dispatch_status(
        self,
        space: str,
        dispatch_id: str,
        status: DispatchStatus,
        *,
        progress: float | None = None,
        summary: str | None = None,
        attempt: int | None = None,
        artifacts: Sequence[Mapping[str, Any]] | None = None,
    ) -> Applied:
        """Advance a dispatch record to ``status`` and emit ``ppma.dispatch_updated``.

        ``attempt`` is set when a resumed run starts, so only a run that started counts (#171).
        """
        return await self._committer.update_dispatch(
            space,
            dispatch_id,
            status=status,
            progress=progress,
            summary=summary,
            attempt=attempt,
            artifacts=artifacts,
        )

    async def store_file(
        self, space: str, data: bytes, *, mime_type: str, origin_uri: str | None = None
    ) -> FileRef:
        """Keep an imported file (content-addressed; no state, no ledger entry)."""
        return await self._committer.store_file(
            space, data, mime_type=mime_type, origin_uri=origin_uri
        )

    async def _refused_candidates(self, space: str) -> list[StateRecord]:
        """Newest seven days of unresolved engine refusals, oldest first (#560)."""
        cutoff = self._clock() - timedelta(days=7)
        found: list[StateRecord] = []
        for record in await self._state.list(space, prefix=REFUSALS_PREFIX):
            if record.value.get("status") != "refused":
                continue
            try:
                at = datetime.fromisoformat(str(record.value["at"]))
                if at.tzinfo is None or at < cutoff:
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            found.append(record)
        return sorted(found, key=lambda item: (str(item.value["at"]), item.key))

    async def available_refusals(self, space: str) -> int:
        """How many owner-readable app events could be attempted again."""
        return len(await self._refused_candidates(space))

    async def claim_refusals(self, space: str, *, limit: int | None = 25) -> list[str]:
        """Persist replay intents before Runtime queues anything (restart safe).

        ``limit`` bounds a single commit; ``None`` claims every eligible refusal at once, so the
        owner's one *Read again* covers exactly the count the card showed (#902).
        """
        if limit is not None and not 1 <= limit <= 25:
            raise ValueError("re-read limit must be between 1 and 25")
        if not await self._refused_candidates(space):
            return []
        claimed: list[str] = []
        decision_id = self._ids()

        async def build(version: int) -> ActivationDecision:
            nonlocal claimed
            records = (await self._refused_candidates(space))[:limit]
            available: list[StateRecord] = []
            gone: list[StateRecord] = []
            for record in records:
                event_id = record.key.removeprefix(REFUSALS_PREFIX)
                if await self._ledger.get(space, event_id) is None:
                    gone.append(record)
                else:
                    available.append(record)
            claimed = [record.key.removeprefix(REFUSALS_PREFIX) for record in available]
            return decision(
                decision_id,
                rationale=f"owner requested a re-read of {len(available)} clearance-refused events",
                basis=(BasisRef("clearance_reread", "owner"),),
                deltas=(
                    *(
                        Delta(
                            record.key,
                            {
                                **record.value,
                                "status": "queued",
                                "request_decision_id": decision_id,
                            },
                        )
                        for record in available
                    ),
                    *(Delta(record.key, {**record.value, "status": "gone"}) for record in gone),
                ),
                expected_version=version,
            )

        await self._commit.apply(space, build, trigger="clearance:reread_requested")
        return claimed

    async def release_refusals(self, space: str, event_ids: Sequence[str]) -> int:
        """Retire claims a re-read could not hand on (#902): ``gone`` when the kept event left the
        ledger, else back to ``refused`` so the owner can ask again. Only still-``queued`` claims
        change; returns how many did."""
        if not event_ids:
            return 0
        released = 0
        decision_id = self._ids()

        async def build(version: int) -> ActivationDecision:
            nonlocal released
            deltas: list[Delta] = []
            for event_id in event_ids:
                record = await self._state.get(space, f"{REFUSALS_PREFIX}{event_id}")
                if record is None or record.value.get("status") != "queued":
                    continue
                kept = await self._ledger.get(space, event_id) is not None
                # The original refusal time stays: a release never extends the seven-day window.
                value = {**record.value, "status": "refused" if kept else "gone"}
                deltas.append(Delta(record.key, value))
            released = len(deltas)
            return decision(
                decision_id,
                rationale=f"released {released} clearance re-read claims the drain could not queue",
                basis=(BasisRef("clearance_reread", "runtime"),),
                deltas=tuple(deltas),
                expected_version=version,
            )

        await self._commit.apply(space, build, trigger="clearance:reread_released")
        return released

    async def queued_refusals(self, space: str) -> list[str]:
        """Replay work persisted before a crash but not yet committed as done."""
        return [
            record.key.removeprefix(REFUSALS_PREFIX)
            for record in await self._state.list(space, prefix=REFUSALS_PREFIX)
            if record.value.get("status") == "queued"
        ]

    async def recent_refusals(
        self, space: str, *, limit: int = RECENT_REFUSALS
    ) -> list[dict[str, Any]]:
        """The newest durable engine-clearance refusals of ``space``, oldest first (#559).

        Read from the committed ``ask_refusals/`` records, not from the in-memory tally, so the
        home screen's list survives a restart. Bounded to ``limit``; keys are the decision ULIDs,
        whose lexicographic order is their commit order.
        """
        records = await self._state.list(space, prefix=ASK_REFUSALS_PREFIX)
        newest = sorted(records, key=lambda record: record.key)[-limit:] if limit > 0 else []
        return [dict(record.value) for record in newest]

    async def intake_filters(self, space: str) -> tuple[IntakeFilter, ...]:
        return await self._filtering.active(space)

    async def hold(self, space: str, seq: int, message: Message, filter_id: str) -> HoldResult:
        return await self._filtering.hold(space, seq, message, filter_id)

    async def filter_report(self, space: str) -> list[dict[str, Any]]:
        return await self._filtering.report(space)

    async def lift_filter(
        self, space: str, filter_id: str, *, reread: int = 0
    ) -> FilterLift | None:
        return await self._filtering.lift(space, filter_id, reread=reread)

    async def unhandled(self, space: str) -> list[LedgerEntry]:
        """Accepted events a restart must still handle (``recovery``); no model call. Their
        import markers are noted as when they were recorded, so a replayed finish handled before
        its start can still open its session (#384)."""
        owed = await self._recovery.unhandled(space)
        for entry in owed:
            self._imports.note_recorded(entry.message, seq=entry.seq)
        return owed

    async def owed_continuations(self, space: str) -> list[ContinuationTrigger]:
        """The event ingestions ``space`` still owes from before a restart (#405 §2); no model call.

        Read from the durable per-event progress records, not from the ledger: an event whose
        early wake is out and whose ingestion has not committed yet is *handled* (so
        :meth:`unhandled` rightly leaves it alone) but not finished, and dropping it would lose the
        rest of an event the user is already waiting on. The Runtime queues each one after
        ``start`` has re-queued everything else, in event order.
        """
        return await self._recovery.owed_continuations(space)

    def resumed_dispatches(self) -> list[ResumedDispatch]:
        """The dispatches ``start`` re-queued after a restart; handed over once (#171)."""
        resumed, self._resumed = self._resumed, []
        return resumed

    async def mark_recovered(self, space: str, owed: Sequence[LedgerEntry]) -> None:
        """Move the space's recovery cursor past what is handled (``recovery``)."""
        await self._recovery.mark(space, owed)

    async def record_failure(
        self, trigger: Trigger, reason: str, *, permanent: bool, refusal: Refusal | None = None
    ) -> Applied:
        """Record a trigger the lanes gave up on; a failed import session is closed (plan §9.1)."""
        space, causation_id, correlation_id, ref = self._context(trigger)
        timer_key: str | None = None
        timer_version: int | None = None
        if permanent and isinstance(trigger, TimerTrigger):
            raw = trigger.payload.get("timer_key")
            timer_key = str(raw) if raw else None
            fired = trigger.payload.get("timer_version")
            timer_version = fired if isinstance(fired, int) else None
        decision_id = self._ids()
        extra: tuple[Delta, ...] = ()
        explain_basis: tuple[BasisRef, ...] = ()
        if isinstance(trigger, EventTrigger) and trigger.reread:
            # Do not bury an exhausted transient retry until a process restart: return
            # the original refusal to the owner-actionable pool, never auto-loop.
            record = await self._state.get(space, f"{REFUSALS_PREFIX}{trigger.message.id}")
            ref = f"reread:{trigger.message.id}"
            if record is not None and record.value.get("status") == "queued":
                next_value = (
                    {**record.value, "status": "done", "decision_id": decision_id}
                    if permanent
                    else {**record.value, "status": "refused", "at": self._clock().isoformat()}
                )
                extra = (Delta(record.key, next_value),)
                explain_basis = (
                    BasisRef(
                        "reread",
                        str(record.value.get("original_failure_id") or trigger.message.id),
                    ),
                    BasisRef(
                        "reread_request",
                        str(record.value.get("request_decision_id") or "unknown"),
                    ),
                )
        applied = await self._committer.record_failure(
            space,
            decision_id=decision_id,
            trigger=ref,
            reason=reason,
            timer_key=timer_key,
            timer_version=timer_version,
            causation_id=causation_id,
            correlation_id=correlation_id,
            extra=extra,
            explain_basis=explain_basis,
            refusal=refusal,
        )
        if permanent:
            import_id = self._import_of(trigger)
            if import_id:
                try:
                    await self._imports.fail(space, import_id, reason)
                except Exception:
                    logger.exception("core: could not close the failed import %s", import_id)
        return applied

    # ------------------------------------------------------------------ handle
    async def handle(
        self,
        trigger: Trigger,
        profile: Profile,
        *,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
    ) -> Handled:
        """Route one trigger to its handler; one commit per handle (plan §9.1 rule 1).

        Every model question asked on the way shows times in the space's zone (#668) and names
        the space, so an engine never carries one space's context into another's (#1199).
        """
        zone = USER_ZONE.set((await self._zones.get(trigger.space)).info())
        space = ASK_SPACE.set(trigger.space)
        try:
            # The Core's single handle boundary: every stage below hangs off this span, so a
            # slow execution can be read as one tree rather than a list of timings (#1530 §7).
            with self._profiler.span("core.handle", component=Component.CORE):
                return await self._route(trigger, profile, on_delta=on_delta)
        finally:
            ASK_SPACE.reset(space)
            USER_ZONE.reset(zone)

    async def _route(
        self,
        trigger: Trigger,
        profile: Profile,
        *,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> Handled:
        space = trigger.space
        match trigger:
            case EventTrigger(message=message, seq=seq, reread=True):
                return await self._event(space, message, seq, urgent=profile.urgent, reread=True)
            case EventTrigger(message=message, seq=seq):
                # Keep ordinary calls compatible with handlers wrapping this existing seam.
                return await self._event(space, message, seq, urgent=profile.urgent)
            case ContinuationTrigger():
                # #405: the rest of an event's ingestion, under the same lock as its intake, so a
                # continuation and the ordinary intake of a later event never interleave.
                async with self._ingest_lock(space).hold():
                    return await self._events.continue_ingest(trigger)

            case UserMessageTrigger(turn_id=turn_id, request=request, deadline=deadline):
                return await self._events.converse(
                    space,
                    turn_id,
                    request,
                    on_delta=on_delta if profile.stream else None,
                    deadline=deadline,
                )
            case TimerTrigger():
                if str(trigger.payload.get("kind", "")).startswith("mission."):
                    return await self._mission_operations.handle(
                        space, MissionOperation.model_validate(dict(trigger.payload))
                    )
                return await self._timer(trigger)
            case SurfaceChangedTrigger():
                return await self._surface_changed(trigger)
            case DispatchResultTrigger(dispatch_id=dispatch_id, result=result):
                async with self._ingest_lock(space).hold():
                    message_id = emitted_id(f"dispatch:{dispatch_id}", PPMA_MISSION_REPORTED)
                    message = mission_message(
                        dispatch_id, result, message_id=message_id, space=space, now=self._clock()
                    )
                    reported = await self._events.mission_report(
                        space, dispatch_id, result, message=message
                    )
                    handled = await self._events.after_entries(
                        space, reported, trigger=f"dispatch:{dispatch_id}"
                    )
                    if handled is not reported:
                        # A trim's commit must not drop the next mission the review queued.
                        handled = replace(handled, queued=(*reported.queued, *handled.queued))
                await self._committer.emit(
                    space,
                    PPMA_MISSION_REPORTED,
                    dict(message.payload),
                    correlation_id=dispatch_id,
                    message_id=message_id,
                )
                return handled
            case MissionMessageTrigger() as mission:
                # One inbound mission message is one handle: authorize it, apply only what it is
                # entitled to, and record the durable receipt in the same commit (§16, §12.2).
                handled = await self._mission_messages.handle(mission)
                if isinstance(mission.message.payload, MissionReportPayload) and (
                    mission.message.payload.dispatch_result_ref is not None
                ):
                    receipt = await self._mission_messages.receipt(
                        space,
                        mission.message.message_id,
                        sender_key="task:" + mission.message.task_id,
                        body_hash=body_digest(mission.message),
                    )
                    if receipt is not None and receipt.status is not SubmitStatus.REJECTED:
                        try:
                            return await self._review_mission(mission, handled, profile)
                        except Exception:
                            # Count only failures after entering Core review, never transport
                            # refusal or a racing snapshot read in the Host.
                            await self._mission_operations.handle(
                                space,
                                MissionOperation(
                                    kind="mission.review_failed",
                                    task_id=mission.message.task_id,
                                    attempt_id=mission.message.attempt_id,
                                ),
                            )
                            raise
                return handled
        raise TypeError(f"unhandled trigger type: {type(trigger).__name__}")

    async def _review_mission(
        self, trigger: MissionMessageTrigger, prior: Handled, profile: Profile
    ) -> Handled:
        """Replay durable staged results through the existing Ingestor/Worker review path."""
        key = (trigger.space, trigger.message.attempt_id or "")
        lock = self._mission_review_locks.setdefault(key, asyncio.Lock())
        self._mission_review_waiters[key] = self._mission_review_waiters.get(key, 0) + 1
        try:
            with self._profiler.span("core.mission_review", component=Component.CORE):
                async with lock:
                    return await self._review_mission_locked(trigger, prior, profile)
        finally:
            # The map is keyed by attempt, so without release it grows with every reviewed
            # result. The lock lives exactly as long as it has a holder or a waiter.
            remaining = self._mission_review_waiters[key] - 1
            if remaining:
                self._mission_review_waiters[key] = remaining
            else:
                del self._mission_review_waiters[key]
                self._mission_review_locks.pop(key, None)

    async def _review_mission_locked(
        self, trigger: MissionMessageTrigger, prior: Handled, profile: Profile
    ) -> Handled:
        """A crash or concurrent duplicate cannot ingest the same terminal result twice."""
        from ppma.core.mission_control.operations import RESULT_ADAPTER

        payload = trigger.message.payload
        assert isinstance(payload, MissionReportPayload)
        staged = await self._state.get(trigger.space, payload.dispatch_result_ref or "")
        if staged is None or staged.value.get("reviewed"):
            return prior
        result = RESULT_ADAPTER.validate_python(staged.value["result"])
        dispatch = await self._state.get(trigger.space, "dispatches/" + result.dispatch_id)
        if dispatch is None:
            raise ValueError("staged result has no committed dispatch")
        reviewed = prior
        if dispatch.value.get("status") not in ("completed", "failed", "cancelled"):
            reviewed = await self._route(
                DispatchResultTrigger(
                    trigger.space,
                    result.dispatch_id,
                    str(dispatch.value.get("decision_id", "")),
                    result,
                ),
                profile,
                on_delta=None,
            )
        settled = await self._mission_operations.handle(
            trigger.space,
            MissionOperation(
                kind="mission.reviewed",
                task_id=trigger.message.task_id,
                attempt_id=trigger.message.attempt_id,
                message_id=trigger.message.message_id,
            ),
        )
        deltas = (*reviewed.decision.deltas, *settled.decision.deltas)
        kind = reviewed.decision.kind
        if kind.value == "noop" and deltas:
            from ppma.core.decisions import DecisionKind

            kind = DecisionKind.UPDATE_STATE
        return replace(
            reviewed,
            decision=replace(reviewed.decision, kind=kind, deltas=deltas),
            applied=replace(reviewed.applied, version=settled.applied.version),
        )

    async def _event(
        self, space: str, message: Message, seq: int, *, urgent: bool, reread: bool = False
    ) -> Handled:
        # Every event, the session markers included, takes the space's ingest lock, so an open
        # and a close never interleave. The lock does not order them: a finish that gets it first
        # opens the session from the ledger itself (``Imports.finished``, #384). An event from an
        # urgent lane (a user waiting) is let in before queued background work (#688). A plain
        # app event on a non-urgent lane prepares outside the lock instead and is judged with
        # its burst: gate and extract in parallel, one jurisdiction per burst (#859).
        if not reread and not urgent and self._events.may_burst(message):
            return await self._events.ingest_burst(space, message, seq)
        async with self._ingest_lock(space).hold(urgent=urgent):
            if reread:
                return await self._events.ingest(space, message, reread=True)
            if message.type == IMPORT_STARTED:
                return await self._imports.started(space, message, seq=seq)
            if message.type == IMPORT_FINISHED:
                return await self._imports.finished(space, message, seq=seq)
            if message.type == COMMAND_OUTCOME:
                return await self._events.outcome(space, message)
            return await self._events.ingest(space, message)

    async def _timer(self, trigger: TimerTrigger) -> Handled:
        space = trigger.space
        kind = trigger.payload.get("kind")
        if kind == COMMAND_EXPIRY:
            async with self._ingest_lock(space).hold():
                return await self._timers.command_expiry(trigger)
        if kind == PLAN_STEP:
            async with self._command_lock(space):
                return await self._timers.plan_step(trigger)
        if kind == PLAN_END:
            async with self._command_lock(space):
                return await self._timers.plan_end(trigger)
        if kind == WORKER_IDLE:
            async with self._command_lock(space):
                return await self._timers.worker_idle(trigger)
        if kind == UNTIL:
            async with self._ingest_lock(space).hold():
                return await self._timers.until(trigger)
        if kind == IMPORT_IDLE:
            async with self._ingest_lock(space).hold():
                return await self._imports.idle(trigger)
        if kind == INTAKE_RESUME:
            async with self._ingest_lock(space).hold():
                return await self._events.resume(trigger)
        return await self._noop(
            space,
            f"timer {trigger.timer_id} has no v0 rule",
            trigger=f"timer:{trigger.timer_id}",
            basis=(BasisRef("timer", trigger.timer_id),),
        )

    async def _surface_changed(self, trigger: SurfaceChangedTrigger) -> Handled:
        space = trigger.space
        lock = self._command_lock(space)
        trigger_ref = f"surface:{trigger.version}"
        if lock.locked():
            # The running wake runs once more before it lets go of the lock, so a wake record
            # committed after its last round is not left behind. Flag and check happen with no
            # ``await`` between the holder's last check and its release.
            self._rewake.add(space)
            return await self._noop(space, JOINED_WAKE, trigger=trigger_ref)
        async with lock:
            handled: Handled | None = None
            queued: list[Handled] = []
            released: list[EventTrigger] = []
            mission_work = False
            rounds = 0
            # A trigger that joined counts as owed work: the holder may run past ``WAKE_ROUNDS``
            # for it, up to twice that, so a record flagged during the last round still runs.
            while rounds < WAKE_ROUNDS or (space in self._rewake and rounds < 2 * WAKE_ROUNDS):
                rounds += 1
                self._rewake.discard(space)
                with self._profiler.span("core.wake", component=Component.CORE):
                    result = await self._wake.run(space, trigger=trigger_ref)
                if result is None and space not in self._rewake:
                    break
                if result is not None:
                    queued.extend(result.dispatches())
                    released.extend(result.released)
                    # Like ``queued``/``released``: a control committed in an earlier round must
                    # still wake delivery, even when a later round has nothing to send (#1569 F1).
                    mission_work = mission_work or result.mission_work
                handled = result or handled
        # The lock is released before the NOOP commit: a trigger that arrives meanwhile takes the
        # lock and runs its own wake instead of joining one that has already ended.
        if handled is None:
            return await self._noop(space, NO_WAKE_DUE, trigger=trigger_ref)
        # Only the last round is returned; a dispatch an earlier round queued must still start.
        earlier = tuple(item for item in queued if item is not handled)
        if earlier:
            # An earlier round's lift is read again from here, not from its queued copy.
            earlier = tuple(replace(item, released=()) for item in earlier)
            handled = replace(handled, queued=earlier)
        if mission_work:
            handled = replace(handled, mission_work=True)
        return replace(handled, released=tuple(released)) if released else handled

    # ------------------------------------------------------------------ helpers
    async def _noop(
        self, space: str, rationale: str, *, trigger: str, basis: Sequence[BasisRef] = ()
    ) -> Handled:
        """Commit a NOOP decision: nothing changes, but the decision is on record (invariant 9),
        so ``explain`` answers for every id the Runtime and the activity board see."""
        decision_id = self._ids()

        async def build(version: int) -> ActivationDecision:
            return decision(decision_id, rationale=rationale, basis=basis, expected_version=version)

        return await self._commit.apply(space, build, trigger=trigger)

    # ------------------------------------------------------------------ missions (§16)

    async def get_mission_snapshot(
        self, space: str, task_id: str, *, min_revision: int | None = None
    ) -> SnapshotRead:
        """The authorized committed view of one mission task; reading executes nothing (§9)."""
        return await self._mission_messages.get_snapshot(space, task_id, min_revision=min_revision)

    async def mission_receipt(
        self, space: str, message_id: str, *, sender_key: str, body_hash: str | None = None
    ) -> SubmitReceipt | None:
        """The receipt already committed for one message, so a retry never commits twice (§9.1).

        ``body_hash`` is the digest of the message asking: the same id with different content is a
        conflict, answered without committing and without touching the committed receipt.
        """
        return await self._mission_messages.receipt(
            space, message_id, sender_key=sender_key, body_hash=body_hash
        )

    async def resume_missions(self, space: str) -> MissionResumption:
        """Survey the committed missions and resume them in one ordered commit (§17)."""
        return await self._mission_recovery.perform(space)

    async def _after_entries(self, space: str, handled: Handled, trigger: str) -> Handled:
        return await self._events.after_entries(space, handled, trigger=trigger)

    async def _owed_hooks(self, space: str, version: int, trigger: str) -> None:
        await self._events.owed(space, version=version, trigger=trigger)

    def _ingest_lock(self, space: str) -> UrgentFirstLock:
        return self._ingest_locks.setdefault(space, UrgentFirstLock(profiler=self._profiler))

    async def _let_urgent_in(self, space: str) -> None:
        await self._ingest_lock(space).let_urgent_in()

    def _command_lock(self, space: str) -> asyncio.Lock:
        return self._command_locks.setdefault(space, asyncio.Lock())

    @staticmethod
    def _context(trigger: Trigger) -> tuple[str, str | None, str | None, str]:
        match trigger:
            case EventTrigger(space=space, message=message):
                return space, message.id, message.correlation_id, message.id
            case ContinuationTrigger(space=space, event_id=event_id):
                # The event is the cause of its own continuation, so a failed one reads back to it.
                return space, event_id, None, event_id
            case UserMessageTrigger(space=space, turn_id=turn_id, request=request):
                return space, turn_id, request.correlation_id, turn_id
            case DispatchResultTrigger(space=space, dispatch_id=dispatch_id):
                return space, None, None, f"dispatch:{dispatch_id}"
            case TimerTrigger(space=space, timer_id=timer_id):
                return space, None, None, f"timer:{timer_id}"
            case SurfaceChangedTrigger(space=space, version=version):
                return space, None, None, f"surface:{version}"
            case MissionMessageTrigger(space=space, message=message):
                return space, None, None, f"mission:{message.message_id}"
        raise TypeError(f"unhandled trigger type: {type(trigger).__name__}")

    @staticmethod
    def _import_of(trigger: Trigger) -> str | None:
        if isinstance(trigger, EventTrigger) and trigger.message.type == IMPORT_FINISHED:
            return str(trigger.message.payload.get("import_id", "")) or None
        if isinstance(trigger, TimerTrigger) and trigger.payload.get("kind") == IMPORT_IDLE:
            return str(trigger.payload.get("import_id", "")) or None
        return None
