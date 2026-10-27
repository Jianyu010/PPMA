"""Local native-app pairing; no PPMA internals or domain-specific knowledge (#186)."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import secrets
from contextlib import suppress
from importlib.metadata import version
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, SecretStr, ValidationError

from ppma_bridge.client import ContractClient
from ppma_bridge.local import DEFAULT_SPACE
from ppma_bridge.sdk.confirmations import Action, Confirmer, NotOffered, Stale
from ppma_bridge.sdk.credentials import ConnectionStorage
from ppma_bridge.sdk.dialogs import NullAsker
from ppma_bridge.sdk.files import write_private
from ppma_bridge.sdk.runtime import AppRuntime
from ppma_contracts.manifest import AppManifest

logger = logging.getLogger(__name__)


def managed() -> bool:
    """Opt-in pairing mode; existing direct PPMA_TOKEN launches keep working."""
    return os.environ.get("PPMA_LINK_MODE") == "bridge"


def pairing_space(configured: str) -> str:
    """Managed apps share the GUI's one space, including records queued before linking."""
    return DEFAULT_SPACE if managed() else configured


def _local_url(value: str) -> str:
    parts = urlsplit(value)
    if (
        parts.scheme != "http"
        or parts.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parts.username
        or parts.password
        or parts.path not in {"", "/"}
        or parts.query
        or parts.fragment
    ):
        raise ValueError("PPMA must use a local HTTP address")
    port = parts.port or 80
    host = "[::1]" if parts.hostname == "::1" else "127.0.0.1"
    return f"http://{host}:{port}"


def _advertise_url(value: str) -> str:
    """Turn supported local bind addresses into a loopback discovery address."""
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise ValueError("App must use a local HTTP bind address") from exc
    if (
        parts.scheme != "http"
        or parts.username
        or parts.password
        or parts.path not in {"", "/"}
        or parts.query
        or parts.fragment
    ):
        raise ValueError("App must use a local HTTP bind address")

    host = parts.hostname
    try:
        port = parts.port or 80
    except ValueError:
        host_port = parts.netloc.rsplit(":", 1)
        if len(host_port) != 2 or not host_port[1].isdigit():
            raise ValueError("App bind address has an invalid port") from None
        host, port_text = host_port
        host = host.strip("[]")
        port = int(port_text)

    if host is None:
        host_port = parts.netloc.rsplit(":", 1)
        if len(host_port) != 2 or not host_port[1].isdigit():
            raise ValueError("App bind address has an invalid port")
        host, port_text = host_port
        host = host.strip("[]")
        port = int(port_text)

    if not 1 <= port <= 65535:
        raise ValueError("App bind address has an invalid port")
    if host in {"127.0.0.1", "localhost", "0.0.0.0"}:
        advertise_host = "127.0.0.1"
    elif host in {"::1", "::"}:
        advertise_host = "[::1]"
    else:
        raise ValueError("App must bind to loopback or a wildcard local address")
    return f"http://{advertise_host}:{port}"


def _write(path: Path, body: dict[str, Any]) -> None:
    """Compatibility seam for native pairing's atomic file writer."""
    write_private(path, body)


class ConfirmationAnswer(BaseModel):
    """The owner's answer to one pending confirmation, from PPMA's Feed (#1650)."""

    action: Action
    digest: str = Field(min_length=64, max_length=64)
    """The ``digest`` of the words the owner saw; a stale one is refused (409)."""


class Connection(BaseModel):
    """Credential saved by the owning app only; never returned over HTTP."""

    ppma_url: str
    space: str = Field(pattern=f"^{DEFAULT_SPACE}$")
    token: SecretStr


