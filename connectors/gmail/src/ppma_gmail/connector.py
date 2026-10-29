"""Read-only Gmail full/history sync, with stable IDs and atomic outbox/cursor commits.

Besides the mail itself, the connector reports who holds each thread as ``app.holder`` (ADR-0039):
one thread is ``gmail://thread/<threadId>`` and is closed when it is archived (INBOX gone from
every message) or trashed, so a mail Worker retires (ADR-0041 point 8). A reply or a read is an
ordinary delta, never a close, and silence is never one. The report is sent once per state change:
a small per-thread memory of the last payload keeps later syncs silent.

A mail that reads as coursework also yields one ``gmail.assignment_notice`` (``education``): the
task, its course and every deadline candidate, with nothing guessed and nothing written back to
Gmail. It is keyed by thread and task, so the same assignment is reported once and a later mail
that moves its deadline is one change (#1003).
"""

import asyncio
import json
import sqlite3
import uuid
from datetime import datetime
from typing import Any

from ppma_bridge.connector_specs import IncompleteSync
from ppma_bridge.google.http import ProviderError
from ppma_bridge.sdk import AppRuntime, Clock, SystemClock
from ppma_bridge.sync import read_value, stable_id, write_value

from ppma_gmail import education, reconcile, state
from ppma_gmail.api import GmailAPI
from ppma_gmail.history import History, parse
from ppma_gmail.models import Mail

SKIPPED = frozenset({"SENT", "DRAFT", "TRASH", "SPAM"})


def _cursor(value: Any) -> str:
    if not isinstance(value, str) or not value.isascii() or not value.isdigit():
        raise ProviderError(502, "Gmail returned an invalid history cursor.")
    return value


def _stored(value: Any) -> dict[str, Any] | None:
    """A stored assignment payload, or ``None`` when it is unreadable (so it is reported again)."""
    if not isinstance(value, str):
        return None
    try:
        parsed = json.loads(value)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _due_at(payload: dict[str, Any]) -> str | None:
    """The instant a stored payload settled, if it settled one."""
    due = payload.get("due")
    at = due.get("at") if isinstance(due, dict) else None
    return at if isinstance(at, str) else None


def _days(payload: dict[str, Any]) -> tuple[tuple[int, int], ...]:
    """Every month/day the payload's deadline statements can name, whatever they left open.

    An unresolved statement still names a day (``Nov 3``, ``03/11/2026``), so a later mail that
    moves it is a change even though neither mail settles an instant (#1886).
    """
    days: set[tuple[int, int]] = set()
    for candidate in payload.get("due_candidates") or ():
        if not isinstance(candidate, dict):
            continue
        for day in candidate.get("days") or ():
            if isinstance(day, list) and len(day) == 2:
                days.add((int(day[0]), int(day[1])))
    return tuple(sorted(days))


def _assignment_state(payload: dict[str, Any]) -> tuple[Any, ...]:
    """What makes an assignment what it is: the per-mail identity and evidence are not part of it.

    ``upstream_id``, ``received_at`` and the sentences a deadline was read from change with every
    mail that says the same thing, so a reminder would otherwise look like a change (#1886). The
    days come with the instant, so a mail that names a day without settling a time still differs
    from one that names another day.
    """
    return (
        payload.get("thread_id"),
        payload.get("course"),
        payload.get("task"),
        _days(payload),
        _due_at(payload),
        _clocks(payload),
    )


def _clocks(payload: dict[str, Any]) -> tuple[str, ...]:
    """The times of day the payload wrote for a day it leaves unsettled, as written.

    A clock the mail wrote and never turned into an instant is not the same statement as one
    naming the day alone: it may be a correction, so it is part of what an assignment now says,
    and neither a restatement nor an older mail's instant may replace it (#1886 F19, F20).
    """
    clocks: list[str] = []
    for candidate in payload.get("due_candidates") or ():
        if not isinstance(candidate, dict):
            continue
        clock = candidate.get("clock")
        if isinstance(clock, str) and clock and candidate.get("at") is None:
            clocks.append(clock)
    return tuple(sorted(clocks))


