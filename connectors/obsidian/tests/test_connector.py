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
from ppma_obsidian.manifest import APP, MANIFEST, VERSION
from ppma_obsidian.scanner import Scanner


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

        restarted = Connector(runtime, [scanner])
        assert asyncio.run(restarted.sync_once()) == 0
        with runtime.transaction() as conn:
            assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 1
        assert (vault / "note.md").read_text(encoding="utf-8") == "# First\n"
    finally:
        runtime.close()
        asyncio.run(client.aclose())
