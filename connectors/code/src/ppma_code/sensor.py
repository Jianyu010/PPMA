"""What the connector senses: local reflogs and GitHub, as one list of changes per report.

``observe(first)`` returns the changes and an ``adopt`` callback; ``app.py`` saves the sensor state
and calls ``adopt`` in one step, so a change is reported once (this connector's own contract, not
the App SDK's). The first report is history: the last 30 days of each reflog and of the GitHub
items involving the user. After that, new reflog lines (a new worktree's log is read from its
start) and the items GitHub says were updated, plus a check refresh of the user's own open pull
requests, whose CI results change without touching ``updated_at``.

The watched repositories can change while it runs (#663). :meth:`Sensor.track` takes the new list:
a repository it has not seen is read from now (its logs' ends), unless the first report is still
to come, and a removed one's cursors are dropped.
"""

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ppma_code import reflog
from ppma_code.changes import Change, compare
from ppma_code.github import GitHub, GitHubError, Item
from ppma_code.holders import Claim, report, track

logger = logging.getLogger(__name__)

HISTORY = timedelta(days=30)
CLOSED_HISTORY = timedelta(days=7)
"""History keeps every open item, but closed ones only if closed this recently; a closed item
not updated for this long is also dropped from the saved state."""
MARGIN = timedelta(minutes=2)
"""Search overlap between polls, so an update landing during a poll is not missed."""
CLOSING_EVERY = timedelta(minutes=5)
"""How often the pull requests closing each watched issue are read again."""
COMMENT_TRIES = 5
"""Polls an item waits for its new comments to be read; then its change goes out with a count."""


def item_from_json(raw: dict[str, Any]) -> Item:
    return Item(
        **{
            **raw,
            "failing": tuple(raw.get("failing", ())),
            "reviews": tuple(tuple(r) for r in raw.get("reviews", ())),
            "labels": tuple(raw.get("labels", ())),
            "closing": tuple(tuple(c) for c in raw.get("closing", ())),
            "assignees": None if raw.get("assignees") is None else tuple(raw["assignees"]),
            "review_text": (),
        }
    )


