"""Asked Obsidian writes reach the person and then land, or are refused — never parked.

The SDK routes a below-threshold write to ``ASKING`` and waits for the app's UI to answer it
(``AppRuntime.confirm``). An irreversible whole-note update is seeded above the cold-start
ceiling (ADR-0045), so this is the normal path for ``obsidian.update_note``, not an edge case.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ppma_bridge.client import ContractClient
from ppma_bridge.sdk import AppRuntime
from ppma_bridge.sdk.clock import ManualClock
from ppma_bridge.sdk.dialogs import ALLOW, DONT_ALLOW, NoAnswer

from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_obsidian.connector import Connector
from ppma_obsidian.main import build
from ppma_obsidian.manifest import APP, VERSION, manifest
from ppma_obsidian.scanner import Scanner
from ppma_obsidian.tools import register

NOW = datetime(2026, 10, 27, 3, tzinfo=UTC)
BELOW = 0.4
"""Below every threshold this tool can be seeded with, so the write must ask."""
LIVE_ASKED = 0.675
"""What the Core shipped for the live incident: the model said 0.85, shrunk toward its prior."""
SEEDED_IRREVERSIBLE = 0.85
"""ADR-0045's seed for an update that cannot be undone, above the cold-start ceiling (0.75)."""


class FakeAsker:
    """An asker that returns scripted answers and records what it was shown."""

    def __init__(self, answers: list[str | NoAnswer | None] | None = None) -> None:
        self.answers = list(answers or [])
        self.asked: list[tuple[str, str, list[str], float]] = []

    async def notify(self, *args: Any, **kwargs: Any) -> None:
        """Notifications are not what these tests exercise."""

    async def choose(
        self,
        heading: str,
        prompt: str,
        choices: Any,
        timeout_s: float,
        **_: Any,
    ) -> str | None:
        self.asked.append((heading, prompt, [choice.label for choice in choices], timeout_s))
        answer = self.answers.pop(0) if self.answers else NoAnswer("nothing scripted")
        if isinstance(answer, NoAnswer):
            raise answer
        return answer

    async def text(self, *args: Any, **kwargs: Any) -> str | None:
        raise NoAnswer("not a text question")

    async def pick(self, *args: Any, **kwargs: Any) -> str | None:
        raise NoAnswer("not a list question")


def _command(
    type_: str,
    payload: dict[str, Any],
    *,
    confidence: float = BELOW,
    expires_at: datetime | None = None,
) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.COMMAND,
        type=type_,
        space="me",
        source=Source(app="ppma", app_version="0"),
        target=APP,
        occurred_at=NOW,
        expires_at=expires_at or NOW + timedelta(hours=1),
        confidence=confidence,
        rationale="owner asked for the Obsidian write",
        decision_id=new_ulid(),
        payload=payload,
    )


def _client() -> ContractClient:
    return ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space="me",
        app=APP,
        app_version=VERSION,
        trust_env=False,
    )


@asynccontextmanager
async def _connector(
    vault: Path,
    data: Path,
    asker: Any = None,
    *,
    can_ask: bool = True,
) -> AsyncIterator[tuple[AppRuntime, Connector, Scanner]]:
    runtime = AppRuntime(
        manifest(allow_writes=True),
        _client(),
        data / "app.db",
        clock=ManualClock(NOW),
        can_ask=can_ask,
    )
    scanner = Scanner(vault)
    connector = Connector(runtime, [scanner], asker=asker, clock=lambda: NOW)
    register(runtime, connector)
    try:
        yield runtime, connector, scanner
    finally:
        runtime.close()
        await runtime._client.aclose()


async def _observe(connector: Connector, scanner: Scanner) -> Any:
    """Run the polls a note needs before the connector may replace it."""
    await connector.sync_once()
    await connector.sync_once()
    return connector.states[scanner.vault_id].notes["note.md"]


def _outcome(runtime: AppRuntime, command_id: str) -> dict[str, Any]:
    """The one durable outcome recorded for ``command_id``."""
    with runtime.transaction() as conn:
        row = conn.execute(
            "SELECT outcome_json FROM commands WHERE command_id = ?", (command_id,)
        ).fetchone()
    assert row is not None
    assert row["outcome_json"] is not None, "no outcome was recorded"
    payload: dict[str, Any] = json.loads(row["outcome_json"])["payload"]
    return payload


def test_allow_writes_the_asked_update(tmp_path: Path) -> None:
    asyncio.run(_allow_writes_the_asked_update(tmp_path))


