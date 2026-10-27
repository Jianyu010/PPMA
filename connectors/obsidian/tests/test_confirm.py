"""An unsure Obsidian write reaches the owner and is answered (#1607)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from ppma_bridge.client import ContractClient
from ppma_bridge.sdk import AppRuntime, Confirmation, accept
from ppma_bridge.sdk.clock import ManualClock
from ppma_bridge.sdk.confirmations import Confirmer, NotOffered
from ppma_bridge.sdk.dialogs import ALLOW, DONT_ALLOW, Choice, Confirm, NoAnswer, Why

from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_obsidian.confirm import PREVIEW_CHARS, Describer
from ppma_obsidian.connector import Connector
from ppma_obsidian.main import build
from ppma_obsidian.manifest import APP, VERSION, manifest
from ppma_obsidian.scanner import Scanner
from ppma_obsidian.tools import register

NOW = datetime(2026, 10, 27, 8, tzinfo=UTC)
UNSURE = 0.6
"""Below the irreversible update's 0.85 threshold, so the runtime asks (ADR-0045)."""


class FakeAsker:
    """Answers each question with the next scripted answer, after an optional side effect."""

    def __init__(self, answers: Sequence[str | None]) -> None:
        self.answers = list(answers)
        self.asked: list[dict[str, Any]] = []
        self.during: Callable[[], Awaitable[None]] | None = None

    async def choose(
        self,
        heading: str,
        prompt: str,
        choices: Sequence[Choice],
        timeout_s: float,
        *,
        kind: str = "decision",
        why: Why | None = None,
        app: str | None = None,
    ) -> str | None:
        self.asked.append({"heading": heading, "prompt": prompt, "app": app, "why": why})
        if self.during is not None:
            await self.during()
        return self.answers.pop(0)

    async def notify(self, *args: Any, **kwargs: Any) -> None:
        """Unused."""

    async def text(self, *args: Any, **kwargs: Any) -> str | None:
        raise NoAnswer("unused")

    async def pick(self, *args: Any, **kwargs: Any) -> str | None:
        raise NoAnswer("unused")


def _update(vault_id: str, note_id: str, content: str) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.COMMAND,
        type="obsidian.update_note",
        space="me",
        source=Source(app="ppma", app_version="0"),
        target=APP,
        occurred_at=NOW,
        expires_at=NOW + timedelta(hours=1),
        confidence=UNSURE,
        rationale="the owner's plan changed",
        decision_id=new_ulid(),
        payload={"vault_id": vault_id, "note_id": note_id, "content": content},
    )


async def _scenario(
    tmp_path: Path,
    answers: Sequence[str | None],
    *,
    content: str = "# Plan\n\nShip on Friday.\n",
    during: Callable[[Path, Connector], Awaitable[None]] | None = None,
    confirmers: list[Confirmer] | None = None,
) -> tuple[Path, FakeAsker, dict[str, Any]]:
    """Ask the owner about one unsure update; return the note, the asker and the outcome.

    ``confirmers``, when given, receives the loop, so ``during`` can read the Feed's listing.
    """
    vault = tmp_path / "Notes"
    vault.mkdir()
    note = vault / "plan.md"
    note.write_text("# Plan\n\nShip on Thursday.\n", encoding="utf-8")
    client = ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space="me",
        app=APP,
        app_version=VERSION,
        trust_env=False,
    )
    runtime = AppRuntime(
        manifest(allow_writes=True), client, tmp_path / "data" / "app.db", clock=ManualClock(NOW)
    )
    scanner = Scanner(vault)
    connector = Connector(runtime, [scanner])
    writer = register(runtime, connector)
    asker = FakeAsker(answers)
    if during is not None:
        hook = during

        async def run_during() -> None:
            await hook(note, connector)

        asker.during = run_during
    describer = Describer(writer)
    confirmer = Confirmer(
        runtime, asker, now=lambda: NOW, describe=describer, presented=describer.presented
    )
    if confirmers is not None:
        confirmers.append(confirmer)
    try:
        await connector.sync_once()
        await connector.sync_once()
        observed = connector.states[scanner.vault_id].notes["plan.md"]
        command = _update(scanner.vault_id, observed.note_id, content)
        await runtime._handle_command(command)
        assert [item.command_id for item in runtime.pending_confirmations()] == [command.id]
        assert note.read_text(encoding="utf-8") == "# Plan\n\nShip on Thursday.\n"  # waits

        await confirmer.confirm_pending()

        outcome = runtime.recorded_outcome(command.id)
        assert outcome is not None
        assert runtime.pending_confirmations() == []
        return note, asker, outcome.payload
    finally:
        runtime.close()
        await client.aclose()


