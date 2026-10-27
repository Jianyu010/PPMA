"""Local pairing owns communications and restores them independently of app data (#186)."""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from ppma_bridge.client import ContractClient
from ppma_bridge.sdk import AppRuntime
from ppma_bridge.sdk import pairing as pairing_module
from ppma_bridge.sdk.pairing import Connection, NativePairing

from ppma_contracts.manifest import AppManifest

pytestmark = pytest.mark.anyio


async def _register_ok(_: ContractClient, __: AppManifest) -> None:
    """Pairing tests exercise ownership, not the external PPMA endpoint."""


def test_write_uses_a_unique_temporary_file(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    fixed_temp = path.with_suffix(".tmp")
    fixed_temp.write_text("sentinel", encoding="utf-8")

    pairing_module._write(path, {"value": 1})

    assert json.loads(path.read_text(encoding="utf-8")) == {"value": 1}
    assert fixed_temp.read_text(encoding="utf-8") == "sentinel"


@pytest.mark.anyio
async def test_pair_disconnect_and_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PPMA_NATIVE_DIR", str(tmp_path / "discovery"))
    monkeypatch.setattr(ContractClient, "register_manifest", _register_ok)
    manifest = AppManifest(app="demo", version="1", display_name="Demo")
    original = ContractClient("http://127.0.0.1:8765", "unpaired", space="me", app="demo")
    runtime = AppRuntime(manifest, original, tmp_path / "app.db")
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def run() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(runtime, "run", run)
    manager = NativePairing(runtime, manifest, tmp_path / "app.db", "http://127.0.0.1:8002")
    app = FastAPI()
    app.include_router(manager.router())
    runner = asyncio.create_task(manager.run())
    try:
        await asyncio.wait_for(manager.ready.wait(), 2)
        assert manager.discovery_file.is_file()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8002"
        ) as http:
            assert (await http.get("/_ppma/descriptor")).status_code == 403
            assert (
                await http.get(
                    "/_ppma/descriptor",
                    headers=[(b"x-ppma-pairing-key", b"\xff")],
                )
            ).status_code == 403
            headers = {"X-PPMA-Pairing-Key": manager.key}
            assert (
                await http.get("/_ppma/descriptor", headers={**headers, "origin": "null"})
            ).status_code == 403
            descriptor = await http.get("/_ppma/descriptor", headers=headers)
            assert descriptor.json()["manifest"]["app"] == "demo"
            response = await http.put(
                "/_ppma/connection",
                headers=headers,
                json={
                    "ppma_url": "http://127.0.0.1:8765",
                    "space": "me",
                    "token": "demo-token",
                },
            )
            assert response.status_code == 200
            assert "demo-token" not in response.text
            await asyncio.wait_for(started.wait(), 2)
            assert json.loads(manager.file.read_text())["token"] == "demo-token"
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)
        assert stopped.is_set()
        assert not manager.discovery_file.exists()
        assert manager.file.exists()
        # A restarted app consumes the same saved credential and resumes its old SSE cursor.
        runtime._store.set_last_event_id("me", "restart-cursor")
        started.clear()
        restored = NativePairing(runtime, manifest, tmp_path / "app.db", manager.address)
        runner = asyncio.create_task(restored.run())
        await asyncio.wait_for(restored.ready.wait(), 2)
        await asyncio.wait_for(started.wait(), 2)
        assert restored.connection is not None
        assert runtime._store.get_last_event_id("me") == "restart-cursor"
        runtime._store.set_last_event_id("me", "install-a-cursor")
        await restored.disconnect()
        assert restored.task is None
        assert not restored.file.exists()
        assert restored.connection is None
        assert runtime._store.get_last_event_id("me") is None
    finally:
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)
        runtime.close()
        await original.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("bind_address", "advertised"),
    [
        ("http://0.0.0.0:8002", "http://127.0.0.1:8002"),
        ("http://::1:8002", "http://[::1]:8002"),
        ("http://:::8002", "http://[::1]:8002"),
    ],
)
async def test_pairing_advertises_wildcard_and_ipv6_binds_on_loopback(
    tmp_path: Path, bind_address: str, advertised: str
) -> None:
    manifest = AppManifest(app="demo", version="1", display_name="Demo")
    client = ContractClient("http://127.0.0.1:8765", "unpaired", space="me", app="demo")
    runtime = AppRuntime(manifest, client, tmp_path / "app.db")
    try:
        manager = NativePairing(runtime, manifest, tmp_path / "app.db", bind_address)
        assert manager.address == advertised
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_invalid_saved_connection_does_not_disable_pairing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("PPMA_NATIVE_DIR", str(tmp_path / "discovery"))
    manifest = AppManifest(app="demo", version="1", display_name="Demo")
    client = ContractClient("http://127.0.0.1:8765", "unpaired", space="me", app="demo")
    runtime = AppRuntime(manifest, client, tmp_path / "app.db")
    manager = NativePairing(runtime, manifest, tmp_path / "app.db", "http://127.0.0.1:8002")
    manager.file.write_text("{not valid json", encoding="utf-8")
    runner = asyncio.create_task(manager.run())
    try:
        await asyncio.wait_for(manager.ready.wait(), 2)
        assert manager.connection is None
        assert manager.discovery_file.is_file()
        assert "Ignoring invalid saved PPMA connection" in caplog.text
    finally:
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_pairing_rejects_remote_ppma_before_saving(tmp_path: Path) -> None:
    manifest = AppManifest(app="demo", version="1", display_name="Demo")
    client = ContractClient("http://127.0.0.1:8765", "unpaired", space="me", app="demo")
    runtime = AppRuntime(manifest, client, tmp_path / "app.db")
    manager = NativePairing(runtime, manifest, tmp_path / "app.db", "http://127.0.0.1:8002")
    try:
        with pytest.raises(ValueError, match="local"):
            await manager.connect(Connection(ppma_url="https://remote.test", space="me", token="x"))
        assert not manager.file.exists()
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_connect_write_failure_keeps_existing_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ContractClient, "register_manifest", _register_ok)
    manifest = AppManifest(app="demo", version="1", display_name="Demo")
    original = ContractClient("http://127.0.0.1:8765", "old", space="me", app="demo")
    runtime = AppRuntime(manifest, original, tmp_path / "app.db")
    manager = NativePairing(runtime, manifest, tmp_path / "app.db", "http://127.0.0.1:8002")
    previous = Connection(ppma_url="http://127.0.0.1:8765", space="me", token="old")
    manager.connection = previous
    manager.client = original
    stopped = False

    async def stop() -> None:
        nonlocal stopped
        stopped = True

    def fail_write(_: Path, __: dict[str, Any]) -> None:
        raise OSError("read only")

    monkeypatch.setattr(manager, "_stop", stop)
    monkeypatch.setattr(pairing_module, "_write", fail_write)
    try:
        with pytest.raises(OSError, match="read only"):
            await manager.connect(
                Connection(ppma_url="http://127.0.0.1:8765", space="me", token="new")
            )
        assert not stopped
        assert manager.connection == previous
        assert manager.client is original
    finally:
        runtime.close()
        await original.aclose()


