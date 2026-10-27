"""A bad optional connector does not stop Bridge discovery or its retry loop."""

import asyncio
import socket
from collections.abc import Coroutine
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NoReturn
from urllib.parse import urlsplit

import pytest
from cryptography.fernet import Fernet
from ppma_bridge import catalog as catalog_module
from ppma_bridge import connector_host
from ppma_bridge.catalog import Catalog, configure
from ppma_bridge.client import ContractClient
from ppma_bridge.connector_registry import definitions
from ppma_bridge.connector_specs import ConnectorSpec, IncompleteSync, oauth_account
from ppma_bridge.google.http import ProviderError, ServiceDisabledError
from ppma_bridge.sdk.dialogs import NullAsker
from ppma_bridge.vault import Vault

from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid


def test_connector_test_account_is_optional_and_legacy_config_remains_valid() -> None:
    """#555: generic connectors need not declare a Google test account."""
    from pydantic import ValidationError

    ordinary = ConnectorSpec(account="code-local")
    assert ordinary.test_account is False
    explicit = ConnectorSpec.model_validate({"account": "code-local", "test_account": False})
    assert explicit == ordinary
    assert ConnectorSpec.model_validate({"account": "calendar", "test_account": True}).test_account
    with pytest.raises(ValidationError, match="test_account"):
        ConnectorSpec.model_validate({"account": "valid", "test_account": "not-a-boolean"})
    with pytest.raises(ValidationError, match="test_account"):
        ConnectorSpec.model_validate({"account": "valid", "test_account": 1})
    with pytest.raises(ValidationError, match="account"):
        ConnectorSpec(account="Invalid", test_account=False)


class FakeTokens:
    async def token(self, *, force: bool = False) -> str:
        return "offline-test-token"


@pytest.mark.anyio
async def test_failed_connector_server_is_closed_and_catalog_can_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = ConnectorSpec(account="test", test_account=True)
    configure(tmp_path, "gcal", spec)
    vault = Vault(tmp_path / "vault", master_key=Fernet.generate_key())

    async def fail_start(self: object, **kwargs: object) -> None:
        raise RuntimeError("test server startup failure")

    monkeypatch.setattr(connector_host.ConnectorServer, "serve", fail_start)
    catalog = Catalog(tmp_path, asker=NullAsker(), vault=vault, tokens=lambda *_: FakeTokens())
    await catalog.refresh()
    assert catalog.hosts == {}
    await catalog.refresh()
    assert catalog.hosts == {}


def test_oauth_vault_slot_accepts_maximal_names_without_app_collision() -> None:
    account = "a" * 48
    one = oauth_account(account, "gcal")
    two = oauth_account(account, "gmail")
    assert len(one) <= 64
    assert len(two) <= 64
    assert one != two


@pytest.mark.anyio
async def test_discovery_failure_does_not_end_catalog_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PPMA_NATIVE_DIR", str(tmp_path / "native"))
    configure(tmp_path, "gcal", ConnectorSpec(account="test", test_account=True))
    vault = Vault(tmp_path / "vault", master_key=Fernet.generate_key())
    catalog = Catalog(tmp_path, asker=NullAsker(), vault=vault, tokens=lambda *_: FakeTokens())

    def broken() -> NoReturn:
        raise ImportError("optional connector unavailable")

    monkeypatch.setattr(catalog_module, "definitions", broken)
    await catalog.refresh()
    await catalog.refresh()
    assert catalog.hosts == {}
    monkeypatch.setattr(catalog_module, "definitions", definitions)
    try:
        await catalog.refresh()
        assert "gcal" in catalog.hosts
        host = catalog.hosts["gcal"]
        monkeypatch.setattr(catalog_module, "definitions", broken)
        await catalog.refresh()
        assert catalog.hosts["gcal"] is host
    finally:
        for host in catalog.hosts.values():
            await host.stop()


@pytest.mark.anyio
async def test_partial_host_construction_closes_bound_socket_and_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    address: list[str] = []
    closed: list[ContractClient] = []
    original = ContractClient.aclose

    def fail_pairing(*args: Any, **kwargs: Any) -> NoReturn:
        address.append(str(args[3]))
        raise RuntimeError("pairing construction failed")

    async def close(client: ContractClient) -> None:
        closed.append(client)
        await original(client)

    monkeypatch.setattr(connector_host, "NativePairing", fail_pairing)
    monkeypatch.setattr(ContractClient, "aclose", close)
    vault = Vault(tmp_path / "vault", master_key=Fernet.generate_key())
    with pytest.raises(RuntimeError, match="pairing construction failed"):
        await connector_host.HostedConnector.create(
            definitions()["gcal"],
            ConnectorSpec(account="test", test_account=True),
            tmp_path / "app",
            vault,
            FakeTokens(),
            asker=NullAsker(),
        )
    assert len(closed) == 1
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", urlsplit(address[0]).port))


