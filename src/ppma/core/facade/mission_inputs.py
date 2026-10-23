"""Register a committed ledger event as mission input for the routes that match it (§6.3).

The protocol has a delivery half — a durable outbox row that Host renders and sends — but no
producer: nothing in Core ever turned a committed ledger event into a ``MissionInput``. This module
is that producer, and it is deliberately the only one. For one space it reads the delivering
routes, bounds each route's next batch with the pure helpers in
:mod:`ppma.core.mission_control.inputs`, matches the committed ledger events against each route's
matcher with the pure predicate in :mod:`ppma.core.mission_control.routes`, and records the result
in ONE mission commit:

* one :class:`~ppma.core.mission_control.models.MissionInput` per ``(task, event, kind)``, keyed by
  ``keys.input_record_key`` so overlapping routes and repeated passes converge on the same record;
* one :class:`~ppma.core.mission_control.models.MissionInputAttempt` per LIVE assignment, keyed by
  the binding the task runs now — with no live assignment the logical input stays pending and
  nothing is sent, which is what makes a pause buffer input instead of racing it (§6.2);
* one :class:`~ppma.core.mission_control.models.MissionOutbox` of kind
  :attr:`~ppma.core.mission_control.models.OutboxKind.EVENT_INPUT` per delivery, whose ``body`` is
  the real ``CoreToMission`` carrying ``EventInputPayload`` — Host re-renders it with
  ``parse_mission_message`` and BLOCKS anything that is not a committed Core -> Missions message
  (§9, §14.3), so it is built with the protocol models and hashed with ``body_digest``.

Every write is one commit, so a crash can never leave a registered input without its outbox row (or
the other way round), and the scan cursor only moves in the same commit that records what it
scanned. Idempotency is deduplication on the composed key, never on a timestamp: a second pass over
the same events finds its window empty, or finds the input already committed, and writes nothing.

The pass is stricter than restart recovery about which routes it serves, on purpose: recovery
re-arms a scan for ``committed`` routes too, because re-arming is idempotent, while registering
input for a route that is not installed yet would advance its cursor past events that the later
install must still scan. :attr:`MissionRoute.delivering` — "may still register or deliver new
input" — is the model's own answer to this question, so it is the one used here, plus the grant
expiry every delivery is bound by (§10.1).

Nothing here calls a model, writes through a second storage path, or reads raw app data: the input
is one already-committed ledger message, and the models are the committed records Core owns.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from ppma.common.mission_protocol import (
    CoreToMission,
    EventInputPayload,
    InputPhase,
    RouteRef,
    body_digest,
)
from ppma.core.decisions import StaleDecision
from ppma.core.facade.mission_messages import MissionCommitter
from ppma.core.mission_control import inputs, keys, routes
from ppma.core.mission_control.models import (
    InputDisposition,
    MissionAttempt,
    MissionInput,
    MissionInputAttempt,
    MissionOutbox,
    MissionRecord,
    MissionRoute,
    MissionScan,
    MissionTask,
    OutboxKind,
    parse_mission_record,
)
from ppma.core.mission_control.plan import MissionCommit
from ppma.storage.ports.read import EventLedgerReader, LedgerEntry, StateReader
from ppma_contracts.envelope import Kind

__all__ = ["INPUT_KIND", "MissionInputRegistration", "RegistrationResult"]

TRIGGER = "mission.registration"
"""The provenance trigger of every commit this pass makes."""

ACTOR = "epistemic.commit"
"""The committing component; registration is a mechanical Core step, not a peer's assertion."""

BASIS = ("handoff-2026-10-22 §14.1", "ADR-0044 §6.3")
"""The documents these decisions implement, recorded as each commit's basis."""

INPUT_KIND = "event"
"""The one kind a ledger event registers as; ``delivery_key``/``input_key`` embed it."""

_ATTEMPTS = 3
"""How many times one pass is re-decided after a lost CAS before the conflict is raised."""


@dataclass(frozen=True, slots=True)
class RegistrationResult:
    """What one registration pass recorded, for a caller's report; it authorizes nothing.

    A version with no inputs and no deliveries means the pass found nothing new: no commit was
    made, so the space did not move.
    """

    version: int = 0
    inputs: tuple[str, ...] = ()
    """The canonical ``MissionInput`` record keys this pass registered."""
    deliveries: tuple[str, ...] = ()
    """The outbox message ids this pass queued, one per live assignment."""
    scans: tuple[str, ...] = ()
    """The route ids whose scan record this pass wrote or advanced."""


@dataclass(frozen=True, slots=True)
class _Records:
    """One read of a space's committed mission records, split by the identity each key names."""

    tasks: Mapping[str, MissionTask]
    routes: Mapping[str, MissionRoute]
    scans: Mapping[str, MissionScan]
    attempts: Mapping[str, MissionAttempt]
    inputs: Mapping[str, MissionInput]


