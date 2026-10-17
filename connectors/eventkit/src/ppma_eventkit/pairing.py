"""Link through PPMA's *Link your apps*, the way the suite's native apps do (PPMA#290, #379).

The connector advertises itself in a private discovery file (address plus a pairing key). PPMA's
bridge reads it, fetches ``/_ppma/descriptor``, mints an app token and hands it over with
``PUT /_ppma/connection``. Only the bridge, holding the key, can reach these routes, and only from
this computer. #391's App SDK will replace this module.
"""

import asyncio
import hmac
import json
import logging
import os
import secrets
from contextlib import suppress
from importlib.metadata import version
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import Field, SecretStr

from ppma_contracts.base import ContractModel
from ppma_eventkit.client import ContractClient
from ppma_eventkit.connector import Connector
from ppma_eventkit.manifest import APP, MANIFEST
from ppma_eventkit.state import write_private

logger = logging.getLogger(__name__)

LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def discovery_root() -> Path:
    """The shared per-user discovery directory PPMA's bridge reads (``PPMA_NATIVE_DIR``)."""
    return Path(os.environ.get("PPMA_NATIVE_DIR", "~/.local/share/ppma-native")).expanduser()


def local_url(value: str) -> str:
    """Accept only a plain loopback HTTP address."""
    parts = urlsplit(value)
    if (
        parts.scheme != "http"
        or parts.hostname not in LOOPBACK
        or parts.username
        or parts.password
        or parts.path not in {"", "/"}
        or parts.query
        or parts.fragment
    ):
        raise ValueError("PPMA must use a local HTTP address")
    host = "[::1]" if parts.hostname == "::1" else "127.0.0.1"
    return f"http://{host}:{parts.port or 80}"


class Connection(ContractModel):
    """What the bridge hands over; kept only in this app's private file."""

    ppma_url: str
    space: str = Field(pattern="^me$")
    token: SecretStr


class Pairing:
    """Keeps at most one PPMA link and the connector task that runs on it."""

    def __init__(self, connector: Connector, data_dir: Path, address: str) -> None:
        self.connector = connector
        self.address = address
        self.file = data_dir / "connection.json"
        self.discovery_file = discovery_root() / f"{APP}.json"
        self.key = secrets.token_urlsafe(32)
        self.connection: Connection | None = None
        self.client: ContractClient | None = None
        self.task: asyncio.Task[None] | None = None
        self.last_error: str | None = None
        self.lock = asyncio.Lock()

    async def start(self) -> None:
        """Restore a saved link, then advertise."""
        if self.file.exists():
            try:
                saved = Connection.model_validate_json(self.file.read_text(encoding="utf-8"))
                await self.connect(saved, validate=False, persist=False)
            except (OSError, ValueError, httpx.HTTPError) as exc:
                logger.warning("Ignoring the saved PPMA link (%s); link again.", type(exc).__name__)
        write_private(
            self.discovery_file,
            {"app_id": APP, "address": self.address, "pairing_key": self.key},
        )

    async def stop(self) -> None:
        await self._stop_task()
        with suppress(OSError, ValueError):
            if json.loads(self.discovery_file.read_text("utf-8")).get("pairing_key") == self.key:
                self.discovery_file.unlink()

    async def _stop_task(self) -> None:
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        if self.client is not None:
            await self.client.aclose()
            self.client = None

    def _watch(self, task: asyncio.Task[None]) -> None:
        if not task.cancelled() and task.exception() is not None:
            self.last_error = type(task.exception()).__name__
            logger.error("The connector stopped unexpectedly (%s).", self.last_error)

    async def connect(
        self, body: Connection, *, validate: bool = True, persist: bool = True
    ) -> None:
        """Check the token by registering the manifest, then switch to the new link."""
        body = body.model_copy(update={"ppma_url": local_url(body.ppma_url)})
        async with self.lock:
            if self.connection is not None and self.connection.ppma_url != body.ppma_url:
                raise ValueError("Unlink the previous PPMA before linking another install")
            client = ContractClient(
                body.ppma_url, body.token.get_secret_value(), space=body.space, app=APP
            )
            try:
                if validate:
                    await client.register_manifest(MANIFEST)
                if persist:
                    write_private(
                        self.file,
                        {**body.model_dump(mode="json"), "token": body.token.get_secret_value()},
                    )
            except BaseException:
                await client.aclose()
                raise
            await self._stop_task()
            state = self.connector.state
            if state.linked_to != body.ppma_url:
                # Another PPMA install: its memory has none of this history yet.
                state.linked_to, state.imported, state.cursor = body.ppma_url, False, None
                # Command ids belong to the previous install; its outcomes and attributions too.
                state.outbox, state.created_by, state.outcomes = [], {}, {}
            elif persist:
                # A new token is a new stream identity; never resume the old cursor.
                state.cursor = None
            self.connector.state_file.save(state)
            self.client, self.connection, self.last_error = client, body, None
            self.task = asyncio.create_task(self.connector.run(client), name=f"{APP}-connector")
            self.task.add_done_callback(self._watch)

    async def disconnect(self) -> None:
        async with self.lock:
            await self._stop_task()
            self.connection = None
            self.connector.state.cursor = None
            self.connector.state_file.save(self.connector.state)
            self.file.unlink(missing_ok=True)

    def status(self) -> dict[str, Any]:
        client = self.client
        return {
            "linked": self.connection is not None,
            "connected": client is not None and client.connected,
            "ppma_url": self.connection.ppma_url if self.connection else None,
            "space": self.connection.space if self.connection else None,
            "last_seen_at": client.last_seen_at.isoformat()
            if client and client.last_seen_at
            else None,
            "error": self.last_error,
        }

    def router(self) -> APIRouter:
        """The pairing routes; local, key-checked, never for a browser."""

        def guard(request: Request, response: Response) -> None:
            host = request.client.host if request.client else None
            if host not in LOOPBACK or request.headers.get("origin"):
                raise HTTPException(403, "Pairing is local to this computer")
            key = request.headers.get("X-PPMA-Pairing-Key", "")
            if not hmac.compare_digest(key.encode(), self.key.encode()):
                raise HTTPException(403, "Invalid pairing key")
            response.headers["Cache-Control"] = "no-store"

        router = APIRouter(dependencies=[Depends(guard)])

        @router.get("/_ppma/descriptor")
        async def descriptor() -> dict[str, Any]:
            return {
                "protocol": 1,
                "contract_version": version("ppma-contracts"),
                "manifest": MANIFEST.model_dump(mode="json"),
            }

        @router.get("/_ppma/connection")
        async def connection() -> dict[str, Any]:
            return self.status()

        @router.put("/_ppma/connection")
        async def link(body: Connection) -> dict[str, Any]:
            try:
                await self.connect(body)
            except (OSError, httpx.HTTPError) as exc:
                raise HTTPException(502, "Could not validate the PPMA connection") from exc
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            return self.status()

        @router.delete("/_ppma/connection", status_code=204)
        async def unlink() -> Response:
            await self.disconnect()
            return Response(status_code=204, headers={"Cache-Control": "no-store"})

        return router
