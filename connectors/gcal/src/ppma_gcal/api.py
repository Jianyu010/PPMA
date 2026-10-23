"""Google Calendar REST operations; no PPMA internals and no other connector's data."""

import re
from typing import Any
from urllib.parse import quote

from ppma_bridge.google.http import GoogleHTTP


class CalendarAPI:
    """Same transport for real Google Calendar and its offline HTTP fake."""

    def __init__(self, http: GoogleHTTP, calendar_id: str = "primary") -> None:
        if calendar_id in {"", ".", ".."} or "/" in calendar_id:
            raise ValueError("invalid calendar id")
        self.http = http
        self.path = f"/calendars/{quote(calendar_id, safe='')}/events"

    async def changes(self, cursor: str | None, page: str | None) -> dict[str, Any]:
        params: dict[str, str | int] = {"maxResults": 250, "showDeleted": "true"}
        if cursor is not None:
            params["syncToken"] = cursor
        if page is not None:
            params["pageToken"] = page
        return await self.http.request("GET", self.path, params=params)

    async def get(self, identifier: str) -> dict[str, Any]:
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", identifier):
            raise ValueError("invalid Calendar event id")
        return await self.http.request("GET", self.path + "/" + identifier)

    async def insert(self, record: dict[str, Any]) -> dict[str, Any]:
        return await self.http.request("POST", self.path, body=record)

    async def update(
        self, identifier: str, record: dict[str, Any], *, etag: str | None = None
    ) -> dict[str, Any]:
        """``PATCH``: the fields named change, the event's other fields and tags stay.

        ``etag`` makes the write conditional: Google refuses it with 412 if the event changed
        since the caller read it, so a user's edit is never overwritten silently (#1001).
        """
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", identifier):
            raise ValueError("invalid Calendar event id")
        headers = {"If-Match": etag} if etag is not None else None
        return await self.http.request(
            "PATCH", self.path + "/" + identifier, body=record, headers=headers
        )