def test_an_unsure_update_waits_for_the_owner_and_runs_once_allowed(tmp_path: Path) -> None:
    note, asker, outcome = asyncio.run(_scenario(tmp_path, [ALLOW]))

    assert note.read_text(encoding="utf-8") == "# Plan\n\nShip on Friday.\n"
    assert (outcome["status"], outcome["path"]) == ("executed", "asked")
    assert outcome["result"]["verified_on_disk"] is True
    question = asker.asked[0]
    assert question["app"] == APP
    assert question["heading"] == "PPMA wants to: replace the note plan.md in the vault Notes"
    assert "-Ship on Thursday." in question["prompt"]
    assert "+Ship on Friday." in question["prompt"]
    assert question["why"].rationale == "the owner's plan changed"


def test_dont_allow_leaves_the_note_as_it_was(tmp_path: Path) -> None:
    note, _, outcome = asyncio.run(_scenario(tmp_path, [DONT_ALLOW]))

    assert note.read_text(encoding="utf-8") == "# Plan\n\nShip on Thursday.\n"
    assert (outcome["status"], outcome["path"]) == ("rejected", "asked")


def test_an_edit_made_while_the_question_was_open_is_never_overwritten(tmp_path: Path) -> None:
    async def edit_and_rescan(note: Path, connector: Connector) -> None:
        note.write_text("# Plan\n\nShip on Monday, says the owner.\n", encoding="utf-8")
        await connector.sync_once()
        await connector.sync_once()  # the scan has caught up: only the review guard is left

    note, _, outcome = asyncio.run(_scenario(tmp_path, [ALLOW], during=edit_and_rescan))

    assert note.read_text(encoding="utf-8") == "# Plan\n\nShip on Monday, says the owner.\n"
    # The owner said yes and the write could not be done: failed, not a refusal by the owner.
    assert (outcome["status"], outcome["path"]) == ("failed", "asked")
    assert "after you reviewed" in outcome["detail"]


def test_a_long_change_is_shown_bounded(tmp_path: Path) -> None:
    _, asker, _ = asyncio.run(
        _scenario(tmp_path, [DONT_ALLOW], content="# Plan\n\n" + "word " * 5000)
    )

    prompt = asker.asked[0]["prompt"]
    assert len(prompt) < PREVIEW_CHARS + 400
    assert "more characters not shown" in prompt


