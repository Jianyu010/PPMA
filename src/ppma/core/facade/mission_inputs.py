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
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from pydantic import ValidationError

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
    OutboxState,
    parse_mission_record,
)
from ppma.core.mission_control.plan import MissionCommit
from ppma.core.mission_control.registration import RegistrationResult
from ppma.storage.ports.read import EventLedgerReader, LedgerEntry, StateReader
from ppma_contracts.envelope import Kind

__all__ = ["INPUT_KIND", "MissionInputRegistration", "RegistrationResult"]

logger = logging.getLogger(__name__)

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


class _PendingSends:
    """One pass's pending ``event.input`` sends, keyed by task and input, listed at most once.

    The outbox is the one mission family that grows with every delivery, so a pass does not read it
    with the other families; it is read here, lazily, and only when a route matched an event that
    was already registered — the one case where an existing send has to change. A route replaying N
    registered events must not pay N full scans, so the first lookup lists the prefix once and the
    rest are dict hits (§15).

    The key is ``(task_id, input_key)`` rather than the input key alone: ``input_key`` names the
    event and the input kind, and deliberately omits the task (the task-scoped identity is the
    ``MissionInput``'s own record key). Two tasks whose routes match one event therefore have two
    pending rows with the same ``input_key``, and a lookup that ignored the task could rewrite the
    wrong task's send.

    Only a send that has not left yet is indexed. ``sent_at`` is stamped by the sender at the one
    moment a message can have reached the inbox — a receipt, a receipt refusal and a failed
    transport call all set it — so a row carrying it names bytes a Mission may already have seen.
    Re-rendering those bytes under the same ``message_id`` would make one id mean two different
    messages, and a receiver that dedupes on the id keeps the first one anyway (§12.1). Such a row
    is left exactly as it was sent; only the input's own record learns the new route.

    ``BLOCKED`` rows are indexed too when they never left: a send refused at egress (its route was
    withdrawn or expired) was blocked by the *authorization*, not by anything the Mission said, so
    a later route covering the same event revives it instead of leaving an input nobody will ever
    deliver (§6.3). A row that left and was then blocked is not revivable this way — the bytes are
    fixed — and stays blocked.
    """

    def __init__(self, state: StateReader, space: str) -> None:
        self._state = state
        self._space = space
        self._by_key: dict[tuple[str, str], MissionOutbox] | None = None

    async def find(self, task_id: str, input_key: str) -> MissionOutbox | None:
        """The send for one task's input that may still be rewritten, or ``None``."""
        if self._by_key is None:
            self._by_key = {}
            for stored in await self._state.list(self._space, prefix=keys.OUTBOX_PREFIX):
                try:
                    record = parse_mission_record(stored.key, stored.value)
                except ValueError:
                    continue
                if (
                    isinstance(record, MissionOutbox)
                    and record.state in (OutboxState.PENDING, OutboxState.BLOCKED)
                    and record.sent_at is None
                    and record.kind is OutboxKind.EVENT_INPUT
                    and record.input_key is not None
                ):
                    # The first one wins: one task registers one input per event and kind, so a
                    # second live row for the same pair could only be a leftover.
                    self._by_key.setdefault((record.task_id, record.input_key), record)
        return self._by_key.get((task_id, input_key))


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


