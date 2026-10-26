"""SDK/outbox integration tests: local SQLite only, with no pairing or network task."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from ppma_bridge.client import ContractClient
from ppma_bridge.local import DEFAULT_SPACE
from ppma_bridge.sdk import AppRuntime

from ppma_obsidian.connector import Connector
from ppma_obsidian.main import _vault_status
from ppma_obsidian.manifest import APP, MANIFEST, VERSION
from ppma_obsidian.scanner import ScanError, Scanner


def test_paired_vault_status_identifies_configured_vault_before_first_scan(
    tmp_path: Path,
) -> None:
    """Only a selected vault's display label/id is shown, never its full root."""
    vault = tmp_path / "My Notes"
    vault.mkdir()
    client = ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space=DEFAULT_SPACE,
        app=APP,
        app_version=VERSION,
        trust_env=False,
    )
    runtime = AppRuntime(MANIFEST, client, tmp_path / "app.db")
    try:
        scanner = Scanner(vault)
        connector = Connector(runtime, [scanner])
        status = _vault_status(connector)
        assert status == [
            {
                "vault_id": scanner.vault_id,
                "vault_label": "My Notes",
                "error": None,
            }
        ]
        assert str(vault) not in str(status)
    finally:
        runtime.close()
        asyncio.run(client.aclose())


def test_cursor_and_event_commit_together_and_resume_without_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("# First\n", encoding="utf-8")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    client = ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space=DEFAULT_SPACE,
        app=APP,
        app_version=VERSION,
        trust_env=False,
    )
    runtime = AppRuntime(MANIFEST, client, data_dir / "app.db")
    try:
        scanner = Scanner(vault)
        connector = Connector(runtime, [scanner])
        assert asyncio.run(connector.sync_once()) == 0
        assert connector.last_success_at is not None
        assert connector.last_error is None

        original = runtime.queue_event

        def fail_queue(
            conn: Any,
            type_: str,
            payload: dict[str, Any],
            resources: Any = None,
            *,
            occurred_at: Any = None,
            **kwargs: Any,
        ) -> None:
            raise RuntimeError("forced outbox failure")

        monkeypatch.setattr(runtime, "queue_event", fail_queue)
        with pytest.raises(RuntimeError, match="forced outbox failure"):
            asyncio.run(connector.sync_once())
        assert connector.last_error == "RuntimeError"
        with runtime.transaction() as conn:
            assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0

        monkeypatch.setattr(runtime, "queue_event", original)
        assert asyncio.run(connector.sync_once()) == 1
        assert connector.last_error is None
        with runtime.transaction() as conn:
            rows = conn.execute("SELECT payload FROM outbox").fetchall()
            assert len(rows) == 1
            message = json.loads(rows[0][0])
            assert message["type"] == "obsidian.note_observed"
            assert message["payload"]["path"] == "note.md"
            assert message["payload"]["note_id"]

        runtime.close()
        runtime = AppRuntime(MANIFEST, client, data_dir / "app.db")
        restarted = Connector(runtime, [scanner])
        assert asyncio.run(restarted.sync_once()) == 0
        with runtime.transaction() as conn:
            assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 1
        assert (vault / "note.md").read_text(encoding="utf-8") == "# First\n"
    finally:
        runtime.close()
        asyncio.run(client.aclose())


def test_unchanged_scan_does_not_write_or_serialize_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("# Same\n", encoding="utf-8")
    client = ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space=DEFAULT_SPACE,
        app=APP,
        app_version=VERSION,
        trust_env=False,
    )
    runtime = AppRuntime(MANIFEST, client, tmp_path / "runtime" / "app.db")
    try:
        connector = Connector(runtime, [Scanner(vault)])
        assert asyncio.run(connector.sync_once()) == 0
        assert asyncio.run(connector.sync_once()) == 1

        def fail_transaction() -> None:
            raise AssertionError("idle scan must not open a write transaction")

        def fail_dump(self: object) -> None:
            raise AssertionError("idle scan must not reserialize a snapshot")

        with monkeypatch.context() as patch:
            patch.setattr(runtime, "transaction", fail_transaction)
            patch.setattr("ppma_obsidian.connector.VaultState.dump", fail_dump)
            assert asyncio.run(connector.sync_once()) == 0
    finally:
        runtime.close()
        asyncio.run(client.aclose())