@pytest.mark.anyio
async def test_reconnect_same_url_resets_resume_cursor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ContractClient, "register_manifest", _register_ok)
    manifest = AppManifest(app="demo", version="1", display_name="Demo")
    original = ContractClient("http://127.0.0.1:8765", "unpaired", space="me", app="demo")
    runtime = AppRuntime(manifest, original, tmp_path / "app.db")
    manager = NativePairing(runtime, manifest, tmp_path / "app.db", "http://127.0.0.1:8002")

    async def run() -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(runtime, "run", run)
    try:
        await manager.connect(
            Connection(ppma_url="http://127.0.0.1:8765", space="me", token="first")
        )
        runtime._store.set_last_event_id("me", "old-install-cursor")
        await manager.connect(
            Connection(ppma_url="http://127.0.0.1:8765", space="me", token="second")
        )
        assert runtime._store.get_last_event_id("me") is None
    finally:
        await manager._stop()
        runtime.close()
        await original.aclose()


@pytest.mark.anyio
async def test_bad_token_is_rejected_before_link_reports_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = AppManifest(app="demo", version="1", display_name="Demo")
    original = ContractClient("http://127.0.0.1:8765", "unpaired", space="me", app="demo")
    runtime = AppRuntime(manifest, original, tmp_path / "app.db")
    manager = NativePairing(runtime, manifest, tmp_path / "app.db", "http://127.0.0.1:8002")

    async def rejected(_: ContractClient, __: AppManifest) -> None:
        request = httpx.Request("PUT", "http://127.0.0.1:8765/v0/apps/demo/manifest")
        response = httpx.Response(401, request=request)
        raise httpx.HTTPStatusError("unauthorized", request=request, response=response)

    monkeypatch.setattr(ContractClient, "register_manifest", rejected)
    app = FastAPI()
    app.include_router(manager.router())
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8002"
        ) as http:
            response = await http.put(
                "/_ppma/connection",
                headers={"X-PPMA-Pairing-Key": manager.key},
                json={"ppma_url": "http://127.0.0.1:8765", "space": "me", "token": "bad"},
            )
        assert response.status_code == 502
        assert manager.connection is None
        assert manager.task is None
        assert not manager.file.exists()
    finally:
        runtime.close()
        await original.aclose()