@dataclass(slots=True)
class _Match:
    """One committed event that at least one delivering route matched, with those routes."""

    entry: LedgerEntry
    task: MissionTask
    routes: list[MissionRoute]


def _boundary_of(route: MissionRoute, scans: Mapping[str, MissionScan]) -> int:
    """The committed sequence a route's scan starts from, never a freshly read ledger head."""
    scan = scans.get(route.route_id)
    return scan.boundary if scan is not None else route.start_sequence


def _delivering(records: _Records, *, now: datetime) -> tuple[MissionRoute, ...]:
    """The routes that may register input now, in the committed-boundary order recovery uses.

    ``delivering`` is INSTALLED/ACTIVE only, and an expired route is skipped as it is in recovery:
    a subscription may not outlive the grant that authorized it (§10.1). Committed-but-not-
    installed routes are deliberately NOT served here (see the module docstring).
    """
    live = [
        route
        for route in records.routes.values()
        if route.delivering and (route.expires_at is None or route.expires_at > now)
    ]
    live.sort(key=lambda route: (_boundary_of(route, records.scans), route.route_id))
    return tuple(live)


def _pending(inputs_by_key: Mapping[str, MissionInput], task_id: str) -> int:
    """How many inputs of one task are still open, for the per-task materialization cap (§15)."""
    return sum(1 for item in inputs_by_key.values() if item.task_id == task_id and item.open)


def _live_attempt(
    task: MissionTask, attempts: Mapping[str, MissionAttempt]
) -> MissionAttempt | None:
    """The attempt this task may deliver to now, or ``None`` when nothing may be sent.

    Three things must hold together, and each is a committed fact rather than a guess: the task is
    bound to a pair, the attempt that pair names is still live (``unknown`` counts as possibly
    live), and the task's own lifecycle/execution may receive live input at all. The last gate is
    :func:`ppma.core.mission_control.inputs.joins_live`, the same rule that decides whether a fresh
    route joins live delivery — a task committed as ``pausing`` records input as pending and sends
    nothing (§6.2).
    """
    binding = task.binding
    if binding is None or not inputs.joins_live(task.lifecycle, task.execution):
        return None
    attempt = attempts.get(binding.attempt_id)
    if attempt is None or not attempt.live:
        return None
    if attempt.task_id != task.task_id or attempt.dispatch_id != binding.dispatch_id:
        return None
    return attempt


