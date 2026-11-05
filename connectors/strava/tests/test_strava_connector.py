"""Tests for the Strava connector against a fake upstream (#2322)."""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma_strava.client import (
    StravaRateLimited,
    StravaTokenExpired,
    StravaUnavailable,
    _normalise_activity,
)
from ppma_strava.connector import (
    Connector,
    check_options,
)
from ppma_strava.manifest import APP, MANIFEST, manifest


class TestManifest:
    """The manifest declares the right app, events and tools."""

    def test_app_name(self) -> None:
        assert MANIFEST.app == APP
        assert MANIFEST.app == "strava"

    def test_display_name_is_read_only(self) -> None:
        assert "read-only" in MANIFEST.display_name.lower()

    def test_emits_activity_recorded(self) -> None:
        types = {event.type for event in MANIFEST.emits}
        assert "strava.activity_recorded" in types

    def test_emits_unavailable_and_available(self) -> None:
        types = {event.type for event in MANIFEST.emits}
        assert "strava.activities_unavailable" in types
        assert "strava.activities_available" in types

    def test_no_write_tools(self) -> None:
        """Strava is read-only; no tool may have a CREATE/UPDATE/DELETE effect."""
        from ppma_contracts.manifest import ToolEffect

        for tool in MANIFEST.tools:
            assert tool.effect in (ToolEffect.NONE,), f"{tool.name} has effect {tool.effect}"

    def test_manifest_function_returns_same(self) -> None:
        assert manifest().app == MANIFEST.app


class TestNormaliseActivity:
    """The normaliser extracts the fields the manifest declares."""

    def _raw(self, **overrides: Any) -> dict[str, Any]:
        base = {
            "id": 12345,
            "type": "Run",
            "name": "Morning Run",
            "distance": 5000.0,
            "moving_time": 1800,
            "total_elevation_gain": 50.0,
            "calories": 300,
            "start_date": "2026-11-05T08:00:00Z",
            "athlete": {"id": 99},
        }
        base.update(overrides)
        return base

    def test_basic_activity(self) -> None:
        result = _normalise_activity(self._raw())
        assert result["activity_id"] == 12345
        assert result["type"] == "Run"
        assert result["name"] == "Morning Run"
        assert result["distance_m"] == 5000.0
        assert result["duration_s"] == 1800.0
        assert result["elevation_m"] == 50.0
        assert result["calories"] == 300
        assert result["athlete_id"] == 99

    def test_missing_id_is_unavailable(self) -> None:
        with pytest.raises(StravaUnavailable, match="no usable id"):
            _normalise_activity(self._raw(id="not-an-int"))

    def test_missing_start_time_is_unavailable(self) -> None:
        with pytest.raises(StravaUnavailable, match="no start time"):
            _normalise_activity(self._raw(start_date=None))

    def test_defaults_for_missing_metrics(self) -> None:
        raw = self._raw(distance=None, moving_time=None, total_elevation_gain=None)
        result = _normalise_activity(raw)
        assert result["distance_m"] == 0.0
        assert result["duration_s"] == 0.0
        assert result["elevation_m"] == 0.0


class TestCheckOptions:
    """The option checker refuses bounds the connector cannot honour."""

    def test_defaults_are_accepted(self) -> None:
        check_options()

    def test_zero_poll_is_refused(self) -> None:
        with pytest.raises(ValueError, match="positive"):
            check_options(poll_seconds=0)

    def test_negative_backfill_is_refused(self) -> None:
        with pytest.raises(ValueError, match="positive"):
            check_options(backfill_days=0)

    def test_zero_max_activities_is_refused(self) -> None:
        with pytest.raises(ValueError, match="positive"):
            check_options(max_activities=0)


class FakeRuntime:
    """A minimal AppRuntime stand-in for connector tests."""

    def __init__(self, tmp_path: Path) -> None:
        self.db_path = tmp_path / "test.db"
        self._conn = sqlite3.connect(self.db_path)
        self._conn.execute("CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT)")
        self.events: list[tuple[str, dict[str, Any], datetime | None]] = []

    def transaction(self) -> sqlite3.Connection:
        return self._conn

    def queue_event(
        self,
        conn: sqlite3.Connection,
        event_type: str,
        payload: dict[str, Any],
        *,
        occurred_at: datetime | None = None,
    ) -> None:
        self.events.append((event_type, payload, occurred_at))

    def on_new_install(self, callback: Any) -> None:
        self._reset_callback = callback

    def close(self) -> None:
        self._conn.close()


class FakeStravaClient:
    """A fake Strava client that returns scripted activities."""

    def __init__(self, activities: list[dict[str, Any]] | None = None) -> None:
        self._activities = activities or []
        self._athlete = {"athlete_id": 42, "name": "Test Athlete"}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def list_activities(
        self, token: str, *, after: datetime | None = None, limit: int = 30
    ) -> list[dict[str, Any]]:
        self.calls.append(("list_activities", {"after": after, "limit": limit}))
        return [_normalise_activity(a) for a in self._activities]

    async def get_activity(self, token: str, activity_id: int) -> dict[str, Any]:
        self.calls.append(("get_activity", {"activity_id": activity_id}))
        for activity in self._activities:
            if activity.get("id") == activity_id:
                return _normalise_activity(activity)
        raise StravaUnavailable(f"activity {activity_id} not found")

    async def get_athlete(self, token: str) -> dict[str, Any]:
        self.calls.append(("get_athlete", {}))
        return self._athlete


