"""One AnkiConnect action per loopback POST, with typed failures (#1002).

AnkiConnect is a small local JSON API: a request is ``{"action", "version", "params"}`` and the
answer is ``{"result": ..., "error": null | str}``. Nothing here reaches an Anki sync service or
any other host: the URL must be a loopback address without credentials, a path or a query, and
every failure says which kind it was so the connector can report *why* reviews are missing rather
than pretending there were none.
"""

from __future__ import annotations

from typing import Any

import httpx
from ppma_bridge.local import BridgeError, local_url

DEFAULT_URL = "http://127.0.0.1:8765"
API_VERSION = 6
DEFAULT_TIMEOUT = 10.0


class AnkiUnavailable(RuntimeError):
    """AnkiConnect is not running, not reachable, or is not answering as AnkiConnect."""


class AnkiRefused(RuntimeError):
    """AnkiConnect answered and refused the action; nothing was written."""


class AnkiConnect:
    """A bounded client for the AnkiConnect add-on on the owner's own machine."""

    def __init__(
        self,
        url: str = DEFAULT_URL,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        try:
            self.url = local_url(url)
        except BridgeError as exc:
            raise AnkiUnavailable(str(exc)) from exc
        self._http = httpx.AsyncClient(
            timeout=timeout,
            trust_env=False,
            follow_redirects=False,
            transport=transport,
        )

    async def call(self, action: str, **params: Any) -> Any:
        """Run one action and return its result, or raise a typed failure."""
        try:
            response = await self._http.post(
                self.url,
                json={"action": action, "version": API_VERSION, "params": params},
            )
        except httpx.HTTPError as exc:
            raise AnkiUnavailable(f"AnkiConnect is not reachable at {self.url}.") from exc
        if response.status_code != 200:
            raise AnkiUnavailable(f"AnkiConnect answered HTTP {response.status_code}.")
        try:
            body = response.json()
        except ValueError as exc:
            raise AnkiUnavailable("AnkiConnect answered something that is not JSON.") from exc
        if not isinstance(body, dict) or "error" not in body or "result" not in body:
            # A proxy, a captive page or another local service: never read that as "no reviews".
            raise AnkiUnavailable("AnkiConnect answered with an unexpected body.")
        if body["error"] is not None:
            raise AnkiRefused(str(body["error"]))
        return body["result"]

    async def version(self) -> int:
        """Return the add-on's API version, refusing one this connector cannot speak."""
        reported = await self.call("version")
        if not isinstance(reported, int) or reported < API_VERSION:
            raise AnkiUnavailable(
                f"AnkiConnect reports API version {reported}; {API_VERSION} or newer is required."
            )
        return reported

    async def aclose(self) -> None:
        await self._http.aclose()