@pytest.mark.anyio
async def test_retained_bad_records_do_not_back_off_healthy_polling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = connector_host.HostedConnector.__new__(connector_host.HostedConnector)
    host.spec = ConnectorSpec(account="test", test_account=True, poll_interval=2)
    host.wake = asyncio.Event()
    statuses: list[tuple[str, str]] = []
    delays: list[float] = []

    async def incomplete() -> NoReturn:
        raise IncompleteSync("Invalid records retained for retry.")

    async def stop_wait(waiter: Coroutine[Any, Any, bool], *, timeout: float) -> NoReturn:
        delays.append(timeout)
        waiter.close()
        raise asyncio.CancelledError

    monkeypatch.setattr(
        host,
        "pairing",
        SimpleNamespace(client=SimpleNamespace(stream_connected=True)),
        raising=False,
    )
    monkeypatch.setattr(host, "sensor", SimpleNamespace(sync=incomplete), raising=False)
    monkeypatch.setattr(host, "_status", lambda state, reason: statuses.append((state, reason)))
    monkeypatch.setattr(asyncio, "wait_for", stop_wait)
    with pytest.raises(asyncio.CancelledError):
        await host._poll()
    assert statuses == [("degraded", "Invalid records retained for retry.")]
    assert delays == [2]


@pytest.mark.anyio
async def test_an_authorization_failure_reports_its_own_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#741: the status says why (an API to enable), not always "renewed consent"."""
    host = connector_host.HostedConnector.__new__(connector_host.HostedConnector)
    host.spec = ConnectorSpec(account="test", test_account=True, poll_interval=2)
    host.wake = asyncio.Event()
    statuses: list[tuple[str, str]] = []

    async def disabled() -> NoReturn:
        raise ServiceDisabledError("The Gmail API is not enabled in Google Cloud project 1.")

    async def stop_wait(waiter: Coroutine[Any, Any, bool], *, timeout: float) -> NoReturn:
        waiter.close()
        raise asyncio.CancelledError

    monkeypatch.setattr(
        host,
        "pairing",
        SimpleNamespace(client=SimpleNamespace(stream_connected=True)),
        raising=False,
    )
    monkeypatch.setattr(host, "sensor", SimpleNamespace(sync=disabled), raising=False)
    monkeypatch.setattr(host, "_status", lambda state, reason: statuses.append((state, reason)))
    monkeypatch.setattr(asyncio, "wait_for", stop_wait)
    with pytest.raises(asyncio.CancelledError):
        await host._poll()
    assert statuses == [("disconnected", "The Gmail API is not enabled in Google Cloud project 1.")]


@pytest.mark.anyio
async def test_a_rate_limit_is_degraded_and_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    """#747: a throttled account is still linked; the status says PPMA slows down."""
    host = connector_host.HostedConnector.__new__(connector_host.HostedConnector)
    host.spec = ConnectorSpec(account="test", test_account=True, poll_interval=2)
    host.wake = asyncio.Event()
    statuses: list[tuple[str, str]] = []
    delays: list[float] = []

    async def throttled() -> NoReturn:
        raise ProviderError(429, "Google rate limit.")

    async def stop_wait(waiter: Coroutine[Any, Any, bool], *, timeout: float) -> NoReturn:
        waiter.close()
        delays.append(timeout)
        raise asyncio.CancelledError

    monkeypatch.setattr(
        host,
        "pairing",
        SimpleNamespace(client=SimpleNamespace(stream_connected=True)),
        raising=False,
    )
    monkeypatch.setattr(host, "sensor", SimpleNamespace(sync=throttled), raising=False)
    monkeypatch.setattr(host, "_status", lambda state, reason: statuses.append((state, reason)))
    monkeypatch.setattr(asyncio, "wait_for", stop_wait)
    with pytest.raises(asyncio.CancelledError):
        await host._poll()
    [(state, reason)] = statuses
    assert state == "degraded"
    assert "rate" in reason
    assert "consent" not in reason
    assert delays == [5.0]


class RecordingAsker(NullAsker):
    """Records each question it is shown; nobody answers (the window was closed)."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str | None]] = []
        self.shown = asyncio.Event()

    async def choose(self, heading: str, prompt: str, *args: Any, **kwargs: Any) -> str | None:
        self.asked.append((heading, kwargs.get("app")))
        self.shown.set()
        return None


@pytest.mark.anyio
async def test_a_hosted_connector_shows_its_asked_commands(tmp_path: Path) -> None:
    """#1607: an unsure gcal write reaches the owner instead of waiting unseen until it expires."""
    asker = RecordingAsker()
    vault = Vault(tmp_path / "vault", master_key=Fernet.generate_key())
    host = await connector_host.HostedConnector.create(
        definitions()["gcal"],
        ConnectorSpec(account="test", test_account=True),
        tmp_path / "app",
        vault,
        FakeTokens(),
        asker=asker,
    )
    try:
        await host.start()
        now = datetime.now(UTC)
        command = Message(
            id=new_ulid(),
            kind=Kind.COMMAND,
            type="gcal.add_block",
            space="me",
            source=Source(app="ppma", app_version="0"),
            target="gcal",
            occurred_at=now,
            expires_at=now + timedelta(hours=1),
            confidence=0.2,  # under the tool's 0.5 threshold: the runtime asks
            rationale="a block for the owner's run",
            decision_id=new_ulid(),
            payload={
                "title": "Run",
                "start": (now + timedelta(days=1)).isoformat(),
                "end": (now + timedelta(days=1, hours=1)).isoformat(),
            },
        )
        await host.runtime._handle_command(command)
        assert [item.command_id for item in host.runtime.pending_confirmations()] == [command.id]

        await asyncio.wait_for(asker.shown.wait(), timeout=10)

        heading, app = asker.asked[0]
        assert heading == "PPMA wants to: Add one timed block to the connected test calendar"
        assert app == "gcal"
        # Closed without a choice: silence is not a refusal, so it is still asked.
        assert [item.command_id for item in host.runtime.pending_confirmations()] == [command.id]
    finally:
        await host.stop()