def _when(payload: dict[str, Any]) -> datetime | None:
    """When the mail behind a stored payload arrived, when that is readable."""
    value = payload.get("received_at")
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def _refines(previous: dict[str, Any], content: dict[str, Any]) -> bool:
    """Whether an older mail settles a day the stored state only names, and nothing else.

    A snapshot lists newer mail first, so a terse reminder can be stored before the complete
    notice it repeats. That older notice may fill in the day the later one left open, but it never
    moves a deadline and never overrides an instant already settled (#1886).
    """
    settled, current = _due_at(previous), _due_at(content)
    if current is None:
        return False  # An older mail that settles nothing has nothing to add.
    # The newer mail may have moved the deadline or corrected a clock into something the mail
    # never settles: only a day left open for its year or its numeric order is the older mail's
    # to fill in, the same rule `_restates` applies (#1886 F18).
    ambiguous = previous.get("ambiguous")
    reason = ambiguous.get("reason") if isinstance(ambiguous, dict) else None
    if reason not in (None, "year", "date_order"):
        return False
    if settled is not None and (len(settled) != 10 or not current.startswith(settled)):
        # A stored instant is as precise as this assignment gets, and another day is not a
        # refinement: the older mail is history the newer one has already replaced.
        return False
    days = _days(previous)
    if len(days) != 1 or (int(current[5:7]), int(current[8:10])) not in days:
        # Only a state that names exactly one day has a day left for the older mail to fill in.
        # A mail that also moved the deadline names the day it moved from and the day it moved to,
        # so the older mail's day is always among them and membership alone would undo the move
        # (#1886 F20).
        return False
    if _clocks(previous):
        # The newer mail wrote a time of day it never turned into an instant: the instant the
        # older mail settles is the very time the newer one corrected (#1886 F19).
        return False
    return (
        previous.get("thread_id"),
        previous.get("course"),
        previous.get("task"),
    ) == (content.get("thread_id"), content.get("course"), content.get("task"))


def _restates(previous: dict[str, Any], content: dict[str, Any]) -> bool:
    """Whether ``content`` says the same assignment, the same day, as ``previous`` said."""
    if _assignment_state(previous) == _assignment_state(content):
        return True
    settled = previous.get("due")
    if not isinstance(settled, dict):
        return False
    # Only a day that leaves the year or a numeric order open is the earlier day restated. A clock
    # the mail never turns into an instant, a conflict, or no date at all is the mail's own state,
    # and reporting it must not be skipped (#1886 F13).
    ambiguous = content.get("ambiguous")
    reason = ambiguous.get("reason") if isinstance(ambiguous, dict) else None
    if reason not in (None, "year", "date_order"):
        return False
    # The same day with less precision: a reminder naming only the day. A mail that settles
    # another instant, or another day, is a move, and keeping the earlier instant must not
    # swallow it.
    at = _due_at(content)
    earlier = _due_at(previous)
    if at is not None and not (len(at) == 10 and earlier is not None and earlier.startswith(at)):
        return False
    if _clocks(content):
        return False  # A time this mail wrote and never settled is a correction, not a repeat.
    return _assignment_state(previous) == _assignment_state({**content, "due": settled})


def _same_words(wanted: set[str], other: set[str]) -> bool:
    """Whether two task slugs name one assignment: one contains the other's words, and what the
    longer adds is not a number that tells two tasks apart ("Problem Set 3" vs "Problem Set 4").

    Course words are taken out before this (#1279 review F3): a course number names the course,
    and "CS 101 Quiz" and "CS 101 Quiz 2" are two assignments.
    """
    if not wanted or not other:
        return False
    if wanted <= other:
        differing = other - wanted
    elif other <= wanted:
        differing = wanted - other
    else:
        return False
    return not any(char.isdigit() for word in differing for char in word)


def _task_words(slug: str, course: str | None) -> set[str]:
    """A task slug without its course's words, so the course never decides a fold.

    "CS 101 Problem Set 3" and a reply's "Problem Set 3" name one assignment, and the added "101"
    names the course rather than another task (#1279 review F2, F3).
    """
    words = set(slug.split())
    if course:
        words -= set(education.task_slug(course).split())
    return words