def test_writes_need_an_asker_and_the_read_only_connector_has_no_loop(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    address = "http://127.0.0.1:8793"

    with pytest.raises(ValueError, match="asker"):
        build([Scanner(vault)], tmp_path / "w", address, allow_writes=True)

    read_only = build([Scanner(vault)], tmp_path / "r", address)
    assert read_only.state.confirmer is None

    writes = build(
        [Scanner(vault)], tmp_path / "rw", address, allow_writes=True, asker=FakeAsker([])
    )
    confirmer = writes.state.confirmer
    assert isinstance(confirmer, Confirmer)
    assert isinstance(confirmer.describe, Describer)
    for app in (read_only, writes):
        app.state.connector.runtime.close()


def test_an_update_whose_note_cannot_be_shown_fails_closed(tmp_path: Path) -> None:
    """#1651 F1: no generic question for a replacement; an Allow that still arrives writes
    nothing (one from an old window, say)."""

    async def scenario() -> tuple[Path, Confirm | None, dict[str, Any]]:
        vault = tmp_path / "Notes"
        vault.mkdir()
        note = vault / "plan.md"
        note.write_text("# Plan\n\nShip on Thursday.\n", encoding="utf-8")
        client = ContractClient(
            "http://127.0.0.1:8765",
            "unpaired",
            space="me",
            app=APP,
            app_version=VERSION,
            trust_env=False,
        )
        runtime = AppRuntime(
            manifest(allow_writes=True),
            client,
            tmp_path / "data" / "app.db",
            clock=ManualClock(NOW),
        )
        scanner = Scanner(vault)
        connector = Connector(runtime, [scanner])
        describe = Describer(register(runtime, connector))
        try:
            await connector.sync_once()
            await connector.sync_once()
            observed = connector.states[scanner.vault_id].notes["plan.md"]
            command = _update(scanner.vault_id, observed.note_id, "# Replaced unseen\n")
            await runtime._handle_command(command)
            [item] = runtime.pending_confirmations()
            saved = connector.states.pop(scanner.vault_id)  # as before a restart's first scan
            question = describe(item)
            assert question is not None
            describe.presented(item, question)  # the owner is shown it, e.g. in a window
            connector.states[scanner.vault_id] = saved
            await runtime.confirm(item.command_id, accept)
            outcome = runtime.recorded_outcome(command.id)
            assert outcome is not None
            return note, question, outcome.payload
        finally:
            runtime.close()
            await client.aclose()

    note, question, outcome = asyncio.run(scenario())

    assert question is not None
    assert question.heading == "PPMA wants to: replace a note it cannot show you right now"
    assert [choice.label for choice in question.choices] == [DONT_ALLOW]  # no Allow offered
    assert note.read_text(encoding="utf-8") == "# Plan\n\nShip on Thursday.\n"
    assert (outcome["status"], outcome["path"]) == ("failed", "asked")
    assert "could not be shown" in outcome["detail"]


def test_a_create_it_cannot_check_is_shown_bounded_and_escaped(tmp_path: Path) -> None:
    """#1651 F4: no generic question with the raw body when the create's path cannot be checked."""

    async def scenario() -> Confirm:
        vault = tmp_path / "Notes"
        vault.mkdir()
        client = ContractClient(
            "http://127.0.0.1:8765",
            "unpaired",
            space="me",
            app=APP,
            app_version=VERSION,
            trust_env=False,
        )
        runtime = AppRuntime(
            manifest(allow_writes=True),
            client,
            tmp_path / "data" / "app.db",
            clock=ManualClock(NOW),
        )
        scanner = Scanner(vault)
        connector = Connector(runtime, [scanner])
        describe = Describer(register(runtime, connector))
        try:
            await connector.sync_once()
            question = describe(
                Confirmation(
                    command_id=new_ulid(),
                    tool="obsidian.create_note",
                    args={
                        "vault_id": scanner.vault_id,
                        "path": "missing/note.md",  # no such parent: the write must be refused
                        "content": "body\nworkspace: forged\n" + "word " * 5000,
                    },
                    rationale="the owner asked for a note",
                    expires_at=NOW + timedelta(hours=1),
                )
            )
            assert question is not None
            return question
        finally:
            runtime.close()
            await client.aclose()

    question = asyncio.run(scenario())

    assert question.heading.startswith('PPMA wants to: create the note "missing/note.md"')
    assert "could not check" in question.heading
    # The body is one escaped JSON line: its own newline cannot start a ``workspace:`` line.
    assert "\\n" in question.prompt
    assert not [line for line in question.prompt.splitlines() if line.startswith("workspace:")]
    # Bounded like every other preview, and still answerable: the write reports why it failed.
    assert len(question.prompt) < PREVIEW_CHARS + 500
    assert "more characters not shown" in question.prompt
    assert [choice.label for choice in question.choices] == [ALLOW, DONT_ALLOW]


def test_listing_for_the_feed_never_moves_the_reviewed_version(tmp_path: Path) -> None:
    """#1660 F1: the Feed lists pending questions on every refresh; only what the owner was
    shown counts, so an edit after the window opened is never covered by its Allow."""

    async def edit_then_list(note: Path, connector: Connector) -> None:
        note.write_text("# Plan\n\nShip on Monday, says the owner.\n", encoding="utf-8")
        await connector.sync_once()
        await connector.sync_once()
        listing.append(loop[0].listing())  # a Feed refresh while the window is open

    listing: list[list[dict[str, Any]]] = []
    loop: list[Confirmer] = []
    note, _, outcome = asyncio.run(
        _scenario(tmp_path, [ALLOW], during=edit_then_list, confirmers=loop)
    )

    assert "Monday" in listing[0][0]["prompt"]  # the Feed shows the new text...
    # ...but the window's Allow covered only what it showed: nothing is overwritten.
    assert note.read_text(encoding="utf-8") == "# Plan\n\nShip on Monday, says the owner.\n"
    assert (outcome["status"], outcome["path"]) == ("failed", "asked")
    assert "after you reviewed" in outcome["detail"]


def test_a_feed_allow_to_a_question_without_allow_is_refused(tmp_path: Path) -> None:
    """#1660 F2: an answer is matched to the question's choices, never to a button position."""

    async def scenario() -> tuple[Path, list[str]]:
        vault = tmp_path / "Notes"
        vault.mkdir()
        note = vault / "plan.md"
        note.write_text("# Plan\n", encoding="utf-8")
        client = ContractClient(
            "http://127.0.0.1:8765",
            "unpaired",
            space="me",
            app=APP,
            app_version=VERSION,
            trust_env=False,
        )
        runtime = AppRuntime(
            manifest(allow_writes=True),
            client,
            tmp_path / "data" / "app.db",
            clock=ManualClock(NOW),
        )
        scanner = Scanner(vault)
        connector = Connector(runtime, [scanner])
        describer = Describer(register(runtime, connector))
        confirmer = Confirmer(
            runtime, FakeAsker([]), describe=describer, presented=describer.presented
        )
        try:
            await connector.sync_once()
            await connector.sync_once()
            observed = connector.states[scanner.vault_id].notes["plan.md"]
            await runtime._handle_command(_update(scanner.vault_id, observed.note_id, "# New\n"))
            connector.states.pop(scanner.vault_id)  # unreadable now: the question has no Allow
            [listed] = confirmer.listing()
            with pytest.raises(NotOffered):
                await confirmer.decide(listed["command_id"], "allow", listed["digest"])
            assert runtime.pending_confirmations() != []  # still waiting; nothing recorded
            status = await confirmer.decide(listed["command_id"], "dont_allow", listed["digest"])
            return note, [str(status)]
        finally:
            runtime.close()
            await client.aclose()

    note, statuses = asyncio.run(scenario())

    assert statuses == ["rejected"]
    assert note.read_text(encoding="utf-8") == "# Plan\n"