class MissionInputRegistration:
    """Turn committed ledger events into mission input and durable send intents, per space.

    ``committer`` is the Core's one mission commit path, ``state`` the committed-record reader and
    ``ledger`` the ledger port. A pass is serialized per space in this process and is CAS-tokened by
    the space version, so two callers cannot both register the same event.
    """

    def __init__(
        self,
        committer: MissionCommitter,
        state: StateReader,
        ledger: EventLedgerReader,
        *,
        ids: Callable[[], str],
        clock: Callable[[], datetime],
    ) -> None:
        self._committer = committer
        self._state = state
        self._ledger = ledger
        self._ids = ids
        self._clock = clock
        self._locks: dict[str, asyncio.Lock] = {}

    async def register(self, space: str) -> RegistrationResult:
        """Register everything one space's delivering routes may scan right now.

        A pass with nothing new commits nothing, so calling it again over the same events is a
        no-op that leaves the space version, the cursor and every count exactly where they were.
        """
        async with self._lock(space):
            return await self._register(space)

    async def _register(self, space: str) -> RegistrationResult:
        """Decide a plan from committed state, then publish it, re-deciding on a lost CAS."""
        for attempt in range(_ATTEMPTS):
            version = await self._state.version(space)
            records = await self._read(space)
            plan, result = await self._plan(space, records, now=self._clock())
            if plan is None:
                return replace(result, version=version)
            try:
                committed = await self._committer.commit_mission(
                    space,
                    plan,
                    trigger=TRIGGER,
                    actor=ACTOR,
                    basis=BASIS,
                    expected_version=version,
                )
            except StaleDecision:
                if attempt == _ATTEMPTS - 1:
                    raise
                continue
            return replace(result, version=committed.version)
        raise AssertionError("unreachable: the retry loop always returns or raises")

    # ---------------------------------------------------------------- planning

    async def _plan(
        self, space: str, records: _Records, *, now: datetime
    ) -> tuple[MissionCommit | None, RegistrationResult]:
        """The one commit this pass may make, or ``None`` when it has nothing to record."""
        head = await self._ledger.head(space)
        matches: dict[str, _Match] = {}
        scans: dict[str, MissionScan] = {}
        for route in _delivering(records, now=now):
            task = records.tasks.get(route.task_id)
            # An input belongs to a task Core actually committed and has not finished: a route
            # left behind by a completed or removed task must not create undeliverable input.
            if task is None or not task.alive:
                continue
            scan = records.scans.get(route.route_id)
            created = scan is None
            if scan is None:
                # The first scan fixes the boundary at the ledger head this pass observes and
                # starts replaying at the route's committed start_sequence (§6.3). A route
                # installed with no backfill has the two equal, so its first batch is empty and
                # only the scan record is written.
                scan = MissionScan(
                    route_id=route.route_id,
                    task_id=task.task_id,
                    route_revision=route.route_revision,
                    boundary=head,
                    cursor=route.start_sequence,
                    backfill_until=head,
                    unregistered=0,
                    backlog_since=None,
                    live_joined=False,
                    updated_at=now,
                )
            window = inputs.scan_window(
                head, scan.cursor, room=inputs.scan_room(_pending(records.inputs, task.task_id))
            )
            if window.empty:
                if created:
                    # A route with nothing to replay still gets its scan persisted: the boundary
                    # it fixes is the record of what the install covered, and the replay state
                    # (caught up, joined live) is part of it.
                    scans[route.route_id] = self._scanned(
                        scan, route=route, entries=(), head=head, task=task, now=now
                    )
                continue
            entries = await self._ledger.read(space, after=window.after, limit=window.limit)
            for entry in entries:
                facts = routes.facts_of(entry.message)
                # Only a fact is registerable input: a command is an intent addressed to an app,
                # and delivering one to a Mission as an observed event would invent a fact (§6.3).
                if facts.kind is not Kind.EVENT:
                    continue
                if not routes.matcher_matches(route.matcher, facts):
                    continue
                key = keys.input_record_key(task.task_id, entry.message.id, INPUT_KIND)
                found = matches.get(key)
                if found is None:
                    matches[key] = _Match(entry=entry, task=task, routes=[route])
                elif route.route_id not in {known.route_id for known in found.routes}:
                    found.routes.append(route)
            scans[route.route_id] = self._scanned(
                scan, route=route, entries=entries, head=head, task=task, now=now
            )

        written_inputs: list[MissionInput] = []
        written_attempts: list[MissionInputAttempt] = []
        intents: list[MissionOutbox] = []
        input_keys: list[str] = []
        delivery_ids: list[str] = []
        for key, match in matches.items():
            # Deduplicate on the composed key, never on a timestamp: an input this space already
            # holds is left exactly as it is, so a rescan cannot duplicate a record or a send.
            if key in records.inputs:
                continue
            attempt = _live_attempt(match.task, records.attempts)
            binding = (
                None
                if attempt is None
                else keys.binding_key(attempt.owner_epoch, attempt.dispatch_id, attempt.attempt_id)
            )
            written_inputs.append(
                MissionInput(
                    task_id=match.task.task_id,
                    event_id=match.entry.message.id,
                    input_kind=INPUT_KIND,
                    ledger_seq=match.entry.seq,
                    route_refs=tuple(sorted(route.route_id for route in match.routes)),
                    phase=InputPhase.RECEIVED,
                    disposition=InputDisposition.NONE,
                    assignment=binding,
                    registered_at=now,
                    updated_at=now,
                )
            )
            input_keys.append(key)
            if attempt is None or binding is None:
                continue
            message_id = self._ids()
            outbox = self._intent(
                space=space,
                task=match.task,
                entry=match.entry,
                attempt=attempt,
                routes_in=match.routes,
                message_id=message_id,
                now=now,
            )
            intents.append(outbox)
            delivery_ids.append(message_id)
            written_attempts.append(
                MissionInputAttempt(
                    input_key=keys.input_key(match.entry.message.id, INPUT_KIND),
                    task_id=match.task.task_id,
                    binding=binding,
                    owner_epoch=attempt.owner_epoch,
                    dispatch_id=attempt.dispatch_id,
                    attempt_id=attempt.attempt_id,
                    send_message_id=message_id,
                    phase=InputPhase.RECEIVED,
                    created_at=now,
                )
            )

        written: tuple[MissionRecord, ...] = (
            *scans.values(),
            *written_inputs,
            *written_attempts,
        )
        if not written and not intents:
            return None, RegistrationResult()
        return (
            MissionCommit(records=written, intents=tuple(intents)),
            RegistrationResult(
                inputs=tuple(input_keys),
                deliveries=tuple(delivery_ids),
                scans=tuple(sorted(scans)),
            ),
        )

    def _scanned(
        self,
        scan: MissionScan,
        *,
        route: MissionRoute,
        entries: Sequence[LedgerEntry],
        head: int,
        task: MissionTask,
        now: datetime,
    ) -> MissionScan:
        """The scan record after this batch: cursor by what was scanned, replay by what is left.

        The cursor advances by exactly the entries read (the batch is bounded, so a backlog is
        drained over several passes); ``backfill_until`` stays at the install boundary until the
        replay is caught up, ``live_joined`` says whether the task may receive live input now, and
        ``unregistered`` counts what this batch did not reach.
        """
        cursor = entries[-1].seq if entries else scan.cursor
        caught_up = cursor >= scan.boundary
        unregistered = max(0, head - cursor)
        backlog_since = scan.backlog_since
        if unregistered and backlog_since is None:
            backlog_since = now
        elif not unregistered:
            backlog_since = None
        return scan.model_copy(
            update={
                "route_revision": route.route_revision,
                "cursor": cursor,
                "backfill_until": None if caught_up else scan.boundary,
                "unregistered": unregistered,
                "backlog_since": backlog_since,
                "live_joined": caught_up and inputs.joins_live(task.lifecycle, task.execution),
                "updated_at": now,
            }
        )

    def _intent(
        self,
        *,
        space: str,
        task: MissionTask,
        entry: LedgerEntry,
        attempt: MissionAttempt,
        routes_in: list[MissionRoute],
        message_id: str,
        now: datetime,
    ) -> MissionOutbox:
        """The durable send intent for one input; ``body`` is the message Host will deliver.

        The body is the dumped ``CoreToMission`` itself, never an internal summary: the delivery
        path re-renders it with ``parse_mission_message`` and blocks anything that is not a
        committed Core -> Missions message (§9, §14.3). Its hash is ``body_digest`` of the same
        message, so the hash names exactly the bytes that were delivered.
        """
        ordered = sorted(routes_in, key=lambda route: route.route_id)
        message = CoreToMission(
            message_id=message_id,
            space=space,
            task_id=task.task_id,
            owner_epoch=attempt.owner_epoch,
            task_revision=task.task_revision,
            dispatch_id=attempt.dispatch_id,
            attempt_id=attempt.attempt_id,
            occurred_at=now,
            type="event.input",
            payload=EventInputPayload(
                delivery_key=keys.delivery_key(task.task_id, entry.message.id, INPUT_KIND),
                routes=tuple(
                    RouteRef(route_id=route.route_id, route_revision=route.route_revision)
                    for route in ordered
                ),
                event_id=entry.message.id,
                ledger_seq=entry.seq,
                input_kind=INPUT_KIND,
                work_key=task.work_key,
            ),
        )
        return MissionOutbox(
            message_id=message_id,
            task_id=task.task_id,
            kind=OutboxKind.EVENT_INPUT,
            body=message.model_dump(mode="json"),
            body_hash=body_digest(message),
            owner_epoch=attempt.owner_epoch,
            dispatch_id=attempt.dispatch_id,
            attempt_id=attempt.attempt_id,
            # Egress rechecks the *route* a send names, and one row can name several matched
            # routes. Only a single-route input can carry that one id honestly; every route is
            # still recorded in required_refs and in the input's own route_refs.
            route_id=ordered[0].route_id if len(ordered) == 1 else None,
            input_key=keys.input_key(entry.message.id, INPUT_KIND),
            required_refs=tuple(keys.route_key(route.route_id) for route in ordered),
            created_at=now,
            updated_at=now,
        )

    # ---------------------------------------------------------------- reads

    async def _read(self, space: str) -> _Records:
        """Every readable mission record in ``space``, indexed by the identity its key names."""
        tasks: dict[str, MissionTask] = {}
        routes: dict[str, MissionRoute] = {}
        scans: dict[str, MissionScan] = {}
        attempts: dict[str, MissionAttempt] = {}
        items: dict[str, MissionInput] = {}
        for stored in await self._state.list(space, prefix=keys.MISSION_PREFIX):
            try:
                record = parse_mission_record(stored.key, stored.value)
            except ValueError:
                # An unreadable record is absent, never trusted (the same rule the message
                # handlers apply): registering against a half-understood route could deliver
                # input nobody authorized.
                continue
            if isinstance(record, MissionTask):
                tasks[record.task_id] = record
            elif isinstance(record, MissionRoute):
                routes[record.route_id] = record
            elif isinstance(record, MissionScan):
                scans[record.route_id] = record
            elif isinstance(record, MissionAttempt):
                attempts[record.attempt_id] = record
            elif isinstance(record, MissionInput):
                items[keys.input_record_key(record.task_id, record.event_id, record.input_kind)] = (
                    record
                )
        return _Records(tasks=tasks, routes=routes, scans=scans, attempts=attempts, inputs=items)

    def _lock(self, space: str) -> asyncio.Lock:
        """The per-space lock that keeps two registration passes from racing one scan."""
        lock = self._locks.get(space)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[space] = lock
        return lock