def _keeps_identity(previous: dict[str, Any], content: dict[str, Any]) -> dict[str, Any]:
    """``content`` with the identity the thread's assignment already has, when the mail says it.

    A reply that repeats the task without the course ("Re: Problem Set 3") is the same
    assignment, so it must not erase the course it was first reported with (#1279 review F5):
    the stored course is what tells a later task of another course in the same thread apart, and
    a course-less reply that dropped it would let that task fold onto this one again. Nor may it
    rewrite the task to its shorter wording, which would report a change that changed nothing and
    lose the course from the task's text (#1279 review F6): a mail whose task words, once the
    course is out, are the stored ones keeps the task and evidence the assignment already has.
    The same holds for a restatement that adds a non-numeric modifier ("— revised", "reminder"):
    the fold reads it as the same assignment, so the stored task stays and the mail reports
    nothing (#1279 review F8).
    """
    stored_course = previous.get("course")
    course = stored_course if isinstance(stored_course, str) else None
    if content.get("course") is None and course is not None:
        content = {**content, "course": course}
    mine = _task_words(education.task_slug(str(content.get("task") or "")), course)
    theirs = _task_words(education.task_slug(str(previous.get("task") or "")), course)
    if mine and content.get("task") != previous.get("task") and _same_words(mine, theirs):
        return {
            **content,
            "task": previous.get("task"),
            "task_evidence": previous.get("task_evidence"),
        }
    return content


class _InstallChanged(Exception):
    """A move to another PPMA install reset sensing while this sync was running."""


