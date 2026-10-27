"""Turn AnkiConnect review history into weak-topic and review events (#1002).

The revlog is the only source of truth: one ``anki.review_recorded`` per review row this connector
has not reported before, committed together with its cursor, and one ``anki.weak_topic`` when the
same deck topic lapses ``threshold`` times inside ``window_days``. Review rows are read in id order
and each id is stored, so a restart, a retry or an out-of-order page cannot report a review twice.
A collection the connector cannot read is an *outage*: it emits ``anki.reviews_unavailable`` and
says so in the status route instead of reporting quiet decks.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from ppma_bridge.sdk import AppRuntime
from ppma_bridge.sync import read_value, write_value

from ppma_anki.client import AnkiConnect, AnkiRefused, AnkiUnavailable

logger = logging.getLogger(__name__)
# One high-water mark per deck: ``cardReviews`` is per deck, and a review id is global, so a single
# shared mark could jump past a deck whose page ended below another deck's latest review (#1002 F1).
CURSOR_PREFIX = "anki/cursor"
CONNECTED_KEY = "anki/connected"
REVIEWS_TABLE = "anki_reviews"
TOPICS_TABLE = "anki_topics"
MAX_EVIDENCE = 20
# Anki's revlog ``type`` column: 1 is a review, 2 is a relearning step of a lapsed card.
LAPSE_TYPES = frozenset({1, 2})


@dataclass(frozen=True)
class Review:
    """One revlog row, with the topic its note's own tags give it (or its deck)."""

    review_id: int
    card_id: int
    note_id: int | None
    deck: str
    topic: str
    topic_source: str
    ease: int
    review_type: int
    interval_days: int
    previous_interval_days: int
    answered_at: datetime

    @property
    def lapsed(self) -> bool:
        """Whether this answer sent a card that had left learning back to relearning."""
        return self.ease == 1 and self.review_type in LAPSE_TYPES

    def payload(self) -> dict[str, Any]:
        """The event payload: scheduling numbers and ids, never a field value."""
        return {
            "deck": self.deck,
            "card_id": self.card_id,
            "note_id": self.note_id,
            "topic": self.topic,
            "topic_source": self.topic_source,
            "ease": self.ease,
            "review_type": self.review_type,
            "interval_days": self.interval_days,
            "previous_interval_days": self.previous_interval_days,
            "lapsed": self.lapsed,
            "answered_at": self.answered_at.isoformat(),
        }


def cursor_key(deck: str) -> str:
    """Name one deck's own high-water mark in the connector's key/value store."""
    return f"{CURSOR_PREFIX}:{deck}"


def instant(review_id: int) -> datetime:
    """Anki revlog ids are epoch milliseconds; keep the original occurrence time."""
    return datetime.fromtimestamp(review_id / 1000, tz=UTC)


def _row(value: Any) -> tuple[int, int, int, int, int, int] | None:
    """Validate one revlog row: id, card, ease, interval, previous interval, type."""
    if not isinstance(value, list) or len(value) < 9:
        return None
    numbers = [value[index] for index in (0, 1, 3, 4, 5, 8)]
    if not all(isinstance(number, int) and not isinstance(number, bool) for number in numbers):
        return None
    review_id, card_id, ease, interval, previous, review_type = numbers
    if review_id <= 0 or card_id <= 0 or not 1 <= ease <= 4 or not 0 <= review_type <= 4:
        return None
    return review_id, card_id, ease, interval, previous, review_type


def check_options(
    *,
    poll_seconds: float = 5.0,
    window_days: int = 14,
    lapse_threshold: int = 2,
    max_reviews: int = 500,
) -> None:
    """Refuse bounds this connector cannot honour, before any durable state is created."""
    if poll_seconds <= 0:
        raise ValueError("--poll must be positive")
    if window_days < 1:
        raise ValueError("--window-days must be positive")
    if lapse_threshold < 2:
        # One lapse is a normal review answer; a weakness is a repeat.
        raise ValueError("--lapse-threshold must be at least 2")
    if max_reviews < 1:
        raise ValueError("--max-reviews must be positive")


