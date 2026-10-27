"""Confirmed, idempotent card writes and the bounded due summary (#1002)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from ppma_bridge.sdk import accept, dismiss, reject

from ppma_anki import tools as anki_tools
from ppma_anki.manifest import manifest
from ppma_anki.tools import AddNote, NoteWriter

from .conftest import Harness, command, harness
from .fake_anki import FakeAnki

ARGS: dict[str, Any] = {
    "deck": "Default",
    "model": "Basic",
    "fields": {"Front": "What is a lapse?", "Back": "A card that had left learning fell back"},
    "tags": ["ppma"],
}


def _outcome(h: Harness, message: Any) -> dict[str, Any]:
    """Return the persisted outcome payload for one command."""
    record = h.runtime.recorded_outcome(message.id)
    assert record is not None
    return dict(record.payload)


async def _decide(h: Harness, message: Any, decision: Any) -> None:
    """Hand the command to the runtime and answer its confirmation like a user would."""
    await h.runtime._handle_command(message)
    await h.runtime.confirm(message.id, decision)


def _run(h: Harness, message: Any, decision: Any) -> None:
    asyncio.run(_decide(h, message, decision))


def test_the_due_summary_counts_without_listing_cards(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Default",))
    fake.due["Default"] = {"due": 3, "new": 2}
    with harness(tmp_path, ["Default"], fake=fake) as h:
        message = command("anki.due_summary", {"deck": "Default"})
        asyncio.run(h.runtime._handle_command(message))
        outcome = _outcome(h, message)
        assert outcome["status"] == "executed"
        assert outcome["result"] == {"deck": "Default", "due": 3, "new": 2}


def test_the_due_summary_refuses_a_deck_the_owner_did_not_select(tmp_path: Path) -> None:
    with harness(tmp_path, ["Default"]) as h:
        message = command("anki.due_summary", {"deck": "Everything"})
        asyncio.run(h.runtime._handle_command(message))
        outcome = _outcome(h, message)
        assert outcome["status"] == "rejected"
        assert "not selected" in outcome["detail"]


def test_writes_do_not_exist_until_the_owner_enables_them(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Default",))
    with harness(tmp_path, ["Default"], fake=fake) as h:
        message = command("anki.add_note", ARGS)
        asyncio.run(h.runtime._handle_command(message))
        outcome = _outcome(h, message)
        assert outcome["status"] == "rejected"
        assert fake.add_calls == []


def test_an_approved_write_creates_one_verified_note(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Default",))
    with harness(tmp_path, ["Default"], fake=fake, allow_writes=True) as h:
        message = command("anki.add_note", ARGS)
        asyncio.run(h.runtime._handle_command(message))
        pending = h.runtime.pending_confirmations()
        assert [(item.tool, item.command_id) for item in pending] == [("anki.add_note", message.id)]
        assert fake.add_calls == []

        asyncio.run(h.runtime.confirm(message.id, accept))
        outcome = _outcome(h, message)
        assert outcome["status"] == "executed"
        result = outcome["result"]
        assert result["verified_in_anki"] is True
        assert result["operation_id"] == anki_tools.operation_id(message.id)
        note = fake.notes[result["note_id"]]
        assert note["fields"]["Front"]["value"] == ARGS["fields"]["Front"]
        assert note["modelName"] == "Basic"
        assert result["tags"] == sorted({"ppma", anki_tools.marker_tag(result["operation_id"])})
        assert result["fields_hash"]
        assert len(fake.add_calls) == 1


def test_the_maximum_tag_selection_still_fits_the_declared_receipt(tmp_path: Path) -> None:
    """20 requested tags plus this operation's marker is 21; the schema must admit all of them."""
    fake = FakeAnki(decks=("Default",))
    tags = [f"tag{index}" for index in range(20)]
    with harness(tmp_path, ["Default"], fake=fake, allow_writes=True) as h:
        receipt = asyncio.run(
            NoteWriter(h.connector).add(AddNote.model_validate({**ARGS, "tags": tags}), "01TAGS")
        )
        assert receipt is not None
        assert len(receipt["tags"]) == 21
        declared = next(
            int(tool.output_schema["properties"]["tags"]["maxItems"])
            for tool in manifest(allow_writes=True).tools
            if tool.name == "anki.add_note" and tool.output_schema is not None
        )
        assert declared == len(receipt["tags"])