class GmailConnector:
    """Only this authenticated mailbox is visible; SDK owns north transport and resources."""

    def __init__(self, runtime: AppRuntime, api: GmailAPI, clock: Clock | None = None) -> None:
        self.runtime, self.api = runtime, api
        self.clock = clock or SystemClock()
        self._lock = asyncio.Lock()
        with runtime.transaction() as conn:
            self.instance = read_value(conn, "gmail/instance") or uuid.uuid4().hex
            write_value(conn, "gmail/instance", self.instance)
            # Durable IDs are intentionally retained: an expired-history full snapshot must
            # not emit old mail again. A history-window TTL would break that guarantee.
            conn.execute("CREATE TABLE IF NOT EXISTS gmail_seen (id TEXT PRIMARY KEY)")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS gmail_pending (id TEXT PRIMARY KEY, code INTEGER)"
            )
            # An install from before thread state has seen mail but no threads: read the import
            # window's threads once, or its open threads are never reported (#1007).
            if (
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='gmail_messages'"
                ).fetchone()
                is None
                and conn.execute("SELECT 1 FROM gmail_seen LIMIT 1").fetchone() is not None
            ):
                write_value(conn, reconcile.BACKFILL, "1")
            # Each message's labels and subject, so a thread's open/closed state recomputes from
            # history label changes; and the app.holder payload last reported per thread
            # (ADR-0041 point 8).
            conn.execute(
                "CREATE TABLE IF NOT EXISTS gmail_messages "
                "(id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, labels TEXT NOT NULL, "
                "title TEXT NOT NULL DEFAULT '')"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS gmail_holder_state "
                "(thread_id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS gmail_messages_thread ON gmail_messages (thread_id)"
            )
            # Threads to read whole from Gmail again, e.g. after history expired (#1007), and
            # threads changed since the last holder report.
            # A refresh that failed counts its attempts, and is given up after a few (#1007).
            conn.execute(
                "CREATE TABLE IF NOT EXISTS gmail_refresh "
                "(thread_id TEXT PRIMARY KEY, attempts INTEGER NOT NULL DEFAULT 0)"
            )
            if "attempts" not in {
                row[1] for row in conn.execute("PRAGMA table_info(gmail_refresh)").fetchall()
            }:
                conn.execute(
                    "ALTER TABLE gmail_refresh ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0"
                )
            conn.execute("CREATE TABLE IF NOT EXISTS gmail_dirty (thread_id TEXT PRIMARY KEY)")
            # The assignment last reported per (thread, task), so a quoted reply, a forward, a
            # restart or a reset repeats nothing, and a moved deadline is one change (#1003).
            conn.execute(
                "CREATE TABLE IF NOT EXISTS gmail_assignments "
                "(key TEXT PRIMARY KEY, thread_id TEXT NOT NULL, slug TEXT NOT NULL, "
                "payload TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS gmail_assignments_thread "
                "ON gmail_assignments (thread_id)"
            )
        self._generation = 0
        """Bumped by a move to another PPMA install; a sync that overlapped one is dropped and
        redone as the new install's first import (#1060)."""
        self._sync_generation = 0
        """The generation this running sync started with."""
        runtime.on_new_install(self._reset_sensing)
        runtime.resource("gmail://message/{id}")(self.resource)

    def _reset_sensing(self, conn: sqlite3.Connection) -> None:
        """Linked to another PPMA install: its memory has none of this mailbox (#1060).

        Runs inside the SDK's install-switch transaction, which also drops the old install's
        commands, outcomes and pending events. Everything that remembers what the old install
        was told is cleared, so the next sync is the first import again: the cursor, the seen
        ids, the failed reads and the thread/holder state all belong to that import. Only
        ``gmail/instance`` is kept: it is pure local identity, not sensing. The generation bump
        makes a sync that is mid-read discard its result instead of committing it over the
        reset.
        """
        self._generation += 1
        for table in (
            "gmail_seen",
            "gmail_pending",
            "gmail_messages",
            "gmail_holder_state",
            "gmail_refresh",
            "gmail_dirty",
            "gmail_assignments",
        ):
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM kv WHERE key=?", ("gmail/cursor",))
        conn.execute("DELETE FROM kv WHERE key=?", (reconcile.BACKFILL,))

    def _ensure_current(self) -> None:
        """Abort a sync whose install was switched while it was reading."""
        if self._generation != self._sync_generation:
            raise _InstallChanged

    async def resource(self, uri: str) -> Any:
        mail = await self._mail(uri.removeprefix("gmail://message/"))
        return {
            "text": json.dumps({**mail.fact(), "text": mail.text()}),
            "mime_type": "application/json",
        }

    async def _mail(self, identifier: str) -> Mail:
        try:
            mail = Mail.model_validate(await self.api.get(identifier))
            if mail.id != identifier:
                raise ValueError("unexpected message identity")
            _ = mail.occurred_at  # Validate the provider's timestamp before committing anything.
            return mail
        except (ValueError, OverflowError, OSError) as exc:
            raise ProviderError(502, "Gmail returned an invalid message.") from exc

    async def _records(self, records: Any) -> tuple[list[Mail], dict[str, int], list[str]]:
        if not isinstance(records, list):
            raise ProviderError(502, "Gmail returned an invalid message list.")
        identifiers: list[str] = []
        for record in records:
            if not isinstance(record, dict) or not isinstance(record.get("id"), str):
                raise ProviderError(502, "Gmail returned an invalid message reference.")
            identifiers.append(record["id"])
        if not identifiers:
            return [], {}, []
        with self.runtime.transaction() as conn:
            seen: set[str] = set()
            for offset in range(0, len(identifiers), 500):
                batch = identifiers[offset : offset + 500]
                placeholders = ",".join("?" for _ in batch)
                seen.update(
                    row[0]
                    for row in conn.execute(
                        f"SELECT id FROM gmail_seen WHERE id IN ({placeholders})", batch
                    ).fetchall()
                )
        result: list[Mail] = []
        failed: dict[str, int] = {}
        finished = list(seen)
        unread = [identifier for identifier in dict.fromkeys(identifiers) if identifier not in seen]
        limit = asyncio.Semaphore(8)
        throttled = asyncio.Event()

        async def read(identifier: str) -> Mail:
            async with limit:
                if throttled.is_set():
                    raise ProviderError(429, "Gmail rate limit requires mailbox backoff.")
                try:
                    return await self._mail(identifier)
                except ProviderError as exc:
                    if exc.status == 429:
                        throttled.set()
                    raise

        # Wait for the bounded page reads to finish before returning or raising, so no
        # background request survives a failed page. Preserve provider order at commit.
        answers = await asyncio.gather(*(read(id_) for id_ in unread), return_exceptions=True)
        for identifier, answer in zip(unread, answers, strict=True):
            if isinstance(answer, ProviderError):
                if answer.status == 429:
                    # Keep the in-order prefix read before the throttle, so the next poll
                    # starts past it; dropping it re-read the same burst forever (#747).
                    self._commit(result, None, {}, finished)
                    raise answer
                if answer.status == 404:
                    finished.append(identifier)
                else:
                    failed[identifier] = answer.status
            elif isinstance(answer, BaseException):
                raise answer
            else:
                result.append(answer)
                finished.append(identifier)
        return result, failed, finished

    def _commit(
        self,
        records: list[Mail],
        cursor: str | None,
        failed: dict[str, int],
        finished: list[str],
        history: History | None = None,
    ) -> None:
        self._ensure_current()
        with self.runtime.transaction() as conn:
            conn.executemany("DELETE FROM gmail_pending WHERE id=?", ((id_,) for id_ in finished))
            # REPLACE moves failed retries to the end of rowid order, so 25 persistent
            # failures cannot starve later pending messages on subsequent polls.
            conn.executemany("INSERT OR REPLACE INTO gmail_pending VALUES (?,?)", failed.items())
            for mail in records:
                state.remember(conn, mail)
            if history is not None:
                state.apply(conn, history)
            for mail in records:
                if not conn.execute(
                    "INSERT OR IGNORE INTO gmail_seen VALUES (?)", (mail.id,)
                ).rowcount:
                    continue
                if SKIPPED.intersection(mail.labelIds):
                    continue
                self.runtime.queue_event(
                    conn,
                    "gmail.message_received",
                    mail.fact(),
                    [f"gmail://message/{mail.id}"],
                    occurred_at=mail.occurred_at,
                    message_id=stable_id(self.instance, mail.id, "received", mail.occurred_at),
                )
                self._assignment(conn, mail)
            if cursor is not None:
                write_value(conn, "gmail/cursor", cursor)

    def _assignment(self, conn: sqlite3.Connection, mail: Mail) -> None:
        """Report a course notice once per task; a later mail that moves the deadline is a change.

        The assignment is keyed by its thread and its task's words, so a quoted reply, a forward,
        a restart or a history re-read of the same thread updates one assignment instead of
        creating another (#1003). A mail that does not read as coursework reports nothing, and
        nothing here ever writes to Gmail.
        """
        notice = education.extract(mail)
        if notice is None:
            return
        row = conn.execute(
            "SELECT key, payload FROM gmail_assignments WHERE key=?", (notice.key,)
        ).fetchone()
        if row is None:
            row = self._same_task(conn, notice)
        previous = _stored(row[1]) if row is not None else None
        content = notice.fact()
        if previous is not None:
            content = _keeps_identity(previous, content)
        if previous is not None:
            sent = _when(previous)
            arrived = notice.received_at
            if (
                sent is not None
                and arrived.tzinfo is not None
                and sent > arrived
                and not _refines(previous, content)
            ):
                # A snapshot lists newer mail first, so an older notice than the one already
                # stored must not overwrite a deadline that was moved after it was written (#1886).
                # It may still settle a day the newer mail only named, which is a refinement.
                return
        key = str(row[0]) if row is not None else notice.key
        if previous is not None and _restates(previous, content):
            # The same assignment and day stated again (a reminder, a reply carrying the same
            # deadline): keep the newer evidence, keep the instant the earlier mail settled when
            # this one only names the day, and report nothing (#1886).
            kept = content
            current = _due_at(content)
            if isinstance(previous.get("due"), dict) and (current is None or len(current) == 10):
                kept = {**content, "due": previous["due"], "ambiguous": previous.get("ambiguous")}
            conn.execute(
                "UPDATE gmail_assignments SET payload=? WHERE key=?",
                (json.dumps(kept, sort_keys=True), key),
            )
            return
        body = {
            **content,
            # The assignment's own id (ADR-0046 point 2): every report of this thread-and-task is
            # the same item, so PPMA updates the entry the first one made instead of adding one
            # per state (#1279). The stored key, so a task the connector already holds keeps its
            # id when a reply rewords it.
            "id": key,
            "change": "new" if previous is None else "changed",
            "previous_due": None if previous is None else _due_at(previous),
        }
        conn.execute(
            "INSERT OR REPLACE INTO gmail_assignments (key, thread_id, slug, payload) "
            "VALUES (?,?,?,?)",
            (key, notice.thread_id, notice.slug, json.dumps(content, sort_keys=True)),
        )
        self.runtime.queue_event(
            conn,
            "gmail.assignment_notice",
            body,
            [notice.work],
            occurred_at=notice.received_at,
            message_id=stable_id(self.instance, key, notice.digest(), notice.received_at),
        )

    def _same_task(
        self, conn: sqlite3.Connection, notice: education.Notice
    ) -> tuple[Any, ...] | None:
        """The stored assignment ``notice`` extends, when one thread holds the same task.

        A reply keeps the thread and usually most of the subject; the task's words decide, with
        the course's taken out. A reword adds or drops modifiers, so one slug's words contain the
        other's: "Problem Set 3" and "Problem set 3 — revised" stay one assignment, and so does a
        reply that drops the course prefix ("CS 101 Problem Set 3" then "Problem Set 3"). A word
        only one side has that carries a number names a different task, so "Homework 3" and
        "Homework 4", "CS 101 Problem Set 3" and "CS 101 Problem Set 4", and "CS 101 Quiz" and
        "CS 101 Quiz 2" stay two. Two courses' tasks that share a task name are two as well, so
        when both sides name a course and the courses differ, nothing folds (#1279 review F1, F2,
        F3, F4). A notice that names no course and fits two courses' tasks fits neither, so it
        folds onto no stored assignment rather than whichever came first (#1279 review F7).
        """
        wanted = _task_words(notice.slug, notice.course)
        wanted_course = education.task_slug(notice.course) if notice.course else None
        found: list[tuple[int, tuple[Any, ...], str | None]] = []
        for key, slug, payload in conn.execute(
            "SELECT key, slug, payload FROM gmail_assignments WHERE thread_id=?",
            (notice.thread_id,),
        ).fetchall():
            stored = _stored(payload) or {}
            raw_course = stored.get("course")
            raw_course = raw_course if isinstance(raw_course, str) else None
            stored_course = education.task_slug(raw_course) if raw_course else None
            if wanted_course and stored_course and wanted_course != stored_course:
                continue
            other = _task_words(str(slug), raw_course)
            if not _same_words(wanted, other):
                continue
            found.append((len(wanted & other), (key, payload), stored_course))
        courses = {course for _, _, course in found if course is not None}
        if len(courses) > 1:
            return None
        return max(found, key=lambda match: match[0])[1] if found else None

    async def sync(self) -> bool:
        async with self._lock:
            self._sync_generation = self._generation
            try:
                with self.runtime.transaction() as conn:
                    pending = [
                        {"id": row[0]}
                        for row in conn.execute(
                            "SELECT id FROM gmail_pending ORDER BY rowid LIMIT 25"
                        ).fetchall()
                    ]
                if pending:
                    records, failed, finished = await self._records(pending)
                    self._commit(records, None, failed, finished)
                with self.runtime.transaction() as conn:
                    cursor = read_value(conn, "gmail/cursor") or None
                if cursor is not None:
                    try:
                        await self._pages(cursor)
                    except ProviderError as exc:
                        if exc.status != 404:
                            raise
                        # History expiry is not an empty mailbox. Retain seen IDs during
                        # resync, and read every known thread again: label changes in the gap
                        # are lost.
                        self._ensure_current()
                        with self.runtime.transaction() as conn:
                            write_value(conn, "gmail/cursor", "")
                            state.queue_refresh(conn, state.known_threads(conn))
                        cursor = None
                if cursor is None:
                    await self._pages(None)
                # A failure here is raised only after the holder report: one bad listing,
                # thread or message must not hold back every close.
                failure: ProviderError | None = None
                try:
                    await reconcile.backfill(self.runtime, self.api, guard=self._ensure_current)
                except ProviderError as exc:
                    failure = exc
                round_ = reconcile.Round()
                failure = (
                    await reconcile.refresh(
                        self.runtime, self.api, round_, guard=self._ensure_current
                    )
                    or failure
                )
                failure = (
                    await reconcile.report(
                        self.runtime, self.api, self.clock, round_, guard=self._ensure_current
                    )
                    or failure
                )
                if failure is not None:
                    raise failure
                with self.runtime.transaction() as conn:
                    unresolved = conn.execute(
                        "SELECT 1 FROM gmail_pending UNION ALL "
                        "SELECT 1 FROM gmail_refresh WHERE attempts > 0 LIMIT 1"
                    ).fetchone()
                # A thread merely waiting its turn (the per-sync cap) is not a failure.
                if unresolved:
                    # Availability remains degraded even though healthy mail can continue.
                    raise IncompleteSync(
                        "Gmail has unreadable messages or threads queued for retry."
                    )
                self._ensure_current()
                return True
            except _InstallChanged:
                # The new install's first import starts over on the next sync.
                return False

    async def _pages(self, cursor: str | None) -> None:
        # Capture a checkpoint before listing, so mail arriving mid-snapshot is caught
        # by the next history pass even if it wasn't in the snapshot's final page.
        snapshot = _cursor((await self.api.profile()).get("historyId")) if cursor is None else None
        page: str | None = None
        pages: set[str] = set()
        while True:
            answer = (
                await self.api.messages(page)
                if cursor is None
                else await self.api.history(cursor, page)
            )
            history = None if cursor is None else parse(answer.get("history", []))
            references = (
                answer.get("messages", [])
                if history is None
                else [{"id": identifier} for identifier in history.added]
            )
            records, failed, finished = await self._records(references)
            following = answer.get("nextPageToken")
            if following is not None:
                if not isinstance(following, str) or not following or following in pages:
                    raise ProviderError(502, "Gmail returned an invalid or repeated page.")
                pages.add(following)
            final = None
            if following is None:
                final = snapshot if cursor is None else _cursor(answer.get("historyId"))
            self._commit(records, final, failed, finished, history)
            if following is None:
                return
            page = following