def test_repeated_scanner_errors_back_off_without_log_spam(monkeypatch: pytest.MonkeyPatch) -> None:
    connector = object.__new__(Connector)
    connector.poll_seconds = 2.0
    attempts = 0
    delays: list[float] = []

    async def always_fail() -> int:
        nonlocal attempts
        attempts += 1
        raise ScanError("test failure")

    async def fake_sleep(seconds: float) -> None:
        delays.append(seconds)
        if len(delays) >= 5:
            raise asyncio.CancelledError

    monkeypatch.setattr(connector, "sync_once", always_fail)
    monkeypatch.setattr("ppma_obsidian.connector.asyncio.sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(connector.run())
    assert attempts == 5
    assert delays == [4.0, 8.0, 16.0, 32.0, 60.0]


def test_one_failing_vault_does_not_stop_the_other_vaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A vault that cannot be scanned is reported for that vault alone; the others keep
    polling instead of backing off behind it (#1000 review F20)."""
    healthy = tmp_path / "healthy"
    healthy.mkdir()
    (healthy / "note.md").write_text("# Note\n", encoding="utf-8")
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "note.md").write_text("# Broken\n", encoding="utf-8")
    client = ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space=DEFAULT_SPACE,
        app=APP,
        app_version=VERSION,
        trust_env=False,
    )
    runtime = AppRuntime(MANIFEST, client, tmp_path / "runtime" / "app.db")
    failing = Scanner(broken)
    working = Scanner(healthy)
    original = failing.observe

    def fail(_: object) -> None:
        raise ScanError("vault exceeds the 5000 Markdown-file limit")

    try:
        connector = Connector(runtime, [failing, working])
        monkeypatch.setattr(failing, "observe", fail)
        assert asyncio.run(connector.sync_once()) == 0
        assert connector.last_errors == {failing.vault_id: "ScanError"}
        assert connector.last_error == "ScanError"
        assert connector.last_success_at is None, "not every vault scanned successfully"

        assert asyncio.run(connector.sync_once()) == 1
        assert connector.last_errors == {failing.vault_id: "ScanError"}
        assert connector.vault_failures[failing.vault_id] == 2
        with runtime.transaction() as conn:
            messages = [
                json.loads(row[0]) for row in conn.execute("SELECT payload FROM outbox").fetchall()
            ]
        assert [message["payload"]["path"] for message in messages] == ["note.md"]

        monkeypatch.setattr(failing, "observe", original)
        assert asyncio.run(connector.sync_once()) == 0
        assert connector.last_errors == {}
        assert connector.last_error is None
        assert connector.last_success_at is not None
    finally:
        runtime.close()
        asyncio.run(client.aclose())


def test_switching_ppma_install_reimports_history_into_new_outbox(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("# Study\n", encoding="utf-8")
    db = tmp_path / "runtime" / "app.db"
    client = ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space=DEFAULT_SPACE,
        app=APP,
        app_version=VERSION,
        trust_env=False,
    )
    runtime = AppRuntime(MANIFEST, client, db)
    try:
        connector = Connector(runtime, [Scanner(vault)])
        assert runtime.prepare_install("http://127.0.0.1:8765") is False
        assert asyncio.run(connector.sync_once()) == 0
        assert asyncio.run(connector.sync_once()) == 1
        assert asyncio.run(connector.sync_once()) == 0
        assert runtime.prepare_install("http://127.0.0.1:8766") is True
        assert connector.states[next(iter(connector.scanners))].initialized is False
        assert asyncio.run(connector.sync_once()) == 0
        assert asyncio.run(connector.sync_once()) == 1
        with runtime.transaction() as conn:
            messages = [
                json.loads(row[0]) for row in conn.execute("SELECT payload FROM outbox").fetchall()
            ]
        assert len(messages) == 1
        assert messages[0]["type"] == "obsidian.note_observed"
        assert messages[0]["payload"]["title"] == "Study"
    finally:
        runtime.close()
        asyncio.run(client.aclose())


def test_old_snapshot_cannot_cross_install_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("# Study\n", encoding="utf-8")
    db = tmp_path / "runtime" / "app.db"
    client = ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space=DEFAULT_SPACE,
        app=APP,
        app_version=VERSION,
        trust_env=False,
    )
    runtime = AppRuntime(MANIFEST, client, db)
    try:
        scanner = Scanner(vault)
        connector = Connector(runtime, [scanner])
        runtime.prepare_install("http://127.0.0.1:8765")
        assert asyncio.run(connector.sync_once()) == 0

        async def switch_during_scan(func: Any, *args: Any) -> Any:
            result = func(*args)
            assert runtime.prepare_install("http://127.0.0.1:8766") is True
            return result

        monkeypatch.setattr("ppma_obsidian.connector.asyncio.to_thread", switch_during_scan)
        assert asyncio.run(connector.sync_once()) == 0
        with runtime.transaction() as conn:
            assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0
        assert connector.states[scanner.vault_id].initialized is False
        monkeypatch.undo()
        assert asyncio.run(connector.sync_once()) == 0
        assert asyncio.run(connector.sync_once()) == 1
        with runtime.transaction() as conn:
            assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 1
    finally:
        runtime.close()
        asyncio.run(client.aclose())
