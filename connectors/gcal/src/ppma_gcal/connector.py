"""Google Calendar sensor/actuator over the shared App SDK and a durable sync cursor."""

import asyncio
import hashlib
import json
import re
import sqlite3
import uuid
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote

from ppma_bridge.connector_specs import IncompleteSync
from ppma_bridge.google.auth import AuthorizationError
from ppma_bridge.google.http import ProviderError
from ppma_bridge.sdk import AppRuntime, Clock, Refused, SystemClock, ToolCall
from ppma_bridge.sync import read_value, stable_id, write_value

from ppma_contracts.envelope import Message
from ppma_contracts.standard import CommandOutcomePayload, OutcomePath, OutcomeStatus
from ppma_gcal.api import CalendarAPI
from ppma_gcal.models import Block, BlockMove, CalendarEvent, FreeBusyRange, freebusy_fact

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class PendingEcho(Exception):
    """A write is visible upstream before its SDK outcome committed; retry this page later."""


class _InstallChanged(Exception):
    """A move to another PPMA install reset sensing while this sync was running."""


class CalendarConnector:
    """Own only this calendar; SDK owns policy, expiry, commands and outcome delivery."""

    def __init__(
        self,
        runtime: AppRuntime,
        api: CalendarAPI,
        *,
        clock: Clock | None = None,
    ) -> None:
        self.runtime = runtime
        self.api = api
        self.clock = clock or SystemClock()
        self._sync_lock = asyncio.Lock()
        with runtime.transaction() as conn:
            self.instance = read_value(conn, "gcal/instance") or uuid.uuid4().hex
            write_value(conn, "gcal/instance", self.instance)
            conn.execute(
                "CREATE TABLE IF NOT EXISTS gcal_seen "
                "(id TEXT, revision TEXT, PRIMARY KEY(id,revision))"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS gcal_current (id TEXT PRIMARY KEY, fact TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS gcal_pending "
                "(id TEXT PRIMARY KEY, record TEXT NOT NULL)"
            )
            # Every revision PPMA wrote, not only the latest: a sync may replay an older one
            # after the block moved again (#1001 F4). An install from before that rebuilds it.
            conn.execute(
                "CREATE TABLE IF NOT EXISTS gcal_writes "
                "(id TEXT, revision TEXT, command_id TEXT, PRIMARY KEY(id,revision))"
            )
            if sum(row[5] for row in conn.execute("PRAGMA table_info(gcal_writes)")) == 1:
                conn.execute("ALTER TABLE gcal_writes RENAME TO gcal_writes_one_revision")
                conn.execute(
                    "CREATE TABLE gcal_writes "
                    "(id TEXT, revision TEXT, command_id TEXT, PRIMARY KEY(id,revision))"
                )
                conn.execute(
                    "INSERT OR IGNORE INTO gcal_writes "
                    "SELECT id, revision, command_id FROM gcal_writes_one_revision"
                )
                conn.execute("DROP TABLE gcal_writes_one_revision")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS gcal_echoes "
                "(id TEXT, revision TEXT, outcome_id TEXT, PRIMARY KEY(id,revision))"
            )
            # The block as a move found it, kept until that move's outcome commits: recovery
            # cannot otherwise tell a user's edit made while the process was down from the
            # move's own write (#1001 F10).
            conn.execute(
                "CREATE TABLE IF NOT EXISTS gcal_moves "
                "(command_id TEXT PRIMARY KEY, baseline TEXT NOT NULL)"
            )
        self._generation = 0
        """Bumped by a move to another PPMA install; a sync that overlapped one is dropped and
        redone as the new install's first import (#1060)."""
        self._sync_generation = 0
        """The generation this running sync started with."""
        runtime.on_new_install(self._reset_sensing)
        runtime.reconcile("gcal.add_block")(self.reconcile)
        runtime.tool("gcal.add_block")(self.add_block)
        runtime.reconcile("gcal.move_block")(self.reconcile_move)
        runtime.tool("gcal.move_block")(self.move_block)
        runtime.resource("gcal://event/{id}")(self.resource)
        runtime.resource("gcal://freebusy/{start}/{end}")(self.freebusy)
        self._purge_decided_moves()

    def _reset_sensing(self, conn: sqlite3.Connection) -> None:
        """Linked to another PPMA install: its memory has none of this calendar (#1060).

        Runs inside the SDK's install-switch transaction, which also drops the old install's
        commands, outcomes and pending events. Everything that remembers what the old install
        was told is cleared, so the next sync is the first full import again: the sync token,
        the seen revisions, the current facts, the retry queue and the write/echo bookkeeping
        all belong to that import. Only ``gcal/instance`` is kept: it is pure local identity,
        not sensing. The generation bump makes a sync that is mid-read discard its result
        instead of committing it over the reset.
        """
        self._generation += 1
        for table in (
            "gcal_seen",
            "gcal_current",
            "gcal_pending",
            "gcal_writes",
            "gcal_echoes",
            "gcal_moves",
        ):
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM kv WHERE key=?", ("gcal/cursor",))

    def _ensure_current(self) -> None:
        """Abort a sync whose install was switched while it was reading."""
        if self._generation != self._sync_generation:
            raise _InstallChanged

    def upstream_id(self, command_id: str) -> str:
        """Google accepts base32hex event ids; a command always addresses the same one."""
        return "ppma" + hashlib.sha256(f"{self.instance}:{command_id}".encode()).hexdigest()[:40]

    def _receipt(self, command_id: str, record: dict[str, Any]) -> dict[str, str]:
        """Record the revision PPMA wrote; an older receipt for the same event stays."""
        event = self._event(record)
        with self.runtime.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO gcal_writes VALUES (?,?,?)",
                (event.id, event.revision, command_id),
            )
        return {"upstream_id": event.id, "revision": event.revision}

    @staticmethod
    def _event(record: dict[str, Any]) -> CalendarEvent:
        try:
            return CalendarEvent.model_validate(record)
        except ValueError as exc:
            raise ProviderError(502, "Google Calendar returned an invalid event.") from exc

    async def add_block(self, call: ToolCall) -> Any:
        block = Block.model_validate(call.args)
        identifier = self.upstream_id(call.command_id)
        body = {
            **block.record(),
            "id": identifier,
            "extendedProperties": {
                "private": {
                    "ppma_command": call.command_id,
                    "ppma_instance": self.instance,
                }
            },
        }
        try:
            record = await self.api.insert(body)
        except AuthorizationError as exc:
            # A revoked or refused grant is an explained no-write, not a retried request the
            # provider keeps rejecting (#1001).
            raise Refused(
                "Google Calendar authorization was refused; no block was created."
            ) from exc
        except ProviderError as exc:
            if exc.status not in {409, 500, 502, 503, 504}:
                raise
            # A lost insert response is not permission to insert again. Reconcile by the
            # command-derived provider id, including a provider's duplicate-id response.
            try:
                record = await self.api.get(identifier)
            except AuthorizationError as refused:
                # The insert's fate is unknown and the grant now refuses reads, so the outcome
                # cannot be verified; say so instead of raising a bare authorization error (#1001).
                raise ProviderError(
                    502,
                    "Google Calendar authorization was refused;"
                    " the created block could not be verified.",
                ) from refused
        if record.get("id") != identifier or not block.matches(record):
            raise ProviderError(502, "Calendar could not verify the requested block.")
        return self._receipt(call.command_id, record)

    def owned(self, record: dict[str, Any]) -> bool:
        """Whether this install created the record: only its own blocks may be moved (#1001)."""
        extended = record.get("extendedProperties", {})
        private = extended.get("private") if isinstance(extended, dict) else None
        return isinstance(private, dict) and private.get("ppma_instance") == self.instance

    async def move_block(self, call: ToolCall) -> Any:
        """Move one block this install created; another's event is refused before any write."""
        move = BlockMove.model_validate(call.args)
        # One mover at a time with syncs: a sync that read the PATCH before the receipt committed
        # would report PPMA's own move as a user edit (#1001 F1).
        async with self._sync_lock:
            # A move that succeeded keeps its baseline until the SDK commits its outcome, so
            # decided rows are swept here too, not only at startup or on recovery (#1001 F16).
            self._purge_decided_moves()
            try:
                current = await self.api.get(move.upstream_id)
            except AuthorizationError as exc:
                # A revoked scope is an explained no-write, never a silent retry (#1001).
                raise Refused(
                    "Google Calendar authorization was refused; nothing was moved."
                ) from exc
            except ProviderError as exc:
                # A block deleted before the move starts answers 404 or 410 depending on the
                # provider; that is an explained no-write outcome, not a bare provider error
                # (#1001 F17).
                if exc.status not in {404, 410}:
                    raise
                raise Refused("The Calendar block no longer exists; nothing was moved.") from exc
            if not self.owned(current):
                raise Refused("Only a block PPMA created can be moved.")
            etag = current.get("etag")
            if not isinstance(etag, str) or not etag:
                # Without an etag the PATCH would be unconditional, and a concurrent edit would be
                # overwritten and then recorded as this move's own write (#1001 F11).
                raise Refused("The Calendar block has no revision to move safely.")
            self._remember_move(call.command_id, current)
            read_back = False
            try:
                record = await self.api.update(move.upstream_id, move.record(), etag=etag)
            except AuthorizationError as exc:
                # Google rejects a refused write before applying it, so this is a no-write too;
                # a read-back here would only repeat the same refusal (#1001).
                raise Refused(
                    "Google Calendar authorization was refused; nothing was moved."
                ) from exc
            except ProviderError as exc:
                if exc.status == 412:
                    # The block changed after the read: the user's edit wins, nothing is moved.
                    raise Refused(
                        "The Calendar block changed while the move was prepared; nothing was moved."
                    ) from exc
                if exc.status not in {404, 409, 500, 502, 503, 504}:
                    raise
                # A lost update response is not permission to move again: a retried move leaves
                # the same instants, so read the state and verify the effect instead (#1001).
                try:
                    record = await self.api.get(move.upstream_id)
                except AuthorizationError as refused:
                    # The PATCH's fate is unknown and the grant refuses the read-back, so the
                    # effect cannot be verified; an explained failure beats a bare 401 (#1001).
                    raise ProviderError(
                        502,
                        "Google Calendar authorization was refused;"
                        " the move could not be verified.",
                    ) from refused
                except ProviderError as missing:
                    if missing.status not in {404, 410}:
                        raise
                    # The block went away around the write, so neither its instants nor its
                    # revision can be verified; say so instead of surfacing a bare 404 (#1001 F13).
                    raise Refused(
                        "The Calendar block was deleted while it was moved; it cannot be verified."
                    ) from missing
                read_back = True
            if record.get("id") != move.upstream_id or not move.matches(record):
                raise ProviderError(502, "Calendar could not verify the moved block.")
            if read_back and self._changed_beyond_times(current, record):
                # The move applied, but the read-back also carries an edit made while the response
                # was lost. Recording its revision as this command's write would hide that edit
                # from sync; leave it unreceipted and sync reports the change (#1001 F9).
                event = self._event(record)
                return {"upstream_id": event.id, "revision": event.revision}
            return self._receipt(call.command_id, record)

    async def reconcile_move(self, command: Message) -> CommandOutcomePayload:
        move = BlockMove.model_validate(command.payload)
        # The same serialization as a live move: a sync between this read and its receipt would
        # otherwise report PPMA's own move as a user edit (#1001 F8).
        async with self._sync_lock:
            self._purge_decided_moves()
            try:
                record = await self.api.get(move.upstream_id)
            except AuthorizationError:
                # Reconciliation cannot read under a revoked grant; the interrupted move stays
                # unexplained as a bare exception unless it is reported as an outcome (#1001).
                return CommandOutcomePayload(
                    status=OutcomeStatus.FAILED,
                    path=OutcomePath.AUTO,
                    detail=(
                        "Interrupted Calendar move could not be verified because Google Calendar"
                        " authorization was refused; it was not repeated."
                    ),
                )
            except ProviderError as exc:
                # A deleted event answers 404 or 410 depending on the provider (#1001 F15).
                if exc.status not in {404, 410}:
                    raise
                return CommandOutcomePayload(
                    status=OutcomeStatus.FAILED,
                    path=OutcomePath.AUTO,
                    detail="Interrupted Calendar move's block was not found; it was not repeated.",
                )
            if not self.owned(record):
                return CommandOutcomePayload(
                    status=OutcomeStatus.FAILED,
                    path=OutcomePath.AUTO,
                    detail=(
                        "Interrupted Calendar move's block was not created by PPMA;"
                        " it was not repeated."
                    ),
                )
            if not move.matches(record):
                return CommandOutcomePayload(
                    status=OutcomeStatus.FAILED,
                    path=OutcomePath.AUTO,
                    detail=(
                        "Interrupted Calendar move is not visible at its new time;"
                        " it was not repeated."
                    ),
                )
            if self._changed_since_prepared(command.id, record):
                # The moved block also carries an edit made while the process was down: its
                # revision is the user's, not this command's, so it stays a sync fact
                # (#1001 F9, F10).
                event = self._event(record)
                return CommandOutcomePayload(
                    status=OutcomeStatus.EXECUTED,
                    path=OutcomePath.AUTO,
                    result={"upstream_id": event.id, "revision": event.revision},
                )
            return CommandOutcomePayload(
                status=OutcomeStatus.EXECUTED,
                path=OutcomePath.AUTO,
                result=self._receipt(command.id, record),
            )

    def _remember_move(self, command_id: str, record: dict[str, Any]) -> None:
        """Keep the block as the move found it, before the write it might not see the end of."""
        with self.runtime.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO gcal_moves VALUES (?,?)",
                (command_id, json.dumps(record)),
            )

    def _forget_move(self, command_id: str) -> None:
        """The move's outcome is committed, so its baseline is no longer needed."""
        with self.runtime.transaction() as conn:
            conn.execute("DELETE FROM gcal_moves WHERE command_id=?", (command_id,))

    def _purge_decided_moves(self) -> None:
        """Drop the baselines of moves whose outcome is committed (#1001 F14).

        A handler must not forget its own baseline: between its return and the SDK committing the
        outcome there is a crash window, and the outcome is what makes a baseline unnecessary. So
        the row outlives the handler and this sweep, which can see the outcome, removes it. The
        crash window then either has its outcome (nothing to recover) or its baseline and a
        recovery that decides the same way again.
        """
        with self.runtime.transaction() as conn:
            waiting = [row[0] for row in conn.execute("SELECT command_id FROM gcal_moves")]
        for command_id in waiting:
            if self.runtime.recorded_outcome(str(command_id)) is not None:
                self._forget_move(str(command_id))

    def _changed_since_prepared(self, command_id: str, record: dict[str, Any]) -> bool:
        """Whether a read-back carries an edit made after the move was prepared (#1001 F9, F10).

        The record the move read before its PATCH is the sharper baseline: it also holds fields
        sensing does not carry (description, location), so a user's edit of those made while the
        process was down is still recognised. Without one the last sensed fact is all recovery
        has.
        """
        with self.runtime.transaction() as conn:
            row = conn.execute(
                "SELECT baseline FROM gcal_moves WHERE command_id=?", (command_id,)
            ).fetchone()
        if row is not None:
            return self._changed_beyond_times(json.loads(row[0]), record)
        return self._sensed_since_changed(record)

    @staticmethod
    def _changed_beyond_times(before: dict[str, Any], after: dict[str, Any]) -> bool:
        """Whether a read-back differs from the pre-write record in more than its times.

        The provider's bookkeeping (``etag``, ``updated``, ``sequence``) changes with every write;
        anything else that moved while the response was lost is someone's edit (#1001 F9). The
        instants are the move's own, but the rest of each time field is not: a time zone changed
        without changing the instant is still an edit (#1001 F12).
        """
        return CalendarConnector._apart_from_times(before) != CalendarConnector._apart_from_times(
            after
        )

    @staticmethod
    def _apart_from_times(record: dict[str, Any]) -> dict[str, Any]:
        """The record without the provider's bookkeeping or the instants a move sets."""
        apart = {
            key: value
            for key, value in record.items()
            if key not in {"etag", "updated", "sequence"}
        }
        for edge in ("start", "end"):
            value = apart.get(edge)
            if isinstance(value, dict):
                apart[edge] = {key: item for key, item in value.items() if key != "dateTime"}
        return apart

    def _sensed_since_changed(self, record: dict[str, Any]) -> bool:
        """Whether a read-back carries an edit the last sensed fact did not hold (#1001 F9, F10).

        Recovery only knows the block as sensing last saw it, and a move changes nothing but the
        times; a title, status or recurrence that no longer matches is someone else's change, so
        the revision is not recorded as this command's write. Without a sensed fact nothing can
        be ruled out, and the receipt stands: the alternative would turn every move into a user
        edit.
        """
        event = self._event(record)
        with self.runtime.transaction() as conn:
            row = conn.execute("SELECT fact FROM gcal_current WHERE id=?", (event.id,)).fetchone()
        if row is None:
            return False
        before = json.loads(row[0])
        fact = event.fact()
        # Every sensed field a move leaves alone; the times it sets are not compared here.
        unchanged = ("title", "status", "recurrence")
        return any(fact[field] != before.get(field) for field in unchanged)

    async def reconcile(self, command: Message) -> CommandOutcomePayload:
        # The same serialization as the write itself: a sync that read the upstream revision
        # before this receipt committed would report PPMA's write as a user edit (#1001 F8).
        async with self._sync_lock:
            try:
                record = await self.api.get(self.upstream_id(command.id))
            except AuthorizationError:
                # Reconciliation cannot read under a revoked grant; report an outcome rather than
                # letting a bare authorization error abort the recovery (#1001).
                return CommandOutcomePayload(
                    status=OutcomeStatus.FAILED,
                    path=OutcomePath.AUTO,
                    detail=(
                        "Interrupted Calendar write could not be verified because Google Calendar"
                        " authorization was refused; it was not repeated."
                    ),
                )
            except ProviderError as exc:
                # A deleted event answers 404 or 410 depending on the provider, as it does for
                # an interrupted move (#1001 F15, F18).
                if exc.status not in {404, 410}:
                    raise
                return CommandOutcomePayload(
                    status=OutcomeStatus.FAILED,
                    path=OutcomePath.AUTO,
                    detail="Interrupted Calendar write was not found; it was not repeated.",
                )
            if not Block.model_validate(command.payload).matches(record):
                return CommandOutcomePayload(
                    status=OutcomeStatus.FAILED,
                    path=OutcomePath.AUTO,
                    detail="Interrupted Calendar write differs upstream; it was not repeated.",
                )
            return CommandOutcomePayload(
                status=OutcomeStatus.EXECUTED,
                path=OutcomePath.AUTO,
                result=self._receipt(command.id, record),
            )

    async def resource(self, uri: str) -> Any:
        record = self._event(await self.api.get(uri.removeprefix("gcal://event/")))
        return {"text": json.dumps(record.fact()), "mime_type": "application/json"}

    async def freebusy(self, uri: str) -> Any:
        """Busy windows in one bounded range, with the gaps between them inferred free (#1001).

        Only the selected calendar is read. A refused or unreadable answer raises rather than
        returning an empty list: the caller must not mistake an unavailable calendar for a free
        afternoon, and no busy window may be guessed at.
        """
        parts = uri.removeprefix("gcal://freebusy/").split("/")
        if len(parts) != 2:
            raise ValueError("availability URI needs a start and an end")
        try:
            window = FreeBusyRange(
                start=unquote(parts[0]),
                end=unquote(parts[1]),
            )
        except ValueError as exc:
            raise ValueError("invalid availability window") from exc
        answer = await self.api.freebusy(window.start.isoformat(), window.end.isoformat())
        try:
            fact = freebusy_fact(
                answer,
                calendar_id=self.api.calendar_id,
                window=window,
                now=self.clock.now(),
            )
        except ValueError as exc:
            raise ProviderError(502, "Calendar free/busy could not be read.") from exc
        return {"text": json.dumps(fact), "mime_type": "application/json"}

    def _echo(self, record: dict[str, Any], event: CalendarEvent) -> Message | None:
        extended = record.get("extendedProperties", {})
        private = extended.get("private", {}) if isinstance(extended, dict) else {}
        if not isinstance(private, dict):
            return None
        command_id = private.get("ppma_command")
        if not isinstance(command_id, str) or private.get("ppma_instance") != self.instance:
            return None
        with self.runtime.transaction() as conn:
            receipts = conn.execute(
                "SELECT revision, command_id FROM gcal_writes WHERE id=?", (event.id,)
            ).fetchall()
        for revision, writer in receipts:
            if str(revision) == event.revision:
                # Every revision PPMA wrote has a receipt, so a replay of an older one is still
                # its own echo; the receipt names the command whose outcome it belongs to
                # (#1001 F4, F7).
                outcome = self.runtime.recorded_outcome(str(writer))
                if outcome is None:
                    raise PendingEcho
                return outcome
        if receipts:
            # PPMA wrote this event, but never this revision: the user changed it. Its effect
            # may look like the add's (a recurring or tentative block keeps title and instants),
            # and it still has to become a fact.
            return None
        command = self.runtime.known_command(command_id)
        if command is None or event.id != self.upstream_id(command_id):
            return None
        outcome = self.runtime.recorded_outcome(command_id)
        if outcome is None:
            raise PendingEcho
        # An insert can commit upstream while both its response and reconciliation fail.
        # Only the exact command-derived event and matching effect can be its echo.
        return outcome if Block.model_validate(command.payload).matches(record) else None

    async def sync(self) -> bool:
        """Advance the cursor only with the page's facts/outbox; stable ids survive restart."""
        async with self._sync_lock:
            self._sync_generation = self._generation
            try:
                retry_records, retry_errors = await self._retry_records()
                for _ in range(2):  # One expired-token reset, never an unbounded full-sync loop.
                    self._ensure_current()
                    with self.runtime.transaction() as conn:
                        cursor = read_value(conn, "gcal/cursor") or None
                    try:
                        await self._pages(cursor, retry_records)
                        with self.runtime.transaction() as conn:
                            pending = conn.execute("SELECT 1 FROM gcal_pending LIMIT 1").fetchone()
                        if retry_errors:
                            status = retry_errors[0].status
                            raise IncompleteSync(
                                "Calendar retained-record refresh failed "
                                f"(HTTP {status}); queued for retry.",
                                status=status,
                            )
                        if pending:
                            raise IncompleteSync("Calendar has invalid records queued for retry.")
                        self._ensure_current()
                        return True
                    except PendingEcho:
                        return False
                    except IncompleteSync:
                        raise
                    except ProviderError as exc:
                        if exc.status != 410 or cursor is None:
                            raise
                        self._ensure_current()
                        with self.runtime.transaction() as conn:
                            write_value(conn, "gcal/cursor", "")
                return False
            except _InstallChanged:
                # The new install's first import starts over on the next sync.
                return False

    async def _retry_records(self) -> tuple[list[dict[str, Any]], list[ProviderError]]:
        with self.runtime.transaction() as conn:
            pending = conn.execute(
                "SELECT id,record FROM gcal_pending ORDER BY rowid LIMIT 25"
            ).fetchall()
        result = []
        errors = []
        for identifier, value in pending:
            raw = json.loads(value)
            upstream_id = raw.get("id")
            if isinstance(upstream_id, str) and re.fullmatch(r"[a-zA-Z0-9_-]+", upstream_id):
                try:
                    raw = await self.api.get(upstream_id)
                except ProviderError as exc:
                    if exc.status in {404, 410}:
                        # This is an individual event GET, not a sync-token request.
                        with self.runtime.transaction() as conn:
                            conn.execute("DELETE FROM gcal_pending WHERE id=?", (identifier,))
                        continue
                    if exc.status == 429:
                        raise
                    errors.append(exc)
                    continue
            result.append(raw)
        return result, errors

    async def _pages(self, cursor: str | None, retry_records: list[dict[str, Any]]) -> None:
        page: str | None = None
        present: set[str] = set()
        pages: set[str] = set()
        while True:
            answer = await self.api.changes(cursor, page)
            records = answer.get("items", [])
            if not isinstance(records, list) or any(not isinstance(item, dict) for item in records):
                raise ProviderError(502, "Calendar returned an invalid sync page.")
            # A malformed individual event is retained for retry without wedging the page.
            # Structural page/continuation failures and uncommitted echoes still fail closed.
            items = []
            pending_changes: dict[str, str | None] = {}
            for raw in [*retry_records, *records]:
                try:
                    event = self._event(raw)
                except ProviderError:
                    encoded = json.dumps(raw, sort_keys=True)
                    identifier = raw.get("id")
                    if not isinstance(identifier, str) or not identifier:
                        identifier = "invalid-" + hashlib.sha256(encoded.encode()).hexdigest()
                    else:
                        present.add(identifier)
                    pending_changes[identifier] = encoded
                    continue
                pending_changes[event.id] = None
                items.append((event, self._echo(raw, event)))
                present.add(event.id)
            retry_records = []
            following = answer.get("nextPageToken")
            next_cursor = answer.get("nextSyncToken")
            if (following is not None and not isinstance(following, str)) or (
                following is None and (not isinstance(next_cursor, str) or not next_cursor)
            ):
                raise ProviderError(502, "Calendar did not return a valid sync continuation.")
            if following is not None:
                if not following or following in pages:
                    raise ProviderError(502, "Calendar repeated a sync page.")
                pages.add(following)
            self._ensure_current()
            with self.runtime.transaction() as conn:
                for identifier, pending_value in pending_changes.items():
                    if pending_value is None:
                        conn.execute("DELETE FROM gcal_pending WHERE id=?", (identifier,))
                    else:
                        conn.execute(
                            "INSERT OR REPLACE INTO gcal_pending VALUES (?,?)",
                            (identifier, pending_value),
                        )
                for event, outcome in items:
                    seen = conn.execute(
                        "INSERT OR IGNORE INTO gcal_seen VALUES (?,?)", (event.id, event.revision)
                    ).rowcount
                    conn.execute(
                        "INSERT OR REPLACE INTO gcal_current VALUES (?,?)",
                        (event.id, json.dumps(event.fact())),
                    )
                    if outcome is not None:
                        conn.execute(
                            "INSERT OR REPLACE INTO gcal_echoes VALUES (?,?,?)",
                            (event.id, event.revision, outcome.id),
                        )
                    successful_echo = outcome is not None and outcome.payload.get("status") in {
                        "executed",
                        "modified",
                    }
                    if seen and not successful_echo:
                        type_ = "gcal.write_verified" if outcome else "gcal.event_changed"
                        fact = event.fact()
                        if outcome:
                            fact["command_id"] = outcome.causation_id
                        self.runtime.queue_event(
                            conn,
                            type_,
                            fact,
                            [f"gcal://event/{event.id}"],
                            occurred_at=event.updated or self.clock.now(),
                            causation_id=outcome.causation_id if outcome else None,
                            message_id=stable_id(
                                self.instance + type_,
                                event.id,
                                event.revision,
                                event.updated or EPOCH,
                            ),
                        )
                if following is None:
                    if cursor is None:
                        self._missing(conn, present)
                    assert isinstance(next_cursor, str)
                    write_value(conn, "gcal/cursor", next_cursor)
            if following is None:
                return
            page = following

    def _missing(self, conn: sqlite3.Connection, present: set[str]) -> None:
        for identifier, value in conn.execute("SELECT id,fact FROM gcal_current").fetchall():
            fact = json.loads(value)
            if identifier in present or fact["status"] in {"cancelled", "unavailable"}:
                continue
            revision = hashlib.sha256(f"{fact['revision']}:not-visible".encode()).hexdigest()
            fact.update(
                status="unavailable",
                revision=revision,
                reason="not visible after a full Calendar sync",
            )
            self.runtime.queue_event(
                conn,
                "gcal.event_changed",
                fact,
                occurred_at=self.clock.now(),
                message_id=stable_id(self.instance, identifier, revision, EPOCH),
            )
            conn.execute(
                "INSERT OR REPLACE INTO gcal_current VALUES (?,?)", (identifier, json.dumps(fact))
            )