class NativePairing:
    """Own the runtime task in managed mode; the app continues working while unlinked."""

    def __init__(
        self,
        runtime: AppRuntime,
        manifest: AppManifest,
        db: Path,
        address: str,
        *,
        kind: Literal["native", "connector"] = "native",
        storage: ConnectionStorage | None = None,
    ) -> None:
        self.runtime = runtime
        self.manifest = manifest
        self.address = _advertise_url(address)
        self.file = db.parent / "ppma-connection.json"
        root = Path(os.environ.get("PPMA_NATIVE_DIR", "~/.local/share/ppma-native")).expanduser()
        self.discovery_file = root / f"{manifest.app}.json"
        self.key = secrets.token_urlsafe(32)
        self.connection: Connection | None = None
        self.client: ContractClient | None = None
        self.task: asyncio.Task[None] | None = None
        self.last_error: str | None = None
        self.lock = asyncio.Lock()
        self.ready = asyncio.Event()
        self.kind = kind
        self.storage = storage
        self.confirmer = Confirmer(runtime, NullAsker())
        """Words and answers for the pairing port's ``/_ppma/confirmations`` (#1650); an app
        that shows its own confirmations sets its :class:`Confirmer` here, so both agree."""

    def _saved(self) -> dict[str, Any] | None:
        if self.storage is not None:
            return self.storage.read()
        if not self.file.exists():
            return None
        value: dict[str, Any] = json.loads(self.file.read_text(encoding="utf-8"))
        return value

    def _persist(self, connection: Connection) -> None:
        if self.storage is not None:
            self.storage.write(self._credential(connection))
        else:
            _write(self.file, self._credential(connection))

    def _clear(self) -> None:
        if self.storage is not None:
            self.storage.clear()
        else:
            self.file.unlink(missing_ok=True)

    async def run(self) -> None:
        """Advertise on startup, restore any pairing, clean up tasks on shutdown."""
        try:
            try:
                saved = self._saved()
                if saved is not None:
                    connection = Connection.model_validate(saved)
                    # A saved connection is the same transport identity after an app restart;
                    # preserve its cursor while AppRuntime resumes normal retry semantics.
                    await self.connect(
                        connection, validate=False, persist=False, reset_cursor=False
                    )
            except (OSError, ValueError, RuntimeError, httpx.HTTPError) as exc:
                logger.warning(
                    "Ignoring invalid saved PPMA connection (%s); pair the App again.",
                    type(exc).__name__,
                )
            try:
                _write(
                    self.discovery_file,
                    {
                        "app_id": self.manifest.app,
                        "address": self.address,
                        "pairing_key": self.key,
                    },
                )
            except OSError as exc:
                # The app itself should keep running even when its local advertisement cannot
                # be persisted. Surface the failure instead of killing this task before ready.
                logger.error(
                    "Could not advertise PPMA pairing (%s); restart the App after fixing storage.",
                    type(exc).__name__,
                )
            self.ready.set()
            await asyncio.Event().wait()
        finally:
            await self._stop()
            # Do not delete another process's newer advertisement.
            with suppress(OSError, ValueError):
                saved = json.loads(self.discovery_file.read_text(encoding="utf-8"))
                if saved.get("pairing_key") == self.key:
                    self.discovery_file.unlink()

    def _client_for(self, body: Connection) -> ContractClient:
        return ContractClient(
            body.ppma_url,
            body.token.get_secret_value(),
            space=body.space,
            app=self.manifest.app,
            app_version=self.manifest.version,
            trust_env=False,
        )

    @staticmethod
    def _credential(body: Connection) -> dict[str, str]:
        return {
            "ppma_url": body.ppma_url,
            "space": body.space,
            "token": body.token.get_secret_value(),
        }

    def _watch_task(self, task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            self.last_error = type(exc).__name__
            logger.error("Paired runtime stopped unexpectedly (%s).", type(exc).__name__)

    def _start_runtime(self) -> None:
        self.last_error = None
        self.task = asyncio.create_task(self.runtime.run(), name="paired-runtime")
        self.task.add_done_callback(self._watch_task)

    async def _stop(self) -> None:
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        if self.client is not None:
            client = self.client
            self.client = None
            await client.aclose()

    async def _restore(self, previous: Connection | None, *, persist: bool) -> None:
        """Restore the prior connection after a failed post-write activation."""
        self.connection = None
        if persist:
            if previous is None:
                self._clear()
            else:
                self._persist(previous)
        if previous is None:
            return
        client = self._client_for(previous)
        try:
            self.runtime.replace_client(client)
        except BaseException:
            await client.aclose()
            raise
        self.client = client
        self.connection = previous
        self._start_runtime()

    async def connect(
        self,
        body: Connection,
        *,
        validate: bool = True,
        persist: bool = True,
        reset_cursor: bool = True,
    ) -> None:
        """Validate and persist a replacement before stopping the previous runtime."""
        body = body.model_copy(update={"ppma_url": _local_url(body.ppma_url)})
        async with self.lock:
            previous = self.connection
            if previous is not None and previous.ppma_url != body.ppma_url:
                raise ValueError("Unlink the previous PPMA before connecting another install")

            client = self._client_for(body)
            try:
                # A bad token must fail this request before any working runtime is torn down.
                if validate:
                    await client.register_manifest(self.manifest)
                if persist:
                    self._persist(body)
            except BaseException:
                await client.aclose()
                raise

            previous_cursor: str | None = None
            try:
                await self._stop()
                # A successful PUT creates a new transport identity even at the same URL
                # (for example after PPMA is reinstalled there). Never send its old SSE cursor.
                # Startup restore opts out because it is resuming the same saved credential.
                if reset_cursor:
                    previous_cursor = self.runtime._store.get_last_event_id(body.space)
                    self.runtime._store.clear_last_event_id(body.space)
                # The linked install lives in the SDK store across unlink and restart. On a
                # different PPMA URL, reset old commands/outbox and let the app reset sensing
                # state in that same transaction, before the new runtime can send anything.
                self.runtime.prepare_install(body.ppma_url)
                self.runtime.replace_client(client)
                self.client = client
                self.connection = body
                self._start_runtime()
            except BaseException:
                if self.client is client:
                    self.client = None
                with suppress(Exception):
                    await client.aclose()
                if reset_cursor and previous_cursor is not None:
                    self.runtime._store.set_last_event_id(body.space, previous_cursor)
                try:
                    await self._restore(previous, persist=persist)
                except Exception:
                    logger.exception("Failed to restore the previous PPMA pairing.")
                raise

    async def disconnect(self) -> None:
        """Stop communications, reset resume state and forget the bearer."""
        async with self.lock:
            space = self.connection.space if self.connection is not None else None
            await self._stop()
            if space is not None:
                # Pairing owns the transport identity in managed mode; a different PPMA
                # install must never receive the previous install's SSE resume cursor.
                self.runtime._store.clear_last_event_id(space)
            self.connection = None
            self.last_error = None
            self._clear()

    async def update_manifest(self, manifest: AppManifest) -> bool:
        """Adopt ``manifest`` and send it to the linked PPMA (#1702).

        The runtime and the descriptor route serve it from now on. Returns whether PPMA has it:
        ``False`` while unlinked, or when the send failed (logged; the next link or start
        registers it, and the runtime already acts on it).
        """
        if manifest.app != self.manifest.app:
            raise ValueError("a replacement manifest must keep the app identity")
        async with self.lock:
            self.manifest = manifest
            self.runtime.replace_manifest(manifest)
            if self.client is None:
                return False
            try:
                await self.runtime.register()
            except (OSError, httpx.HTTPError) as exc:
                logger.warning("The new manifest did not reach PPMA (%s); sent at next link.", exc)
                return False
            return True

    def guard(self, request: Request, response: Response) -> None:
        """The pairing check, as a FastAPI dependency an app's own pairing-port routes reuse."""
        host = request.client.host if request.client else None
        if host not in {"127.0.0.1", "::1", "localhost"} or request.headers.get("origin"):
            raise HTTPException(403, "Pairing is local to this computer")
        key = request.headers.get("X-PPMA-Pairing-Key", "")
        if not hmac.compare_digest(key.encode("utf-8"), self.key.encode("ascii")):
            raise HTTPException(403, "Invalid pairing key")
        response.headers["Cache-Control"] = "no-store"

    def router(self) -> APIRouter:
        """Pairing key from a private same-user file; never trust a browser origin."""
        from fastapi import Depends

        router = APIRouter(dependencies=[Depends(self.guard)])

        @router.get("/_ppma/descriptor")
        async def descriptor() -> dict[str, Any]:
            return {
                "protocol": 1,
                "kind": self.kind,
                "contract_version": version("ppma-contracts"),
                "manifest": self.manifest.model_dump(mode="json"),
            }

        @router.get("/_ppma/connection")
        async def status() -> dict[str, Any]:
            return {
                "linked": self.connection is not None,
                "connected": self.client is not None and self.client.stream_connected,
                "ppma_url": self.connection.ppma_url if self.connection else None,
                "space": self.connection.space if self.connection else None,
                "last_seen_at": self.client.last_seen_at if self.client else None,
                "error": self.last_error,
            }

        @router.put("/_ppma/connection")
        async def connect(body: Connection) -> dict[str, Any]:
            try:
                await self.connect(body)
            except (OSError, httpx.HTTPError, ValidationError) as exc:
                raise HTTPException(502, "Could not validate the PPMA connection") from exc
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            return await status()

        @router.delete("/_ppma/connection", status_code=204)
        async def disconnect() -> Response:
            await self.disconnect()
            return Response(status_code=204, headers={"Cache-Control": "no-store"})

        # The app's own pending confirmations, for PPMA's Feed through the bridge (#1650). The
        # answer still goes through this app's runtime: it rechecks the deadline and runs once.
        @router.get("/_ppma/confirmations")
        async def confirmations() -> dict[str, Any]:
            return {"confirmations": self.confirmer.listing()}

        @router.post("/_ppma/confirmations/{command_id}")
        async def confirm(command_id: str, body: ConfirmationAnswer) -> dict[str, Any]:
            try:
                status = await self.confirmer.decide(command_id, body.action, body.digest)
            except KeyError as exc:
                raise HTTPException(404, "Nothing waits for that answer any more") from exc
            except Stale as exc:
                raise HTTPException(409, "The question changed; look at it again") from exc
            except NotOffered as exc:
                raise HTTPException(422, "That answer is not one the question offers") from exc
            return {"command_id": command_id, "status": status}

        return router