async def _allow_writes_the_asked_update(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("# First\n", encoding="utf-8")
    asker = FakeAsker([ALLOW])
    async with _connector(vault, tmp_path / "data", asker) as (runtime, connector, scanner):
        note = await _observe(connector, scanner)
        command = _command(
            "obsidian.update_note",
            {"vault_id": scanner.vault_id, "note_id": note.note_id, "content": "# Second\n"},
        )
        await runtime._handle_command(command)
        assert [item.command_id for item in runtime.pending_confirmations()] == [command.id]
        assert (vault / "note.md").read_text(encoding="utf-8") == "# First\n"

        await connector.confirm_pending()

        assert asker.asked
        assert asker.asked[0][0].startswith("PPMA wants to:")
        assert runtime.pending_confirmations() == []
        assert (vault / "note.md").read_text(encoding="utf-8") == "# Second\n"
        assert _outcome(runtime, command.id)["status"] == "executed"
        assert _outcome(runtime, command.id)["path"] == "asked"


def test_dont_allow_leaves_the_note_untouched(tmp_path: Path) -> None:
    asyncio.run(_dont_allow_leaves_the_note_untouched(tmp_path))


async def _dont_allow_leaves_the_note_untouched(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("# First\n", encoding="utf-8")
    asker = FakeAsker([DONT_ALLOW])
    async with _connector(vault, tmp_path / "data", asker) as (runtime, connector, scanner):
        note = await _observe(connector, scanner)
        command = _command(
            "obsidian.update_note",
            {"vault_id": scanner.vault_id, "note_id": note.note_id, "content": "# Second\n"},
        )
        await runtime._handle_command(command)
        await connector.confirm_pending()

        assert runtime.pending_confirmations() == []
        assert (vault / "note.md").read_text(encoding="utf-8") == "# First\n"
        assert _outcome(runtime, command.id)["status"] == "rejected"
        assert _outcome(runtime, command.id)["path"] == "asked"


def test_a_note_edited_during_the_ask_is_refused_not_overwritten(tmp_path: Path) -> None:
    asyncio.run(_a_note_edited_during_the_ask_is_refused_not_overwritten(tmp_path))


async def _a_note_edited_during_the_ask_is_refused_not_overwritten(tmp_path: Path) -> None:
    """The person edits the note while the dialog is open: Allow must not clobber the edit."""
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("# First\n", encoding="utf-8")
    asker = FakeAsker([ALLOW])
    async with _connector(vault, tmp_path / "data", asker) as (runtime, connector, scanner):
        note = await _observe(connector, scanner)
        command = _command(
            "obsidian.update_note",
            {"vault_id": scanner.vault_id, "note_id": note.note_id, "content": "# Second\n"},
        )
        await runtime._handle_command(command)
        (vault / "note.md").write_text("# typed by hand\n", encoding="utf-8")

        await connector.confirm_pending()

        assert (vault / "note.md").read_text(encoding="utf-8") == "# typed by hand\n"
        payload = _outcome(runtime, command.id)
        assert payload["status"] == "failed"
        assert payload["path"] == "asked"
        assert payload["detail"].startswith("handler refused:")


def test_the_seeded_irreversible_threshold_asks_for_the_live_confidence(tmp_path: Path) -> None:
    asyncio.run(_the_seeded_irreversible_threshold_asks_for_the_live_confidence(tmp_path))


async def _the_seeded_irreversible_threshold_asks_for_the_live_confidence(tmp_path: Path) -> None:
    """The incident: a 0.675 wire confidence against the 0.85 seed must reach a person."""
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("# First\n", encoding="utf-8")
    asker = FakeAsker([ALLOW])
    async with _connector(vault, tmp_path / "data", asker) as (runtime, connector, scanner):
        note = await _observe(connector, scanner)
        await runtime._handle_command(
            _command(
                "policy.set_threshold",
                {
                    "tool": "obsidian.update_note",
                    "threshold": SEEDED_IRREVERSIBLE,
                    "always_ask": False,
                },
                confidence=1.0,
            )
        )
        command = _command(
            "obsidian.update_note",
            {"vault_id": scanner.vault_id, "note_id": note.note_id, "content": "# Second\n"},
            confidence=LIVE_ASKED,
        )
        await runtime._handle_command(command)
        assert [item.command_id for item in runtime.pending_confirmations()] == [command.id]
        assert (vault / "note.md").read_text(encoding="utf-8") == "# First\n"

        await connector.confirm_pending()
        assert (vault / "note.md").read_text(encoding="utf-8") == "# Second\n"


def test_a_runtime_that_cannot_ask_refuses_instead_of_parking(tmp_path: Path) -> None:
    asyncio.run(_a_runtime_that_cannot_ask_refuses_instead_of_parking(tmp_path))


async def _a_runtime_that_cannot_ask_refuses_instead_of_parking(tmp_path: Path) -> None:
    """``--no-dialogs`` (via ``build``): a write that needs approval fails loudly, not silently."""
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("# First\n", encoding="utf-8")
    app = build([Scanner(vault)], tmp_path / "data", "http://127.0.0.1:0", allow_writes=True)
    connector = app.state.connector
    runtime = connector.runtime
    scanner = next(iter(connector.scanners.values()))
    try:
        await connector.sync_once()
        await connector.sync_once()
        note = connector.states[scanner.vault_id].notes["note.md"]
        command = _command(
            "obsidian.update_note",
            {"vault_id": scanner.vault_id, "note_id": note.note_id, "content": "# Second\n"},
            # This runtime keeps the real clock, so the deadline must be real too.
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        await runtime._handle_command(command)

        assert runtime.pending_confirmations() == []
        assert (vault / "note.md").read_text(encoding="utf-8") == "# First\n"
        payload = _outcome(runtime, command.id)
        assert payload["status"] == "rejected"
        assert payload["detail"] == "confirmation required, but this app cannot ask the user"
    finally:
        runtime.close()
        await runtime._client.aclose()
