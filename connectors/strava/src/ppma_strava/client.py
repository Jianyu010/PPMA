"""Strava HTTP client: OAuth2 token refresh and activity reads (#2322).

The client speaks to ``www.strava.com/api/v3``. Every request carries the owner's bearer token;
a 401 means the token is expired and must be refreshed through the bridge vault. The client
never stores a token: it is passed in on each call.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx

DEFAULT_BASE_URL = "https://www.strava.com/api/v3"
DEFAULT_TIMEOUT = 30.0
PAGE_SIZE = 30


class StravaError(Exception):
    """Base for Strava client errors the connector surfaces as events."""


class StravaTokenExpired(StravaError):
    """The access token was refused (401); the bridge must refresh it."""


class StravaRateLimited(StravaError):
    """Strava answered 429; the connector backs off and reports liveness."""

    def __init__(self, retry_after: float | None = None) -> None:
        self.retry_after = retry_after
        message = f"rate limited; retry after {retry_after}s" if retry_after else "rate limited"
        super().__init__(message)


class StravaUnavailable(StravaError):
    """Strava could not be reached (network error, DNS, timeout)."""


class StravaClient:
    """Read-only Strava API client; the token is passed in, never stored.

    The client itself is stateless apart from the base URL and timeout. Token refresh is
    the bridge host's responsibility; the connector reports expiry and lets the host restart.
    """

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout

    async def list_activities(
        self,
        token: str,
        *,
        after: datetime | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Return activities newer than ``after``, newest first, with pagination.

        The Strava API returns activities as JSON objects; the client extracts the fields
        the manifest declares and drops everything else (no GPS, no heart rate, no photos).
        Pagination is handled transparently: the method fetches all pages until the API
        returns fewer than ``per_page`` rows. If ``limit`` is set, at most that many
        activities are returned.
        """
        activities: list[dict[str, Any]] = []
        page = 1
        per_page = PAGE_SIZE
        while True:
            params: dict[str, Any] = {"per_page": per_page, "page": page}
            if after is not None:
                params["after"] = int(after.timestamp())
            answer = await self._get(token, "/athlete/activities", params=params)
            if not isinstance(answer, list):
                raise StravaUnavailable("Strava did not answer with an activity list.")
            page_activities = [
                _normalise_activity(item) for item in answer if isinstance(item, dict)
            ]
            activities.extend(page_activities)
            if len(page_activities) < per_page:
                break
            if limit is not None and len(activities) >= limit:
                break
            page += 1
        if limit is not None:
            activities = activities[:limit]
        return activities

    async def get_activity(self, token: str, activity_id: int) -> dict[str, Any]:
        """Return one activity by id; used to fill in details the list omits."""
        answer = await self._get(token, f"/activities/{activity_id}")
        if not isinstance(answer, dict):
            raise StravaUnavailable("Strava did not answer with an activity.")
        return _normalise_activity(answer)

    async def get_athlete(self, token: str) -> dict[str, Any]:
        """Return the authenticated athlete; proves the token works and names the owner."""
        answer = await self._get(token, "/athlete")
        if not isinstance(answer, dict):
            raise StravaUnavailable("Strava did not answer with an athlete.")
        athlete_id = answer.get("id")
        if not isinstance(athlete_id, int):
            raise StravaUnavailable("Strava athlete has no usable id.")
        return {
            "athlete_id": athlete_id,
            "name": f"{answer.get('firstname', '')} {answer.get('lastname', '')}".strip() or None,
        }

    async def _get(self, token: str, path: str, *, params: dict[str, Any] | None = None) -> Any:
        """One authenticated GET; 401 is a token error, 429 is rate-limit, 5xx is unreachable."""
        url = f"{self._base_url}{path}"
        try:
            async with httpx.AsyncClient(
                base_url=url,
                timeout=self._timeout,
                trust_env=False,
                headers={"authorization": f"Bearer {token}"},
            ) as http:
                response = await http.get(url, params=params)
        except httpx.ConnectError as exc:
            raise StravaUnavailable(f"Strava is not reachable: {exc}") from exc
        except httpx.TimeoutException as exc:
            raise StravaUnavailable(f"Strava did not answer in time: {exc}") from exc
        if response.status_code == 401:
            raise StravaTokenExpired("the Strava token was refused")
        if response.status_code == 429:
            retry = response.headers.get("retry-after")
            retry_after = float(retry) if retry and retry.isdigit() else None
            raise StravaRateLimited(retry_after)
        if response.status_code >= 500:
            raise StravaUnavailable(f"Strava answered {response.status_code}")
        if response.status_code != 200:
            raise StravaError(f"Strava answered {response.status_code}: {response.text[:200]}")
        return response.json()


def _normalise_activity(raw: dict[str, Any]) -> dict[str, Any]:
    """Extract the fields the manifest declares from a raw Strava activity.

    Strava returns many fields; the connector keeps only what the event schema declares:
    id, type, name, distance, duration, elevation, calories, start time, updated time.
    """
    activity_id = raw.get("id")
    if not isinstance(activity_id, int):
        raise StravaUnavailable(f"Strava activity has no usable id: {raw.get('id')!r}")
    start = raw.get("start_date") or raw.get("start_date_local")
    if not isinstance(start, str):
        raise StravaUnavailable(f"Strava activity {activity_id} has no start time.")
    try:
        start_at = datetime.fromisoformat(start.replace("Z", "+00:00"))
    except ValueError as exc:
        raise StravaUnavailable(
            f"Strava activity {activity_id} has an unparseable start time."
        ) from exc
    updated = raw.get("updated_at")
    if not isinstance(updated, str):
        raise StravaUnavailable(f"Strava activity {activity_id} has no updated time.")
    try:
        updated_at = datetime.fromisoformat(updated.replace("Z", "+00:00"))
    except ValueError as exc:
        raise StravaUnavailable(
            f"Strava activity {activity_id} has an unparseable updated time."
        ) from exc
    athlete = raw.get("athlete")
    athlete_id = athlete.get("id") if isinstance(athlete, dict) else None
    return {
        "activity_id": activity_id,
        "type": str(raw.get("type", "Other")),
        "name": str(raw.get("name", "")),
        "distance_m": float(raw.get("distance") or 0),
        "duration_s": float(raw.get("moving_time") or raw.get("elapsed_time") or 0),
        "elevation_m": float(raw.get("total_elevation_gain") or 0),
        "calories": raw.get("calories"),
        "start_at": start_at.astimezone(UTC).isoformat(),
        "updated_at": updated_at.astimezone(UTC).isoformat(),
        "athlete_id": athlete_id,
    }