def test_a_rejected_confirmation_writes_nothing(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Default",))
    with harness(tmp_path, ["Default"], fake=fake, allow_writes=True) as h:
        message = command("anki.add_note", ARGS)
        _run(h, message, reject)
        assert _outcome(h, message)["status"] == "rejected"
        assert fake.add_calls == []


def test_a_cancelled_confirmation_never_reports_success(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Default",))
    with harness(tmp_path, ["Default"], fake=fake, allow_writes=True) as h:
        message = command("anki.add_note", ARGS)
        _run(h, message, dismiss)
        assert _outcome(h, message)["status"] == "dismissed"
        assert fake.add_calls == []


def test_the_same_command_delivered_twice_adds_one_note(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Default",))
    with harness(tmp_path, ["Default"], fake=fake, allow_writes=True) as h:
        writer = NoteWriter(h.connector)
        args = AddNote.model_validate(ARGS)
        first = asyncio.run(writer.add(args, "01COMMAND"))
        second = asyncio.run(writer.add(args, "01COMMAND"))
        assert first == second
        assert len(fake.add_calls) == 1
        assert len(fake.notes) == 1


def test_a_retry_finds_the_note_an_interrupted_write_created(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Default",))
    with harness(tmp_path, ["Default"], fake=fake, allow_writes=True) as h:
        writer = NoteWriter(h.connector)
        operation = anki_tools.operation_id("01RETRY")
        note_id, _ = fake.note(
            "Default", fields=ARGS["fields"], tags=[anki_tools.marker_tag(operation)]
        )
        receipt = asyncio.run(writer.add(AddNote.model_validate(ARGS), "01RETRY"))
        assert receipt is not None
        assert receipt["note_id"] == note_id
        assert receipt["operation_id"] == operation
        assert fake.add_calls == []
        assert len(fake.notes) == 1


def test_an_anki_refusal_is_a_failed_outcome_not_a_success(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Default",))
    fake.add_error = "cannot create note because it is a duplicate"
    with harness(tmp_path, ["Default"], fake=fake, allow_writes=True) as h:
        message = command("anki.add_note", ARGS)
        _run(h, message, accept)
        outcome = _outcome(h, message)
        assert outcome["status"] == "failed"
        assert "handler refused" in outcome["detail"]
        assert "duplicate" in outcome["detail"]


def test_a_note_anki_stored_differently_is_not_reported_as_executed(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Default",))
    fake.mangle = "something else"
    with harness(tmp_path, ["Default"], fake=fake, allow_writes=True) as h:
        message = command("anki.add_note", ARGS)
        _run(h, message, accept)
        outcome = _outcome(h, message)
        assert outcome["status"] == "failed"
        assert "different value" in outcome["detail"]


def test_an_interruption_after_the_note_landed_reports_executed_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeAnki(decks=("Default",))
    with harness(tmp_path, ["Default"], fake=fake, allow_writes=True) as h:

        def fail_to_record(*args: object, **kwargs: object) -> None:
            raise RuntimeError("store unavailable after the note landed")

        monkeypatch.setattr(NoteWriter, "remember", fail_to_record)
        message = command("anki.add_note", ARGS)
        _run(h, message, accept)
        outcome = _outcome(h, message)
        assert outcome["status"] == "executed"
        assert len(fake.notes) == 1
        assert len(fake.add_calls) == 1


def test_an_interruption_that_never_landed_is_failed_not_retried(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Default",))
    with harness(tmp_path, ["Default"], fake=fake, allow_writes=True) as h:
        fake.down = True
        message = command("anki.add_note", ARGS)
        _run(h, message, accept)
        outcome = _outcome(h, message)
        assert outcome["status"] == "failed"
        assert fake.add_calls == []
        assert len(fake.notes) == 0


def test_the_same_content_under_another_command_is_not_created_twice(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Default",))
    with harness(tmp_path, ["Default"], fake=fake, allow_writes=True) as h:
        first = command("anki.add_note", ARGS)
        _run(h, first, accept)
        assert _outcome(h, first)["status"] == "executed"
        second = command("anki.add_note", ARGS)
        _run(h, second, accept)
        assert _outcome(h, second)["status"] == "failed"
        assert len(fake.notes) == 1


def test_a_write_to_an_unselected_deck_is_refused(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Default", "Other"))
    with harness(tmp_path, ["Default"], fake=fake, allow_writes=True) as h:
        message = command("anki.add_note", {**ARGS, "deck": "Other"})
        _run(h, message, accept)
        outcome = _outcome(h, message)
        assert outcome["status"] == "failed"
        assert "not selected" in outcome["detail"]
        assert fake.add_calls == []


def test_a_write_without_fields_is_refused(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Default",))
    with harness(tmp_path, ["Default"], fake=fake, allow_writes=True) as h:
        message = command("anki.add_note", {**ARGS, "fields": {}})
        _run(h, message, accept)
        outcome = _outcome(h, message)
        assert outcome["status"] == "failed"
        assert fake.add_calls == []


def test_a_tag_with_whitespace_is_refused(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Default",))
    with harness(tmp_path, ["Default"], fake=fake, allow_writes=True) as h:
        message = command("anki.add_note", {**ARGS, "tags": ["two words"]})
        _run(h, message, accept)
        outcome = _outcome(h, message)
        assert outcome["status"] == "failed"
        assert fake.add_calls == []


def test_an_unreachable_add_on_fails_the_summary_instead_of_reporting_zero(
    tmp_path: Path,
) -> None:
    fake = FakeAnki(decks=("Default",))
    fake.down = True
    with harness(tmp_path, ["Default"], fake=fake) as h:
        message = command("anki.due_summary", {"deck": "Default"})
        asyncio.run(h.runtime._handle_command(message))
        outcome = _outcome(h, message)
        assert outcome["status"] == "failed"
        assert "AnkiUnavailable" in outcome["detail"]