@pytest.mark.anyio
async def test_runtime_task_failure_is_observed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(ContractClient, "register_manifest", _register_ok)
    manifest = AppManifest(app="demo", version="1", display_name="Demo")
    original = ContractClient("http://127.0.0.1:8765", "unpaired", space="me", app="demo")
    runtime = AppRuntime(manifest, original, tmp_path / "app.db")

    async def fail() -> None:
        raise RuntimeError("runtime failed")

    monkeypatch.setattr(runtime, "run", fail)
    manager = NativePairing(runtime, manifest, tmp_path / "app.db", "http://127.0.0.1:8002")
    try:
        await manager.connect(
            Connection(ppma_url="http://127.0.0.1:8765", space="me", token="good")
        )
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert manager.last_error == "RuntimeError"
        assert "Paired runtime stopped unexpectedly" in caplog.text
    finally:
        await manager._stop()
        runtime.close()
        await original.aclose()


@pytest.mark.anyio
async def test_silent_sse_heartbeat_is_live_and_cancellation_clears_it() -> None:
    heard = asyncio.Event()

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b": heartbeat\n\n"
            heard.set()
            await asyncio.Event().wait()

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=Stream())

    client = ContractClient(
        "http://127.0.0.1:8765",
        "demo",
        space="me",
        app="demo",
        transport=httpx.MockTransport(handler),
    )

    async def consume() -> None:
        async for _ in client.stream_frames():
            pass

    task = asyncio.create_task(consume())
    try:
        await asyncio.wait_for(heard.wait(), 2)
        assert client.stream_connected
        assert client.last_seen_at is not None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert not client.stream_connected
        await client.aclose()


async def test_update_manifest_serves_the_new_declaration_and_sends_it_when_linked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The descriptor and the runtime take a replacement manifest at once; PPMA gets it only
    while linked (#1702), and a send that fails is logged, not raised: the app still runs on it."""
    monkeypatch.setenv("PPMA_NATIVE_DIR", str(tmp_path / "discovery"))
    registered: list[AppManifest] = []
    fail_registration = False

    async def register(self: ContractClient, manifest: AppManifest) -> Any:
        if fail_registration:
            raise httpx.ConnectError("PPMA is down", request=httpx.Request("PUT", "http://x"))
        registered.append(manifest)
        return None

    monkeypatch.setattr(ContractClient, "register_manifest", register)
    manifest = AppManifest(app="demo", version="1", display_name="Demo")
    original = ContractClient("http://127.0.0.1:8765", "unpaired", space="me", app="demo")
    runtime = AppRuntime(manifest, original, tmp_path / "app.db")

    async def run() -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(runtime, "run", run)
    manager = NativePairing(runtime, manifest, tmp_path / "app.db", "http://127.0.0.1:8002")
    app = FastAPI()
    app.include_router(manager.router())
    runner = asyncio.create_task(manager.run())
    try:
        await asyncio.wait_for(manager.ready.wait(), 2)
        renamed = manifest.model_copy(update={"display_name": "Demo (two vaults)"})
        with pytest.raises(ValueError, match="app identity"):
            await manager.update_manifest(renamed.model_copy(update={"app": "other"}))
        assert await manager.update_manifest(renamed) is False  # unlinked: nobody to send to
        assert manager.manifest is renamed
        assert runtime.manifest.display_name == "Demo (two vaults)"
        assert registered == []
        headers = {"X-PPMA-Pairing-Key": manager.key}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8002"
        ) as http:
            descriptor = await http.get("/_ppma/descriptor", headers=headers)
            assert descriptor.json()["manifest"]["display_name"] == "Demo (two vaults)"
            response = await http.put(
                "/_ppma/connection",
                headers=headers,
                json={"ppma_url": "http://127.0.0.1:8765", "space": "me", "token": "demo-token"},
            )
            assert response.status_code == 200
        assert [m.display_name for m in registered] == ["Demo (two vaults)"]  # the link sent it

        third = manifest.model_copy(update={"display_name": "Demo (three vaults)"})
        assert await manager.update_manifest(third) is True
        assert [m.display_name for m in registered][-1] == "Demo (three vaults)"

        fail_registration = True
        fourth = manifest.model_copy(update={"display_name": "Demo (four vaults)"})
        assert await manager.update_manifest(fourth) is False  # logged; the app runs on it
        assert runtime.manifest.display_name == "Demo (four vaults)"
        assert manager.manifest is fourth
    finally:
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)
        await manager.disconnect()
        runtime.close()
        await original.aclose()
