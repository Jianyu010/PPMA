"""Gmail REST reads against the authenticated mailbox; no mutating methods exist."""

import re
from typing import Any

from ppma_bridge.google.http import GoogleHTTP


class GmailAPI:
    """Only GET profile, message listing, message reads and incremental history."""

    def __init__(self, http: GoogleHTTP) -> None:
        self.http = http

    async def profile(self) -> dict[str, Any]:
        return await self.http.request("GET", "/users/me/profile")

    async def messages(self, page: str | None) -> dict[str, Any]:
        params: dict[str, str | int] = {
            "maxResults": 100,
            "q": "-in:sent -in:draft -in:spam -in:trash",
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

    async def history(self, cursor: str, page: str | None) -> dict[str, Any]:
        params: dict[str, str | int] = {
            "startHistoryId": cursor,
            "historyTypes": "messageAdded",
            "maxResults": 100,
        }
        if page:
            params["pageToken"] = page
        return await self.http.request("GET", "/users/me/history", params=params)
