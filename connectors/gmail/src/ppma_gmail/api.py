"""Gmail REST reads against the authenticated mailbox; no mutating methods exist."""

import re
from typing import Any

from ppma_bridge.google.http import GoogleHTTP

# The first snapshot reads only this recent mail; history brings everything after it (#749).
WINDOW_DAYS = 30
HISTORY_TYPES = ("messageAdded", "labelAdded", "labelRemoved", "messageDeleted")
"""What the history sync asks for: new mail, and the label and delete changes that say a thread
was archived, read or trashed (ADR-0041 point 8)."""


class GmailAPI:
    """Only GET profile, message listing, message and thread reads and incremental history."""

    def __init__(self, http: GoogleHTTP, *, window_days: int = WINDOW_DAYS) -> None:
        if type(window_days) is not int or not 1 <= window_days <= 3650:
            raise ValueError("window_days must be a whole number of days from 1 to 3650")
        self.http, self.window_days = http, window_days

    @property
    def query(self) -> str:
        return f"-in:sent -in:draft -in:spam -in:trash newer_than:{self.window_days}d"

    async def profile(self) -> dict[str, Any]:
        return await self.http.request("GET", "/users/me/profile")

    async def messages(self, page: str | None) -> dict[str, Any]:
        params: dict[str, str | int] = {
            "maxResults": 100,
            "q": self.query,
        }
        if page:
            params["pageToken"] = page
        return await self.http.request("GET", "/users/me/messages", params=params)

    async def get(self, identifier: str) -> dict[str, Any]:
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", identifier):
            raise ValueError("invalid Gmail message id")
        return await self.http.request(
            "GET", "/users/me/messages/" + identifier, params={"format": "full"}
        )

    async def thread(self, identifier: str) -> dict[str, Any]:
        """Every message of one thread with its labels and subject, never a body (#1007)."""
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", identifier):
            raise ValueError("invalid Gmail thread id")
        return await self.http.request(
            "GET",
            "/users/me/threads/" + identifier,
            params={"format": "metadata", "metadataHeaders": ["Subject"]},
        )

    async def history(self, cursor: str, page: str | None) -> dict[str, Any]:
        params: dict[str, str | int | list[str]] = {
            "startHistoryId": cursor,
            "historyTypes": list(HISTORY_TYPES),
            "maxResults": 100,
        }
        if page:
            params["pageToken"] = page
        return await self.http.request("GET", "/users/me/history", params=params)
