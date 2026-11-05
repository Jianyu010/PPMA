"""Turn Strava activity history into activity-recorded events (#2322).

The connector polls Strava for activities newer than the last cursor, commits each one as a
``strava.activity_recorded`` event together with the new cursor, in one durable transaction.
A restart, a retry or an out-of-order page cannot report an activity twice: the activity id
is the primary key in the local table, and INSERT OR IGNORE drops duplicates.

An outage (token expired, rate limited, unreachable) is reported as one
``strava.activities_unavailable`` event per outage, not per poll. When the outage ends, one
``strava.activities_available`` event names how many activities were caught up.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from ppma_bridge.sdk import AppRuntime
from ppma_bridge.sync import read_value, write_value

from ppma_strava.client import (
    StravaClient,
    StravaError,
    StravaRateLimited,
    StravaTokenExpired,
    StravaUnavailable,
)

logger = logging.getLogger(__name__)

CURSOR_KEY = "strava/cursor"
CONNECTED_KEY = "strava/connected"
ATHLETE_KEY = "strava/athlete"
ACTIVITIES_TABLE = "strava_activities"
DEFAULT_BACKFILL_DAYS = 30
DEFAULT_POLL_SECONDS = 60.0


@dataclass(frozen=True)
class Activity:
    """One Strava activity, with the fields the event schema declares."""

    activity_id: int
    type: str
    name: str
    distance_m: float
    duration_s: float
    elevation_m: float
    calories: float | None
    start_at: datetime
    athlete_id: int | None

    def payload(self) -> dict[str, Any]:
        """Return the event payload; every field is a metric, no GPS, no heart rate."""
        return {
            "activity_id": self.activity_id,
            "type": self.type,
            "name": self.name,
            "distance_m": self.distance_m,
            "duration_s": self.duration_s,
            "elevation_m": self.elevation_m,
            "calories": self.calories,
            "start_at": self.start_at.isoformat(),
            "athlete_id": self.athlete_id or 0,
        }


def _activity_from_dict(raw: dict[str, Any]) -> Activity:
    """Build an Activity from the normalised dict the client returns."""
    start = datetime.fromisoformat(raw["start_at"])
    return Activity(
        activity_id=raw["activity_id"],
        type=raw["type"],
        name=raw["name"],
        distance_m=raw["distance_m"],
        duration_s=raw["duration_s"],
        elevation_m=raw["elevation_m"],
        calories=raw.get("calories"),
        start_at=start,
        athlete_id=raw.get("athlete_id"),
    )


def check_options(
    *,
    poll_seconds: float = DEFAULT_POLL_SECONDS,
    backfill_days: int = DEFAULT_BACKFILL_DAYS,
    max_activities: int = 50,
) -> None:
    """Refuse bounds this connector cannot honour, before any durable state is created."""
    if poll_seconds <= 0:
        raise ValueError("--poll must be positive")
    if backfill_days < 1:
        raise ValueError("--backfill-days must be positive")
    if max_activities < 1:
        raise ValueError("--max-activities must be positive")


class Connector:
    """Own the durable activity cursor and queue each unreported activity exactly once."""

    def __init__(
        self,
        runtime: AppRuntime,
        client: StravaClient,
        token_provider: Any,
        *,
        poll_seconds: float = DEFAULT_POLL_SECONDS,
        backfill_days: int = DEFAULT_BACKFILL_DAYS,
        max_activities: int = 50,
    ) -> None:
        check_options(
            poll_seconds=poll_seconds,
            backfill_days=backfill_days,
            max_activities=max_activities,
        )
        self.runtime = runtime
        self.client = client
        self.token_provider = token_provider
        self.poll_seconds = poll_seconds
        self.backfill_days = backfill_days
        self.max_activities = max_activities
        self.lock = asyncio.Lock()
        self.last_attempt_at: str | None = None
        self.last_success_at: str | None = None
        self.last_error: str | None = None
        self.last_error_reason: str | None = None
        self.last_counts: dict[str, int] = {}
        with runtime.transaction() as conn:
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {ACTIVITIES_TABLE} ("
                "activity_id INTEGER PRIMARY KEY, type TEXT NOT NULL, name TEXT NOT NULL, "
                "distance_m REAL NOT NULL, duration_s REAL NOT NULL, "
                "elevation_m REAL NOT NULL, calories REAL, start_at TEXT NOT NULL, "
                "athlete_id INTEGER, recorded_at TEXT NOT NULL)"
            )
            mark = read_value(conn, CURSOR_KEY)
            self.cursor: datetime | None = (
                datetime.fromisoformat(mark) if mark is not None else None
            )
            remembered = read_value(conn, CONNECTED_KEY)
            self.connected: bool | None = None if remembered is None else remembered == "1"
            athlete = read_value(conn, ATHLETE_KEY)
            self.athlete_id: int | None = int(athlete) if athlete is not None else None
        runtime.on_new_install(self._reset_for_new_install)

    def _reset_for_new_install(self, conn: sqlite3.Connection) -> None:
        """Forget this connector's cursor and reported activities on a real install switch."""
        conn.execute(f"DELETE FROM {ACTIVITIES_TABLE}")
        conn.execute(
            "DELETE FROM kv WHERE key IN (?, ?, ?)",
            (CURSOR_KEY, CONNECTED_KEY, ATHLETE_KEY),
        )
        self.cursor = None
        self.connected = None
        self.athlete_id = None
        self.last_counts.clear()

    def _start_time(self) -> datetime:
        """Return the backfill start: the cursor if set, otherwise ``backfill_days`` ago."""
        if self.cursor is not None:
            return self.cursor
        return datetime.now(UTC) - timedelta(days=self.backfill_days)

    def _commit(self, activities: list[Activity], athlete_id: int | None) -> int:
        """Insert the page, its events and the new cursor in one transaction."""
        fresh: list[Activity] = []
        recovering = self.connected is False
        announce_connected = self.connected is not True
        newest = max((a.start_at for a in activities), default=None)
        with self.runtime.transaction() as conn:
            for activity in activities:
                inserted = conn.execute(
                    f"INSERT OR IGNORE INTO {ACTIVITIES_TABLE} "
                    "(activity_id, type, name, distance_m, duration_s, elevation_m, calories, "
                    "start_at, athlete_id, recorded_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        activity.activity_id,
                        activity.type,
                        activity.name,
                        activity.distance_m,
                        activity.duration_s,
                        activity.elevation_m,
                        activity.calories,
                        activity.start_at.isoformat(),
                        activity.athlete_id,
                        datetime.now(UTC).isoformat(),
                    ),
                )
                if inserted.rowcount:
                    fresh.append(activity)
            for activity in fresh:
                self.runtime.queue_event(
                    conn,
                    "strava.activity_recorded",
                    activity.payload(),
                    occurred_at=activity.start_at,
                )
            if newest is not None:
                write_value(conn, CURSOR_KEY, newest.isoformat())
            if athlete_id is not None:
                write_value(conn, ATHLETE_KEY, str(athlete_id))
            if announce_connected:
                write_value(conn, CONNECTED_KEY, "1")
                if recovering:
                    self.runtime.queue_event(
                        conn,
                        "strava.activities_available",
                        {"activities_seen": len(fresh), "backfill_days": self.backfill_days},
                    )
        if newest is not None:
            self.cursor = newest
        if athlete_id is not None:
            self.athlete_id = athlete_id
        if announce_connected:
            self.connected = True
        self.last_counts = {"activities": len(fresh), "read": len(activities)}
        return len(fresh)

    def _outage(self, exc: Exception) -> None:
        """Record a typed reason and tell PPMA once per outage, never per poll."""
        if isinstance(exc, StravaTokenExpired):
            reason = "token_expired"
        elif isinstance(exc, StravaRateLimited):
            reason = "rate_limited"
        elif isinstance(exc, StravaUnavailable):
            reason = "unreachable"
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
                    "strava.activities_unavailable",
                    {"reason": reason, "detail": str(exc)[:300]},
                )
        self.connected = False

    async def sync_once(self) -> int:
        """Read Strava once and return how many new activities were reported."""
        async with self.lock:
            self.last_attempt_at = datetime.now(UTC).isoformat()
            token = self.token_provider()
            try:
                if self.athlete_id is None:
                    athlete = await self.client.get_athlete(token)
                    self.athlete_id = athlete.get("athlete_id")
                activities_raw = await self.client.list_activities(
                    token,
                    after=self._start_time(),
                    limit=self.max_activities,
                )
            except StravaError as exc:
                self._outage(exc)
                raise
            activities = [_activity_from_dict(raw) for raw in activities_raw]
            activities.sort(key=lambda a: a.start_at)
            count = self._commit(activities, self.athlete_id)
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
                    logger.info("queued %d Strava activity events", count)
            except StravaRateLimited as exc:
                failures += 1
                delay = exc.retry_after or min(self.poll_seconds * (2 ** min(failures, 5)), 300.0)
                if failures == 1 or failures & (failures - 1) == 0:
                    logger.warning(
                        "Strava rate limit (%s attempts); next in %.1fs", failures, delay
                    )
            except StravaTokenExpired:
                failures += 1
                delay = min(self.poll_seconds * (2 ** min(failures, 5)), 300.0)
                if failures == 1 or failures & (failures - 1) == 0:
                    logger.warning("Strava token expired (%s attempts); refresh needed", failures)
            except Exception:
                failures += 1
                delay = min(self.poll_seconds * (2 ** min(failures, 5)), 60.0)
                if failures == 1 or failures & (failures - 1) == 0:
                    logger.exception(
                        "Strava read failed (%s attempts); next attempt in %.1fs",
                        failures,
                        delay,
                    )
            await asyncio.sleep(delay)


def summary(connector: Connector) -> dict[str, Any]:
    """Return status fields that name no activity details beyond counts and times."""
    return {
        "athlete_id": connector.athlete_id,
        "connected": connector.connected,
        "cursor": connector.cursor.isoformat() if connector.cursor else None,
        "backfill_days": connector.backfill_days,
        "last_attempt_at": connector.last_attempt_at,
        "last_success_at": connector.last_success_at,
        "last_error": connector.last_error,
        "last_error_reason": connector.last_error_reason,
        "counts": dict(connector.last_counts),
    }