class Connector:
    """Own the durable review cursor and queue each unreported review exactly once."""

    def __init__(
        self,
        runtime: AppRuntime,
        client: AnkiConnect,
        decks: Sequence[str],
        *,
        poll_seconds: float = 5.0,
        window_days: int = 14,
        lapse_threshold: int = 2,
        max_reviews: int = 500,
    ) -> None:
        if not decks:
            raise ValueError("select at least one deck with --deck NAME")
        if len(set(decks)) != len(decks):
            raise ValueError("the same deck was selected more than once")
        check_options(
            poll_seconds=poll_seconds,
            window_days=window_days,
            lapse_threshold=lapse_threshold,
            max_reviews=max_reviews,
        )
        self.runtime = runtime
        self.client = client
        self.decks = tuple(decks)
        self.poll_seconds = poll_seconds
        self.window_days = window_days
        self.lapse_threshold = lapse_threshold
        self.max_reviews = max_reviews
        self.lock = asyncio.Lock()
        self.last_attempt_at: str | None = None
        self.last_success_at: str | None = None
        self.last_error: str | None = None
        self.last_error_reason: str | None = None
        self.missing_decks: list[str] = []
        self.last_counts: dict[str, int] = {}
        with runtime.transaction() as conn:
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {REVIEWS_TABLE} ("
                "review_id INTEGER PRIMARY KEY, card_id INTEGER NOT NULL, "
                "note_id INTEGER, deck TEXT NOT NULL, topic TEXT NOT NULL, "
                "topic_source TEXT NOT NULL, lapsed INTEGER NOT NULL, answered_at TEXT NOT NULL)"
            )
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {TOPICS_TABLE} "
                "(topic_key TEXT PRIMARY KEY, reported INTEGER NOT NULL)"
            )
            self.cursors: dict[str, int] = {}
            for deck in self.decks:
                mark = read_value(conn, cursor_key(deck))
                if mark is not None:
                    self.cursors[deck] = int(mark)
            remembered = read_value(conn, CONNECTED_KEY)
            self.connected: bool | None = None if remembered is None else remembered == "1"
        # A different PPMA install must receive the history again, as an install-local fact.
        runtime.on_new_install(self._reset_for_new_install)

    def _reset_for_new_install(self, conn: sqlite3.Connection) -> None:
        """Forget this connector's cursors and reported topics on a real install switch."""
        conn.execute(f"DELETE FROM {REVIEWS_TABLE}")
        conn.execute(f"DELETE FROM {TOPICS_TABLE}")
        conn.execute("DELETE FROM kv WHERE key LIKE ?", (f"{CURSOR_PREFIX}:%",))
        conn.execute("DELETE FROM kv WHERE key = ?", (CONNECTED_KEY,))
        self.cursors.clear()
        self.connected = None
        self.last_counts.clear()
        self.missing_decks = []

    @property
    def cursor(self) -> int:
        """The highest review id committed for any selected deck; status still has one number."""
        return max(self.cursors.values(), default=0)

    async def _selected(self) -> list[str]:
        """Return the selected decks the collection really has, recording the missing ones."""
        names = await self.client.call("deckNames")
        if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
            raise AnkiUnavailable("AnkiConnect did not answer with a deck list.")
        available = {str(name) for name in names}
        self.missing_decks = [deck for deck in self.decks if deck not in available]
        return [deck for deck in self.decks if deck in available]

    async def _reviews(self, deck: str) -> list[Review]:
        """Read one bounded page of this deck's unreported reviews, in review order."""
        rows = await self.client.call(
            "cardReviews", deck=deck, startID=self.cursors.get(deck, 0) + 1
        )
        if not isinstance(rows, list):
            raise AnkiUnavailable("AnkiConnect did not answer with a review list.")
        parsed = [row for value in rows if (row := _row(value)) is not None]
        parsed.sort(key=lambda row: row[0])
        page = parsed[: self.max_reviews]
        if not page:
            return []
        cards = await self.client.call("cardsInfo", cards=[row[1] for row in page])
        if not isinstance(cards, list):
            raise AnkiUnavailable("AnkiConnect did not answer with card information.")
        notes: dict[int, int] = {}
        for card in cards:
            if not isinstance(card, dict):
                continue
            card_id, note_id = card.get("cardId"), card.get("note")
            if isinstance(card_id, int) and isinstance(note_id, int):
                notes[card_id] = note_id
        tags = await self._tags(sorted(set(notes.values())))
        reviews = []
        for review_id, card_id, ease, interval, previous, review_type in page:
            note_id = notes.get(card_id)
            topic = tags.get(note_id) if note_id is not None else None
            reviews.append(
                Review(
                    review_id=review_id,
                    card_id=card_id,
                    note_id=note_id,
                    deck=deck,
                    topic=topic or deck,
                    topic_source="tag" if topic else "deck",
                    ease=ease,
                    review_type=review_type,
                    interval_days=interval,
                    previous_interval_days=previous,
                    answered_at=instant(review_id),
                )
            )
        return reviews

    async def _tags(self, note_ids: list[int]) -> dict[int, str]:
        """Map a note to the first of its own tags: the user's own word for the topic."""
        if not note_ids:
            return {}
        info = await self.client.call("notesInfo", notes=note_ids)
        if not isinstance(info, list):
            raise AnkiUnavailable("AnkiConnect did not answer with note information.")
        topics: dict[int, str] = {}
        for note in info:
            if not isinstance(note, dict):
                continue
            note_id = note.get("noteId")
            note_tags = note.get("tags")
            if not isinstance(note_id, int) or not isinstance(note_tags, list):
                continue
            named = sorted(tag for tag in note_tags if isinstance(tag, str) and tag.strip())
            if named:
                topics[note_id] = named[0]
        return topics

    def _commit(self, reviews: list[Review], decks: list[str]) -> int:
        """Insert the page, its events and each deck's new high-water mark in one transaction."""
        fresh: list[Review] = []
        recovering = self.connected is False
        announce_connected = self.connected is not True
        marks = {
            deck: max(review.review_id for review in reviews if review.deck == deck)
            for deck in decks
            if any(review.deck == deck for review in reviews)
        }
        with self.runtime.transaction() as conn:
            for review in reviews:
                inserted = conn.execute(
                    f"INSERT OR IGNORE INTO {REVIEWS_TABLE} (review_id, card_id, note_id, deck, "
                    "topic, topic_source, lapsed, answered_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        review.review_id,
                        review.card_id,
                        review.note_id,
                        review.deck,
                        review.topic,
                        review.topic_source,
                        int(review.lapsed),
                        review.answered_at.isoformat(),
                    ),
                )
                if inserted.rowcount:
                    fresh.append(review)
            for review in fresh:
                self.runtime.queue_event(
                    conn,
                    "anki.review_recorded",
                    review.payload(),
                    occurred_at=review.answered_at,
                )
            for event, last_lapse in self._weak_topics(conn, fresh):
                self.runtime.queue_event(conn, "anki.weak_topic", event, occurred_at=last_lapse)
            for deck, mark in marks.items():
                write_value(conn, cursor_key(deck), str(mark))
            if announce_connected:
                write_value(conn, CONNECTED_KEY, "1")
                if recovering:
                    # Only an outage that ends is worth an event; a first read is not news.
                    self.runtime.queue_event(
                        conn,
                        "anki.reviews_available",
                        {"decks": decks, "reviews_seen": len(reviews)},
                    )
        # Assigned only once the transaction committed: a rollback must not skip rows in memory.
        self.cursors.update(marks)
        if announce_connected:
            self.connected = True
        self.last_counts = {"reviews": len(fresh), "read": len(reviews)}
        return len(fresh)

    def _weak_topics(
        self, conn: sqlite3.Connection, fresh: list[Review]
    ) -> list[tuple[dict[str, Any], datetime]]:
        """Report each topic that just reached a new lapse count inside the window."""
        if not fresh:
            return []
        cutoff = (datetime.now(UTC) - timedelta(days=self.window_days)).isoformat()
        touched = {(review.deck, review.topic) for review in fresh if review.lapsed}
        events: list[tuple[dict[str, Any], datetime]] = []
        for deck, topic in sorted(touched):
            rows = conn.execute(
                f"SELECT review_id, card_id, answered_at FROM {REVIEWS_TABLE} "
                "WHERE deck = ? AND topic = ? AND lapsed = 1 AND answered_at >= ? "
                "ORDER BY answered_at",
                (deck, topic, cutoff),
            ).fetchall()
            if len(rows) < self.lapse_threshold:
                continue
            key = f"{deck}\x1f{topic}"
            reported = conn.execute(
                f"SELECT reported FROM {TOPICS_TABLE} WHERE topic_key = ?", (key,)
            ).fetchone()
            previous = int(reported[0]) if reported is not None else 0
            if len(rows) <= previous:
                continue
            source = next(
                review.topic_source
                for review in fresh
                if review.deck == deck and review.topic == topic
            )
            last_lapse = datetime.fromisoformat(str(rows[-1][2]))
            events.append(
                (
                    {
                        "deck": deck,
                        "topic": topic,
                        "topic_source": source,
                        "lapses": len(rows),
                        "window_days": self.window_days,
                        "threshold": self.lapse_threshold,
                        # Distinct cards, in lapse order: the evidence names each card once.
                        "card_ids": list(dict.fromkeys(int(row[1]) for row in rows))[
                            -MAX_EVIDENCE:
                        ],
                        "first_lapse_at": str(rows[0][2]),
                        "last_lapse_at": str(rows[-1][2]),
                    },
                    last_lapse,
                )
            )
            conn.execute(
                f"INSERT INTO {TOPICS_TABLE} (topic_key, reported) VALUES (?, ?) "
                "ON CONFLICT(topic_key) DO UPDATE SET reported = excluded.reported",
                (key, len(rows)),
            )
        return events

    def _outage(self, exc: Exception) -> None:
        """Record a typed reason and tell PPMA once per outage, never per poll."""
        if isinstance(exc, AnkiRefused):
            reason = "refused"
        elif "API version" in str(exc):
            reason = "api_unsupported"
        elif isinstance(exc, AnkiUnavailable) and "not reachable" in str(exc):
            reason = "not_running"
        else:
            reason = "error"
        self.last_error = str(exc)
        self.last_error_reason = reason
        announce = self.connected is not False
        with self.runtime.transaction() as conn:
            write_value(conn, CONNECTED_KEY, "0")
            if announce:
                self.runtime.queue_event(
                    conn,
                    "anki.reviews_unavailable",
                    {"reason": reason, "detail": str(exc)[:300]},
                )
        # Assigned after the commit: a rolled-back outage must be announced by the next failure.
        self.connected = False

    async def sync_once(self) -> int:
        """Read every selected deck once and return how many new reviews were reported."""
        async with self.lock:
            self.last_attempt_at = datetime.now(UTC).isoformat()
            try:
                await self.client.version()
                decks = await self._selected()
                reviews: list[Review] = []
                for deck in decks:
                    reviews.extend(await self._reviews(deck))
            except (AnkiUnavailable, AnkiRefused) as exc:
                self._outage(exc)
                raise
            reviews.sort(key=lambda review: review.review_id)
            count = self._commit(reviews, decks)
            self.last_error = None
            self.last_error_reason = None
            self.last_success_at = datetime.now(UTC).isoformat()
            return count

    async def run(self) -> None:
        """Poll until cancelled; repeated failures back off and log at sparse intervals."""
        failures = 0
        while True:
            delay = self.poll_seconds
            try:
                count = await self.sync_once()
                failures = 0
                if count:
                    logger.info("queued %d Anki review events", count)
            except Exception:
                failures += 1
                delay = min(self.poll_seconds * (2 ** min(failures, 5)), 60.0)
                if failures == 1 or failures & (failures - 1) == 0:
                    logger.exception(
                        "Anki read failed (%s attempts); next attempt in %.1fs",
                        failures,
                        delay,
                    )
            await asyncio.sleep(delay)


def summary(connector: Connector) -> dict[str, Any]:
    """Return status fields that name no card text and no note content."""
    return {
        "selected_decks": list(connector.decks),
        "missing_decks": connector.missing_decks,
        "connected": connector.connected,
        "cursor": connector.cursor,
        "window_days": connector.window_days,
        "lapse_threshold": connector.lapse_threshold,
        "last_attempt_at": connector.last_attempt_at,
        "last_success_at": connector.last_success_at,
        "last_error": connector.last_error,
        "last_error_reason": connector.last_error_reason,
        "counts": dict(connector.last_counts),
    }