def _rewidened_body(send: MissionOutbox, routes: Sequence[MissionRoute]) -> dict[str, Any]:
    """The column updates that re-render ``send``'s body to name ``routes`` as well.

    The body is the message the Host actually delivers, and the provenance a Mission reads to see
    which subscription brought the work in, so the row's ``required_refs`` and the body's own
    ``routes`` have to name the same set: widening only the row would deliver a message that
    contradicts it. Rendering from the committed body, rather than from scratch, keeps every other
    field — the message id, the delivery key, the event facts — exactly as the first pass wrote it.

    A body that does not parse is delivered nowhere, because the sender BLOCKS anything that is not
    a committed Core → Missions message, so there is nothing worth rewriting and the row is left
    alone rather than rewritten into a shape nothing else understands.
    """
    try:
        wire = CoreToMission.model_validate(send.body)
    except ValidationError:
        logger.warning(
            "outbox %s holds a body that is not a Core to Missions message; not widening it",
            send.message_id,
        )
        return {}
    if not isinstance(wire.payload, EventInputPayload):
        return {}
    named = {ref.route_id: ref for ref in wire.payload.routes}
    named.update(
        {
            route.route_id: RouteRef(route_id=route.route_id, route_revision=route.route_revision)
            for route in routes
        }
    )
    payload = wire.payload.model_copy(
        update={"routes": tuple(named[route_id] for route_id in sorted(named))}
    )
    rendered = wire.model_copy(update={"payload": payload})
    return {"body": rendered.model_dump(mode="json"), "body_hash": body_digest(rendered)}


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
        # Inputs this pass already planned per task: the open-input cap is per task, so two
        # delivering routes must share one budget instead of each taking a full room (§15).
        planned: dict[str, int] = {}
        # The outbox, listed at most once and only if a route widens an existing input: a route
        # replaying N registered events must not pay N scans of a family that grows forever.
        sends = _PendingSends(self._state, space)
        blocked = 0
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
            # The read window is a batch bound, NOT the materialization budget. An entry this pass
            # cannot materialize may still widen an input it already holds or revive a blocked
            # send, and neither spends room; bounding the read by the room would stop the widening
            # and revival §6.3 promises exactly when the cap is full, which is the state those
            # sends are in (§15). The room is spent per entry below, and the batch stops before
            # the first key it cannot materialize.
            window = inputs.scan_window(head, scan.cursor, room=inputs.PENDING_CAP)
            room = inputs.scan_room(
                _pending(records.inputs, task.task_id) + planned.get(task.task_id, 0)
            )
            if created:
                # Say what the subscription can do once, when it is first seen: a route installed
                # with a backfill has a non-empty window, so hanging this off the idle branch would
                # leave exactly the routes that scan something unreported.
                inert = routes.requires_labels(route.matcher)
                if inert:
                    # Fail-closed is the right answer, but an authorized subscription that can
                    # never fire must not be silent: no ledger event carries flow labels (§6.3).
                    logger.warning(
                        "route %s requires flow labels, which no ledger event carries; it can "
                        "never register input",
                        route.route_id,
                    )
                elif routes.excludes_on_labels(route.matcher):
                    # The opposite failure, and the dangerous one: this route does fire, and its
                    # exception never subtracts, so it registers what it was told to skip. Reported
                    # only for a route that can fire: an inert one registers nothing either way.
                    logger.warning(
                        "route %s excepts on flow labels, which no ledger event carries; the "
                        "exception never applies, so the route registers more than it was "
                        "authorized to",
                        route.route_id,
                    )
            if window.empty:
                # Nothing to scan at all (the cursor is already at the head). This is the only way
                # the window can be empty now: a full cap no longer empties it, because the batch
                # may still carry widenings, so it is reported below instead.
                if created:
                    # A route with nothing to replay still gets its scan persisted: the boundary
                    # it fixes is the record of what the install covered, and the replay state
                    # (caught up, joined live) is part of it.
                    scans[route.route_id] = self._scanned(
                        scan, route=route, entries=(), head=head, task=task, now=now
                    )
                continue
            entries = await self._ledger.read(space, after=window.after, limit=window.limit)
            # What this batch actually examined. The cursor moves by this, never by what was read,
            # so an entry stopped at for want of room is retried by the next pass instead of being
            # skipped over (§15).
            consumed: list[LedgerEntry] = []
            capped = False
            for entry in entries:
                facts = routes.facts_of(entry.message)
                # Only a fact is registerable input: a command is an intent addressed to an app,
                # and delivering one to a Mission as an observed event would invent a fact (§6.3).
                if facts.kind is Kind.EVENT and routes.matcher_matches(route.matcher, facts):
                    key = keys.input_record_key(task.task_id, entry.message.id, INPUT_KIND)
                    found = matches.get(key)
                    if found is None:
                        if key not in records.inputs:
                            # A held input is already counted by ``_pending``: only an event this
                            # pass would materialize for the first time spends the budget.
                            if room <= 0:
                                capped = True
                                break
                            room -= 1
                            planned[task.task_id] = planned.get(task.task_id, 0) + 1
                        matches[key] = _Match(entry=entry, task=task, routes=[route])
                    elif route.route_id not in {known.route_id for known in found.routes}:
                        found.routes.append(route)
                consumed.append(entry)
            if capped:
                # The cap is full and this pass met an event it could not materialize: reported,
                # never retried in a loop — only settling an input makes room (§15).
                blocked += 1
            if created or consumed:
                scans[route.route_id] = self._scanned(
                    scan, route=route, entries=consumed, head=head, task=task, now=now
                )

        written_inputs: list[MissionInput] = []
        written_attempts: list[MissionInputAttempt] = []
        widened_sends: list[MissionOutbox] = []
        intents: list[MissionOutbox] = []
        input_keys: list[str] = []
        delivery_ids: list[str] = []
        for key, match in matches.items():
            # Deduplicate on the composed key, never on a timestamp: a rescan cannot duplicate a
            # record or a send. A held input is not simply left alone, though — a route that
            # matched later still authorizes it (§6.3), and only the scan would remember that.
            held = records.inputs.get(key)
            if held is not None:
                widened, send = await self._widened(held, match, sends=sends, now=now)
                if widened is not None:
                    written_inputs.append(widened)
                    input_keys.append(key)
                if send is not None:
                    widened_sends.append(send)
                    delivery_ids.append(send.message_id)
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
            *widened_sends,
        )
        if not written and not intents:
            return None, RegistrationResult(blocked=blocked)
        return (
            MissionCommit(records=written, intents=tuple(intents)),
            RegistrationResult(
                inputs=tuple(input_keys),
                deliveries=tuple(delivery_ids),
                scans=tuple(sorted(scans)),
                blocked=blocked,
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
        """The scan record after this batch: cursor by what it took, replay by what is left.

        The cursor advances by exactly the entries the batch examined, which is a prefix of what it
        read: a batch that stops for want of room ends on the last entry it took, so the event it
        could not admit is retried by the next pass instead of being stepped over (§15).
        The batch is bounded, so a backlog is drained over several passes; ``backfill_until`` stays
        at the install boundary until the replay is caught up, ``live_joined`` says whether the task
        may receive live input now, and ``unregistered`` counts what this batch did not reach.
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

    async def _widened(
        self,
        held: MissionInput,
        match: _Match,
        *,
        sends: _PendingSends,
        now: datetime,
    ) -> tuple[MissionInput | None, MissionOutbox | None]:
        """The held input — and its send while it has not left — rewritten for a later route.

        A route installed after an input was registered still authorizes that input: the same
        committed event matches it now. Recording that only in the scan would leave the input's
        own ``route_refs``, the send's ``required_refs`` and the delivered body's own ``routes``
        naming routes that may since have been retired or expired; egress rechecks the routes a
        send names, so the deduped input could then never be delivered even though a live route
        covers it (§6.3, §10.1).

        The body is re-rendered, not just the row: the Host delivers the body, and a Mission reads
        the authorizing routes out of it, so leaving it naming only the routes that matched first
        would deliver a message that contradicts its own row.

        Two things are deliberately not rewritten. A send that already left (``sent_at`` set) keeps
        its bytes: the id may have been seen, so re-rendering it would change what one id means,
        and the input's wider record is the honest place to say who else authorized it (§12.1). A
        send that was blocked at egress never left, so it is revived rather than left behind — the
        refusal was about the authorization, and the matched route is a fresh one (§6.3).

        One input and one send stay one input and one send: nothing is written when every matched
        route is already recorded, which is what makes a repeated pass a no-op.
        """
        added = sorted({route.route_id for route in match.routes} - set(held.route_refs))
        if not added:
            return None, None
        route_refs = tuple(sorted({*held.route_refs, *added}))
        widened = held.model_copy(update={"route_refs": route_refs, "updated_at": now})
        send = await sends.find(held.task_id, keys.input_key(held.event_id, held.input_kind))
        if send is None:
            return widened, None
        required = tuple(sorted({*send.required_refs, *(keys.route_key(one) for one in added)}))
        revived: dict[str, Any] = (
            {"state": OutboxState.PENDING, "blocked_cause": None, "next_due_at": now}
            if send.state is OutboxState.BLOCKED
            else {}
        )
        rewidened = send.model_copy(
            update={
                # The one id a send may carry is honest only while exactly one route backs it.
                "route_id": send.route_id if len(route_refs) == 1 else None,
                "required_refs": required,
                "updated_at": now,
                **revived,
                **_rewidened_body(send, match.routes),
            }
        )
        return widened, rewidened

    # ---------------------------------------------------------------- reads

    async def _read(self, space: str) -> _Records:
        """The five record families a pass decides from, read one prefix each (§6.3).

        Only these are listed. The mission namespace also holds outbox rows, receipts, controls,
        decision requests, quota and locks — one row per delivery, forever, in the outbox case —
        and a pass that parsed all of it would pay for the space's whole mission history on every
        wake. A pass needs routes and scans to know what to read, tasks and attempts to know what
        may receive input, and existing inputs for the dedupe key and the open-input cap; nothing
        else can change its answer.
        """
        tasks = await self._read_each(
            space, keys.TASKS_PREFIX, MissionTask, lambda one: one.task_id
        )
        routes = await self._read_each(
            space, keys.ROUTES_PREFIX, MissionRoute, lambda one: one.route_id
        )
        scans = await self._read_each(
            space, keys.SCANS_PREFIX, MissionScan, lambda one: one.route_id
        )
        attempts = await self._read_each(
            space, keys.ATTEMPTS_PREFIX, MissionAttempt, lambda one: one.attempt_id
        )
        items = await self._read_each(
            space,
            keys.INPUTS_PREFIX,
            MissionInput,
            lambda one: keys.input_record_key(one.task_id, one.event_id, one.input_kind),
        )
        return _Records(tasks=tasks, routes=routes, scans=scans, attempts=attempts, inputs=items)

    async def _read_each[Record: MissionRecord](
        self,
        space: str,
        prefix: str,
        kind: type[Record],
        index: Callable[[Record], str],
    ) -> dict[str, Record]:
        """One prefix, parsed, keyed by ``index``; an unreadable record is absent, never trusted.

        The same rule the message handlers apply: registering against a half-understood route
        could deliver input nobody authorized, so a record that does not parse cannot participate.
        """
        found: dict[str, Record] = {}
        for stored in await self._state.list(space, prefix=prefix):
            try:
                record = parse_mission_record(stored.key, stored.value)
            except ValueError:
                continue
            if isinstance(record, kind):
                found[index(record)] = record
        return found

    def _lock(self, space: str) -> asyncio.Lock:
        """The per-space lock that keeps two registration passes from racing one scan."""
        lock = self._locks.get(space)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[space] = lock
        return lock
