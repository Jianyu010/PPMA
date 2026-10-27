"""Host one connector using the same pairing, client, executor and outbox as native Apps."""

import asyncio
import hmac
import json
import secrets
import socket
from collections.abc import Generator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response

from ppma_bridge.client import ContractClient
from ppma_bridge.connector_specs import ConnectorDefinition, ConnectorSpec, IncompleteSync
from ppma_bridge.google.auth import AuthorizationError
from ppma_bridge.google.http import GoogleHTTP, ProviderError, Tokens
from ppma_bridge.google.transport import ProxyConfigError
from ppma_bridge.local import DEFAULT_SPACE
from ppma_bridge.pairing_vault import VaultConnection
from ppma_bridge.sdk import AppRuntime
from ppma_bridge.sdk.confirmations import Confirmer
from ppma_bridge.sdk.dialogs import Asker
from ppma_bridge.sdk.pairing import NativePairing
from ppma_bridge.sync import read_value, write_value
from ppma_bridge.vault import Vault


class ConnectorServer(uvicorn.Server):
    """The outer host owns process signals; inner App endpoints only own sockets."""

    @contextmanager
    def capture_signals(self) -> Generator[None, None, None]:
        yield


class HostedConnector:
    """The only per-connector differences are its definition and account configuration."""

    def __init__(
        self,
        definition: ConnectorDefinition,
        spec: ConnectorSpec,
        directory: Path,
        vault: Vault,
        tokens: Tokens,
        *,
        asker: Asker,
        webhook_key: str | None = None,
    ) -> None:
        self.spec = spec
        manifest = definition.manifest()
        http = GoogleHTTP(spec.api_url or definition.api_url, tokens, api_path=definition.api_path)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.placeholder = ContractClient(
            "http://127.0.0.1:8765",
            "unpaired",
            space=DEFAULT_SPACE,
            app=manifest.app,
            app_version=manifest.version,
            trust_env=False,
        )
        self.runtime = AppRuntime(manifest, self.placeholder, directory / "app.db")
        self.sensor = definition.build(self.runtime, http, spec.options)
        # An asked command (confidence under its tool's threshold) waits for the owner: the
        # host shows it, as every standalone connector does (#1607).
        self.confirmer = Confirmer(self.runtime, asker)
        self.socket = socket.socket()
        self.socket.bind(("127.0.0.1", 0))
        self.address = f"http://127.0.0.1:{self.socket.getsockname()[1]}"
        self.pairing = NativePairing(
            self.runtime,
            manifest,
            directory / "app.db",
            self.address,
            kind="connector",
            storage=VaultConnection(vault, manifest.app),
        )
        self.pairing.confirmer = self.confirmer  # the Feed lists what the window asks (#1650)
        self.webhook_key = webhook_key or secrets.token_urlsafe(32)
        self.wake = asyncio.Event()
        self.app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
        self.app.include_router(self.pairing.router())

        @self.app.post("/_upstream/changed", status_code=202)
        async def changed(request: Request) -> Response:
            # A webhook is only a doorbell. Pull and authenticate the data from upstream;
            # never turn an HTTP notification body into a fact about the user.
            supplied = request.headers.get("X-Goog-Channel-Token", "")
            if not hmac.compare_digest(supplied.encode(), self.webhook_key.encode()):
                raise HTTPException(403, "Invalid upstream notification credential.")
            self.wake.set()
            return Response(status_code=202)

        self.server = ConnectorServer(uvicorn.Config(self.app, log_level="error", access_log=False))
        self.tasks: list[asyncio.Task[None]] = []

    @classmethod
    async def create(
        cls,
        definition: ConnectorDefinition,
        spec: ConnectorSpec,
        directory: Path,
        vault: Vault,
        tokens: Tokens,
        *,
        asker: Asker,
        webhook_key: str | None = None,
    ) -> "HostedConnector":
        """Release partial construction, including async clients, before a catalog retry."""
        host = cls.__new__(cls)
        try:
            cls.__init__(
                host,
                definition,
                spec,
                directory,
                vault,
                tokens,
                asker=asker,
                webhook_key=webhook_key,
            )
        except BaseException:
            await host.stop()
            raise
        return host

    async def start(self) -> None:
        self.tasks.append(asyncio.create_task(self.server.serve(sockets=[self.socket])))
        async with asyncio.timeout(10):
            while not self.server.started:
                if self.tasks[0].done():
                    self.tasks[0].result()
                    raise RuntimeError("connector endpoint did not start")
                await asyncio.sleep(0.01)
        self.tasks.append(asyncio.create_task(self.pairing.run()))
        try:
            async with asyncio.timeout(10):
                await self.pairing.ready.wait()
        except BaseException:
            await self.stop()
            raise
        self.tasks.append(asyncio.create_task(self._poll()))
        self.tasks.append(asyncio.create_task(self.confirmer.run()))

    def _status(self, state: str, reason: str) -> None:
        signature = json.dumps([state, reason])
        with self.runtime.transaction() as conn:
            if read_value(conn, "connector/status") == signature:
                return
            self.runtime.queue_event(
                conn,
                "app.status",
                {
                    "state": state,
                    "reason": reason,
                    "since": datetime.now(UTC).isoformat(),
                },
            )
            write_value(conn, "connector/status", signature)

    async def _poll(self) -> None:
        backoff = self.spec.poll_interval
        while True:
            self.wake.clear()
            client = self.pairing.client
            if client is None or not client.stream_connected:
                delay = 1.0
            else:
                delay = self.spec.poll_interval
                try:
                    if await self.sensor.sync():
                        self._status("ok", "Upstream sync is current.")
                    backoff = self.spec.poll_interval
                except IncompleteSync as exc:
                    self._status("degraded", str(exc))
                    backoff = self.spec.poll_interval
                except ProxyConfigError as exc:
                    self._status("degraded", str(exc))
                    delay = max(30.0, self.spec.poll_interval)
                except AuthorizationError as exc:
                    # Its text is a fixed, safe reason (auth.py): say it, so a disabled API or an
                    # unreachable Google is not reported as a sign-in to renew (#741).
                    self._status("disconnected", str(exc))
                    delay = max(30.0, self.spec.poll_interval)
                except ProviderError as exc:
                    self._status(
                        "degraded",
                        "Google is rate-limiting this account; PPMA slows down and tries again."
                        if exc.status == 429
                        else f"Upstream sync unavailable (HTTP {exc.status}).",
                    )
                    backoff = min(max(5.0, backoff * 2), 300)
                    delay = backoff
                except Exception:
                    self._status(
                        "degraded", "Upstream sync failed; local diagnostics need attention."
                    )
                    delay = max(30.0, self.spec.poll_interval)
            with suppress(TimeoutError):
                await asyncio.wait_for(self.wake.wait(), timeout=delay)

    async def stop(self) -> None:
        tasks = getattr(self, "tasks", [])
        for task in tasks[1:]:
            task.cancel()
        await asyncio.gather(*tasks[1:], return_exceptions=True)
        if hasattr(self, "server"):
            self.server.should_exit = True
        if tasks:
            try:
                await asyncio.wait_for(asyncio.gather(tasks[0], return_exceptions=True), timeout=5)
            except TimeoutError:
                tasks[0].cancel()
                await asyncio.gather(tasks[0], return_exceptions=True)
        if hasattr(self, "socket"):
            self.socket.close()
        if hasattr(self, "runtime"):
            self.runtime.close()
        if hasattr(self, "placeholder"):
            await self.placeholder.aclose()