class Sensor:
    """Local repos and (optionally) GitHub; its state is JSON for the runtime to save."""

    def __init__(self, repos: list[Path], github: GitHub | None, clock: Callable[[], datetime]):
        self.repos = repos
        self.github = github
        self.clock = clock
        self.cursors: dict[str, dict[str, Any]] = {}
        self.items: dict[str, Item] = {}
        self.since: datetime | None = None
        self.unread: dict[str, int] = {}
        """Items whose new comments could not be read: key → failed polls. Each is held at its
        old view and fetched again by number, since the search will not return it."""
        self.roots: set[str] | None = None
        """The repositories already tracked; ``None`` for state saved before #663."""
        self.activity: dict[str, dict[str, str]] = {}
        """Repository → local branch or worktree name → its last reflog move (ISO), the last
        ``SOFT`` only: who works on an issue locally (ADR-0039)."""
        self.holders: dict[str, dict[str, Any]] = {}
        """Item key → the ``app.holder`` payload last reported, so each is reported on change."""
        self.claims: Callable[[], Mapping[str, Claim]] = dict
        """PPMA's own claims (``Tools.claims``), so their holds carry the claim command."""
        self.closing_at: datetime | None = None
        """When every watched issue's closing pull requests were last read; saved, so a poll
        whose commit rolled back (``load`` of the state before it) reads them again."""
        self._closing_read: datetime | None = None
        """When this poll read them all, for ``adopt`` to make ``closing_at``."""
        self.acting: str | None = None
        """The login of PPMA's own GitHub account (an acting token), if any."""

    def _legacy_roots(self, repos: list[Path]) -> set[str]:
        """For state saved before #663: the repositories that already have a saved cursor."""
        return {
            str(root)
            for root in repos
            if any(str(log.path) in self.cursors for log in reflog.logs(root))
        }

    def track(self, repos: list[Path], *, from_now: bool) -> None:
        """Watch ``repos`` from here on; a new one is read from now when ``from_now``."""
        known = self.roots if self.roots is not None else self._legacy_roots(repos)
        cursors = dict(self.cursors)
        kept = {str(log.path) for root in repos for log in reflog.logs(root)}
        if self.roots is None:
            # Which repositories the old state watched is not on record: keep the cursors of
            # the ones still listed, so one removed while stopped leaves none behind.
            cursors = {key: value for key, value in cursors.items() if key in kept}
        removed = (known | {str(root) for root in self.repos}) - {str(root) for root in repos}
        for gone in removed:
            for log in reflog.logs(Path(gone)):
                if str(log.path) not in kept:
                    cursors.pop(str(log.path), None)
        # A log a still-known repository shares (two roots of one repo) keeps its cursor; any
        # other cursor of a new one is replaced, so a repository added back starts from now too.
        shared = {
            str(log.path) for root in repos if str(root) in known for log in reflog.logs(root)
        }
        for root in repos:
            if from_now and str(root) not in known:
                for log in reflog.logs(root):
                    if str(log.path) not in shared:
                        stat = log.path.stat()
                        cursors[str(log.path)] = {"inode": stat.st_ino, "offset": stat.st_size}
        self.repos = list(repos)
        self.cursors = cursors
        self.roots = {str(root) for root in repos}

    def load(self, raw: dict[str, Any]) -> None:
        self.cursors = dict(raw.get("cursors", {}))
        self.items = {k: item_from_json(v) for k, v in raw.get("items", {}).items()}
        since = raw.get("since")
        self.since = datetime.fromisoformat(since) if since else None
        self.unread = {str(k): int(v) for k, v in raw.get("unread", {}).items()}
        self.activity = {str(k): dict(v) for k, v in raw.get("activity", {}).items()}
        self.holders = {str(k): dict(v) for k, v in raw.get("holders", {}).items()}
        closing_at = raw.get("closing_at")
        self.closing_at = datetime.fromisoformat(closing_at) if closing_at else None
        roots = raw.get("roots")
        self.roots = set(roots) if isinstance(roots, list) else None

    def dump(self) -> dict[str, Any]:
        return {
            "cursors": self.cursors,
            "items": {k: {**asdict(v), "review_text": []} for k, v in self.items.items()},
            "since": self.since.isoformat() if self.since else None,
            "roots": sorted(self.roots) if self.roots is not None else None,
            "unread": dict(self.unread),
            "activity": self.activity,
            "holders": self.holders,
            "closing_at": self.closing_at.isoformat() if self.closing_at else None,
        }

    async def observe(self, first: bool) -> tuple[list[Change], Callable[[], None]]:
        now = self.clock()
        local, cursors = await asyncio.to_thread(self._local, first, now)
        remote, items, unread = await self._github(first, now)
        changes = sorted(local + remote, key=lambda change: change.occurred_at)
        activity = self._activity(local, now)
        closing_read, self._closing_read = self._closing_read, None

        def adopt() -> None:
            if closing_read is not None:  # a poll whose commit rolled back reads them again
                self.closing_at = closing_read
            self.activity = activity
            self.cursors = cursors
            self.items = items
            self.unread = unread
            if self.github is not None:
                self.since = now

        return changes, adopt

    def _local(self, first: bool, now: datetime) -> tuple[list[Change], dict[str, dict[str, Any]]]:
        """New reflog events and the cursors after them. A log missing this poll keeps its
        cursor, so it is not read again from its start when it comes back."""
        changes: list[Change] = []
        cursors = {} if first else dict(self.cursors)
        read: set[str] = set()
        for root in self.repos:
            for log in reflog.logs(root):
                key = str(log.path)
                if key in read:  # two configured roots of one repo
                    continue
                read.add(key)
                try:
                    if first:
                        found, cursors[key] = reflog.history(log, now - HISTORY)
                    else:
                        current = reflog.branch(log.head)
                        known = self.cursors.get(key) or {
                            "inode": log.path.stat().st_ino,
                            "offset": 0,
                        }
                        lines, cursors[key] = reflog.read_new(log, known)
                        found = reflog.entries(log, lines, current)
                except OSError as exc:  # removed between listing and reading
                    logger.info("Skipped reflog %s this poll (%s).", key, type(exc).__name__)
                    continue
                changes += [Change(e.type, e.payload, e.occurred_at) for e in found]
        return changes, cursors

    async def _github(
        self, first: bool, now: datetime
    ) -> tuple[list[Change], dict[str, Item], dict[str, int]]:
        items = dict(self.items)
        unread = {} if first else dict(self.unread)
        if self.github is None:
            return [], items, unread
        login = await self.github.me()
        since = now - HISTORY if first or self.since is None else self.since - MARGIN
        changes: list[Change] = []
        gave_up: list[Change] = []
        try:
            hits = await self.github.involved(since)
            if first:
                recent = _iso(now - CLOSED_HISTORY)
                hits = [
                    h for h in hits if h["state"] == "open" or (h.get("closed_at") or "") >= recent
                ]
                # open items untouched for longer than the window are still current
                hits += await self.github.involved(None, open_only=True)
            listed = {_key(hit) for hit in hits}
            for key in list(unread):
                if key not in listed:
                    repo, number = key.rsplit("#", 1)
                    try:
                        hits.append(await self.github.issue(repo, int(number)))
                    except GitHubError as exc:  # gone, or not readable now: never the whole poll
                        unread[key] += 1
                        if unread[key] >= COMMENT_TRIES:
                            logger.warning("Gave up on %s (%s).", key, exc)
                            del unread[key]
                            held = items.get(key)
                            if held is not None:  # say comments may have arrived, from its view
                                gave_up += compare(held, held, login, now, unread=True)
            fresh = {}
            for hit in hits:
                key = _key(hit)
                known = items.get(key)
                if key in fresh or (known is not None and known.updated_at == hit["updated_at"]):
                    continue
                fresh[key] = await self.github.item(hit)
            for key, known in items.items():
                if (
                    key not in fresh
                    and known.kind == "pr"
                    and known.state == "open"
                    and (known.author == login and known.head)
                ):
                    checks, failing = await self.github.checks(known.repo, known.head)
                    if (checks, failing) != (known.checks, known.failing):
                        fresh[key] = Item(**{**asdict(known), "checks": checks, "failing": failing})
        except GitHubError as exc:
            logger.warning("GitHub poll failed (%s); trying again next time.", exc)
            raise
        new_since = None if first else _iso(since)
        changes += gave_up
        for key, item in fresh.items():
            before = None if first else items.get(key)
            comments: list[dict[str, Any]] | None = None
            read = 0
            known = items.get(key)
            if known is not None:  # what the fetch does not read: kept from the last view
                item = replace(item, mine_at=known.mine_at, closing=known.closing)
            conversation, lines = _may_have_comments(before, item)
            if conversation or lines:
                try:
                    comments, read, mine = await self.github.comments(
                        item,
                        before.updated_at if before else "",
                        conversation=conversation,
                        lines=lines,
                    )
                    item = replace(item, mine_at=max(item.mine_at, mine))
                except GitHubError as exc:
                    unread[key] = unread.get(key, 0) + 1
                    if unread[key] < COMMENT_TRIES:  # held at its old view, read again next poll
                        logger.info("Comments of %s not read (%s); next poll.", key, exc)
                        continue
                    logger.warning("Comments of %s not read (%s); reporting a count.", key, exc)
            # a hold ends only with a read; a checks refresh of a held item keeps it
            ended = unread.pop(key, 0) >= COMMENT_TRIES if conversation or lines else False
            changes += compare(
                before,
                item,
                login,
                now,
                new_since=new_since,
                comments=comments,
                read=read,
                unread=ended,
            )
            items[key] = item
        # a closed item is kept a while (to see a reopen as one) and then forgotten
        gone = _iso(now - CLOSED_HISTORY)
        # a held item keeps its view until its hold ends, however old (its view is not advanced)
        items = {
            k: v
            for k, v in items.items()
            if v.state == "open" or v.updated_at >= gone or k in unread
        }
        return changes, await self._closing(items, set(fresh), now), unread

    async def _closing(
        self, items: dict[str, Item], fresh: set[str], now: datetime
    ) -> dict[str, Item]:
        """Refresh which open pull requests close each open, unassigned issue (an assignee
        decides the holder first): the ones that moved this poll, and all of them every
        ``CLOSING_EVERY`` (a closing PR moves no ``updated_at`` of the issue). A failed read
        keeps the last view; it never stops the poll."""
        assert self.github is not None
        due = self.closing_at is None or now - self.closing_at >= CLOSING_EVERY
        repos: dict[str, list[int]] = {}
        for key, item in items.items():
            if (
                item.kind == "issue"
                and item.state == "open"
                and not item.assignees
                and (due or key in fresh)
            ):
                repos.setdefault(item.repo, []).append(item.number)
        self._closing_read = now if due else None
        out = dict(items)
        for repo, numbers in repos.items():
            try:
                found = await self.github.closing(repo, sorted(numbers))
            except GitHubError as exc:
                logger.info("Closing pull requests of %s not read (%s); next poll.", repo, exc)
                continue
            for number, closing in found.items():
                key = f"{repo}#{number}"
                out[key] = replace(out[key], closing=closing)
        return out

    def _activity(self, local: list[Change], now: datetime) -> dict[str, dict[str, str]]:
        names = {
            log.repo: reflog.remote(root) for root in self.repos for log in reflog.logs(root)[:1]
        }
        return track(self.activity, local, names, now)

    def report_holders(self, now: datetime) -> list[Change]:
        """``app.holder`` changes from the current views (:func:`holders.report`), remembering
        what was reported. Call it right after ``adopt``; without GitHub there are none."""
        if self.github is None or self.github.login is None:
            return []
        changes, self.holders = report(
            self.items,
            self.holders,
            login=self.github.login,
            acting=self.acting,
            claims=self.claims(),
            activity=self.activity,
            now=now,
        )
        return changes


def _key(hit: dict[str, Any]) -> str:
    return f"{'/'.join(hit['repository_url'].split('/')[-2:])}#{hit['number']}"


def _may_have_comments(before: Item | None, after: Item) -> tuple[bool, bool]:
    """Which comments to read: the conversation's when its count grew, a pull request's line
    comments when it moved (a line comment moves ``updated_at`` but not the count). None for an
    item seen for the first time (history)."""
    if before is None:
        return False, False
    return after.comments > before.comments, (
        after.kind == "pr" and after.updated_at != before.updated_at
    )


def _iso(moment: datetime) -> str:
    """GitHub's timestamp format, so times compare as strings."""
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")
