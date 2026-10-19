"""Pairing to a different PPMA must not replay another install's SDK state (#554)."""

import asyncio
import sqlite3
from pathlib import Path

import pytest
from ppma_bridge.client import ContractClient
from ppma_bridge.sdk import AppRuntime
from ppma_bridge.sdk.pairing import Connection, NativePairing
from ppma_bridge.sdk.store import CommandState

from ppma_contracts.manifest import AppManifest

OLD_URL = "http://127.0.0.1:8765"
NEW_URL = "http://127.0.0.1:8766"

pytestmark = pytest.mark.anyio


async def _accept_manifest(_: ContractClient, __: AppManifest) -> None:
    """Pairing tests make no network calls."""


async def _idle_runtime() -> None:
    await asyncio.Event().wait()


def _pairing(tmp_path: Path) -> tuple[AppRuntime, NativePairing, ContractClient]:
    manifest = AppManifest(app="demo", version="1", display_name="Demo")
    original = ContractClient(OLD_URL, "unpaired", space="me", app="demo")
    runtime = AppRuntime(manifest, original, tmp_path / "app.db")
    pairing = NativePairing(runtime, manifest, tmp_path / "app.db", "http://127.0.0.1:8002")
    return runtime, pairing, original


def _old_work(runtime: AppRuntime) -> None:
    store = runtime._store
    assert store.insert_command_if_absent(
        "me", "old-command", "demo.write", CommandState.NEW, "{}", None
    )
    with store.transaction() as conn:
        store.enqueue_message(conn, "old-event", "me", "{}")
        conn.execute("CREATE TABLE IF NOT EXISTS sensed (item TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO sensed (item) VALUES ('old-install')")


async def test_linking_another_install_resets_sdk_state_and_calls_app_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ContractClient, "register_manifest", _accept_manifest)
    runtime, pairing, original = _pairing(tmp_path)
    monkeypatch.setattr(runtime, "run", _idle_runtime)
    changed: list[str] = []

    @runtime.on_new_install
    def reset_sensing(conn: sqlite3.Connection) -> None:
        changed.append("switched")
        conn.execute("DELETE FROM sensed")

    try:
        await pairing.connect(Connection(ppma_url=OLD_URL, space="me", token="first"))
        assert runtime._store.get_value("linked_install:me") == OLD_URL
        assert changed == []
        _old_work(runtime)
        runtime._store.set_last_event_id("me", "old-stream-cursor")

        # Same-install credential rotation does not forget the app's observations.
        await pairing.connect(Connection(ppma_url=OLD_URL, space="me", token="replacement"))
        assert runtime._store.get_command("me", "old-command") is not None
        assert len(runtime._store.pending_messages(space="me")) == 1
        assert changed == []

        await pairing.disconnect()
        # Unlink removes the token, not the remembered install identity.
        assert runtime._store.get_value("linked_install:me") == OLD_URL
        await pairing.connect(Connection(ppma_url=NEW_URL, space="me", token="new-install"))
        assert changed == ["switched"]
        assert runtime._store.get_value("linked_install:me") == NEW_URL
        assert runtime._store.get_command("me", "old-command") is None
        assert runtime._store.pending_messages(space="me") == []
        assert runtime._store.get_last_event_id("me") is None
        with runtime._store.transaction() as conn:
            assert conn.execute("SELECT item FROM sensed").fetchall() == []
            runtime._store.enqueue_message(conn, "new-event", "me", "{}")
        assert len(runtime._store.pending_messages(space="me")) == 1

        # A process restart / reconnection to the new install does not invoke the hook again.
        await pairing.disconnect()
        await pairing.connect(Connection(ppma_url=NEW_URL, space="me", token="again"))
        assert changed == ["switched"]
    finally:
        await pairing._stop()
        runtime.close()
        await original.aclose()


async def test_failing_sensing_hook_rolls_back_install_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ContractClient, "register_manifest", _accept_manifest)
    runtime, pairing, original = _pairing(tmp_path)
    monkeypatch.setattr(runtime, "run", _idle_runtime)

    try:
        await pairing.connect(Connection(ppma_url=OLD_URL, space="me", token="first"))
        _old_work(runtime)
        await pairing.disconnect()

        @runtime.on_new_install
        def failing_hook(conn: sqlite3.Connection) -> None:
            conn.execute("DELETE FROM sensed")
            raise RuntimeError("sensing migration failed")

        with pytest.raises(RuntimeError, match="sensing migration failed"):
            await pairing.connect(Connection(ppma_url=NEW_URL, space="me", token="second"))
        assert pairing.connection is None
        assert runtime._store.get_value("linked_install:me") == OLD_URL
        assert runtime._store.get_command("me", "old-command") is not None
        assert len(runtime._store.pending_messages(space="me")) == 1
        with runtime._store.transaction() as conn:
            assert [row[0] for row in conn.execute("SELECT item FROM sensed")] == ["old-install"]
    finally:
        await pairing._stop()
        runtime.close()
        await original.aclose()


async def test_first_link_keeps_offline_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ContractClient, "register_manifest", _accept_manifest)
    runtime, pairing, original = _pairing(tmp_path)
    monkeypatch.setattr(runtime, "run", _idle_runtime)

    try:
        _old_work(runtime)
        await pairing.connect(Connection(ppma_url=OLD_URL, space="me", token="first"))
        assert runtime._store.get_command("me", "old-command") is not None
        assert len(runtime._store.pending_messages(space="me")) == 1
        assert runtime._store.get_value("linked_install:me") == OLD_URL
    finally:
        await pairing._stop()
        runtime.close()
        await original.aclose()
