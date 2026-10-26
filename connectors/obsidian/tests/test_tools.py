"""Offline acceptance for explicitly enabled Obsidian writes."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ppma_bridge.client import ContractClient
from ppma_bridge.sdk import AppRuntime

from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_obsidian.connector import Connector
from ppma_obsidian.manifest import APP, MANIFEST, VERSION, manifest
from ppma_obsidian.scanner import Scanner
from ppma_obsidian.tools import register

NOW = datetime(2026, 10, 26, 8, tzinfo=UTC)


def _command(type_: str, payload: dict[str, str]) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.COMMAND,
        type=type_,
        space="me",
        source=Source(app="ppma", app_version="0"),
        target=APP,
        occurred_at=NOW,
        expires_at=NOW + timedelta(hours=1),
        confidence=0.9,
        rationale="owner requested the Obsidian write",
        decision_id=new_ulid(),
        payload=payload,
    )


def test_writes_are_absent_by_default_and_explicitly_enabled() -> None:
    assert MANIFEST.tools == ()
    assert MANIFEST.display_name == "Obsidian (read-only)"
    enabled = manifest(allow_writes=True)
    assert enabled.display_name == "Obsidian"
    assert [tool.name for tool in enabled.tools] == [
        "obsidian.create_note",
        "obsidian.update_note",
    ]


def test_create_and_update_are_bounded_and_causally_sensed(tmp_path: Path) -> None:
    asyncio.run(_create_and_update_are_bounded_and_causally_sensed(tmp_path))


async def _create_and_update_are_bounded_and_causally_sensed(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    client = ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space="me",
        app=APP,
        app_version=VERSION,
        trust_env=False,
    )
    runtime = AppRuntime(manifest(allow_writes=True), client, tmp_path / "data" / "app.db")
    scanner = Scanner(vault)
    connector = Connector(runtime, [scanner])
    register(runtime, connector)
    try:
        assert await connector.sync_once() == 0  # an empty vault establishes the baseline
        create = _command(
            "obsidian.create_note",
            {
                "vault_id": scanner.vault_id,
                "path": "PPMA/created.md",
                "content": "# Created by PPMA\n\nFirst version.\n",
            },
        )
        (vault / "PPMA").mkdir()
        await runtime._handle_command(create)
        assert (vault / "PPMA" / "created.md").read_text(encoding="utf-8") == (
            "# Created by PPMA\n\nFirst version.\n"
        )
        assert await connector.sync_once() == 0
        assert await connector.sync_once() == 1

        state = connector.states[scanner.vault_id]
        note = state.notes["PPMA/created.md"]
        update = _command(
            "obsidian.update_note",
            {
                "vault_id": scanner.vault_id,
                "note_id": note.note_id,
                "content": "# Created by PPMA\n\nUpdated safely.\n",
            },
        )
        await runtime._handle_command(update)
        assert (vault / "PPMA" / "created.md").read_text(encoding="utf-8") == (
            "# Created by PPMA\n\nUpdated safely.\n"
        )
        assert await connector.sync_once() == 0
        assert await connector.sync_once() == 1

        with runtime.transaction() as conn:
            messages = [json.loads(row[0]) for row in conn.execute("SELECT payload FROM outbox")]
        facts = [message for message in messages if message["type"].startswith("obsidian.")]
        assert [(message["type"], message["causation_id"]) for message in facts] == [
            ("obsidian.note_created", create.id),
            ("obsidian.note_updated", update.id),
        ]

        (vault / "PPMA" / "created.md").write_text("# User edit\n", encoding="utf-8")
        stale = _command(
            "obsidian.update_note",
            {
                "vault_id": scanner.vault_id,
                "note_id": note.note_id,
                "content": "# Must not overwrite the user\n",
            },
        )
        await runtime._handle_command(stale)
        stale_outcome = runtime.recorded_outcome(stale.id)
        assert stale_outcome is not None
        assert stale_outcome.payload["status"] == "rejected"
        assert (vault / "PPMA" / "created.md").read_text(encoding="utf-8") == "# User edit\n"

        traversal = _command(
            "obsidian.create_note",
            {
                "vault_id": scanner.vault_id,
                "path": "../outside.md",
                "content": "must stay inside",
            },
        )
        await runtime._handle_command(traversal)
        outcome = runtime.recorded_outcome(traversal.id)
        assert outcome is not None
        assert outcome.payload["status"] == "rejected"
        assert not (tmp_path / "outside.md").exists()
    finally:
        runtime.close()
        await client.aclose()