def _make_activity(activity_id: int, *, hours_ago: float = 0, type_: str = "Run") -> dict[str, Any]:
    """Build one raw Strava activity dict, ``hours_ago`` before now."""
    start = datetime.now(UTC) - timedelta(hours=hours_ago)
    return {
        "id": activity_id,
        "type": type_,
        "name": f"Activity {activity_id}",
        "distance": 5000.0,
        "moving_time": 1800,
        "total_elevation_gain": 50.0,
        "calories": 300,
        "start_date": start.isoformat(),
        "athlete": {"id": 42},
    }


class TestConnector:
    """The connector commits activities once and reports outages."""

    @pytest.fixture
    def runtime(self, tmp_path: Path) -> FakeRuntime:
        return FakeRuntime(tmp_path)

    @pytest.fixture
    def client(self) -> FakeStravaClient:
        return FakeStravaClient()

    def _connector(
        self, runtime: FakeRuntime, client: FakeStravaClient, **kwargs: Any
    ) -> Connector:
        return Connector(
            runtime,  # type: ignore[arg-type]
            client,  # type: ignore[arg-type]
            lambda: "fake-token",
            **kwargs,
        )

    def test_first_sync_reports_new_activities(
        self, runtime: FakeRuntime, client: FakeStravaClient
    ) -> None:
        client._activities = [_make_activity(1, hours_ago=2), _make_activity(2, hours_ago=1)]
        connector = self._connector(runtime, client)
        count = asyncio.run(connector.sync_once())
        assert count == 2
        assert len(runtime.events) == 2
        assert runtime.events[0][0] == "strava.activity_recorded"
        assert runtime.events[1][0] == "strava.activity_recorded"

    def test_second_sync_does_not_repeat(
        self, runtime: FakeRuntime, client: FakeStravaClient
    ) -> None:
        client._activities = [_make_activity(1, hours_ago=2)]
        connector = self._connector(runtime, client)
        asyncio.run(connector.sync_once())
        assert len(runtime.events) == 1
        client._activities.append(_make_activity(1, hours_ago=2))
        asyncio.run(connector.sync_once())
        assert len(runtime.events) == 1

    def test_new_activity_after_cursor(
        self, runtime: FakeRuntime, client: FakeStravaClient
    ) -> None:
        client._activities = [_make_activity(1, hours_ago=2)]
        connector = self._connector(runtime, client)
        asyncio.run(connector.sync_once())
        assert len(runtime.events) == 1
        client._activities = [_make_activity(1, hours_ago=2), _make_activity(2, hours_ago=1)]
        asyncio.run(connector.sync_once())
        assert len(runtime.events) == 2

    def test_token_expired_reports_outage(self, runtime: FakeRuntime) -> None:
        class FailingClient(FakeStravaClient):
            async def get_athlete(self, token: str) -> dict[str, Any]:
                raise StravaTokenExpired("token expired")

        client = FailingClient()
        connector = self._connector(runtime, client)
        with pytest.raises(StravaTokenExpired):
            asyncio.run(connector.sync_once())
        assert any(event[0] == "strava.activities_unavailable" for event in runtime.events)
        unavailable = [e for e in runtime.events if e[0] == "strava.activities_unavailable"]
        assert unavailable[0][1]["reason"] == "token_expired"

    def test_rate_limited_reports_outage(self, runtime: FakeRuntime) -> None:
        class FailingClient(FakeStravaClient):
            async def get_athlete(self, token: str) -> dict[str, Any]:
                raise StravaRateLimited(retry_after=60.0)

        client = FailingClient()
        connector = self._connector(runtime, client)
        with pytest.raises(StravaRateLimited):
            asyncio.run(connector.sync_once())
        unavailable = [e for e in runtime.events if e[0] == "strava.activities_unavailable"]
        assert unavailable[0][1]["reason"] == "rate_limited"

    def test_recovery_announces_available(
        self, runtime: FakeRuntime, client: FakeStravaClient
    ) -> None:
        class SometimesFailing(FakeStravaClient):
            fail = True

            async def get_athlete(self, token: str) -> dict[str, Any]:
                if self.fail:
                    self.fail = False
                    raise StravaTokenExpired("expired once")
                return await super().get_athlete(token)

        failing_client = SometimesFailing()
        failing_client._activities = [_make_activity(1)]
        connector = self._connector(runtime, failing_client)
        with pytest.raises(StravaTokenExpired):
            asyncio.run(connector.sync_once())
        assert connector.connected is False
        asyncio.run(connector.sync_once())
        assert connector.connected is True
        available_events = [e for e in runtime.events if e[0] == "strava.activities_available"]
        assert len(available_events) == 1
