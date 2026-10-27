"""The deck's due summary and confirmed, idempotent card writes (#1002).

``anki.due_summary`` counts what a selected deck owes now and reads no card text. ``anki.add_note``
only exists after the owner starts the connector with ``--allow-writes``, and PPMA's own
confirmation gate runs before it. Every created note carries a ``ppma-op-<id>`` tag derived from
the command id, so a duplicate delivery, a retry or an interrupted write finds the note it already
created instead of creating a second one. A receipt is returned only after the note was read back
from the collection with the exact fields, deck and model that were requested.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from ppma_bridge.sdk import AppRuntime, Refused, ToolCall
from pydantic import Field, ValidationError

from ppma_anki.client import AnkiRefused
from ppma_anki.connector import Connector
from ppma_contracts.base import ContractModel
from ppma_contracts.envelope import Message
from ppma_contracts.standard import CommandOutcomePayload, OutcomePath, OutcomeStatus

OPERATIONS_TABLE = "anki_operations"
MARKER_PREFIX = "ppma-op"
MAX_FIELDS = 20
MAX_FIELD_CHARS = 5_000
MAX_TAGS = 20
MAX_NAME_CHARS = 200


class DueSummary(ContractModel):
    """Arguments for counting one selected deck's outstanding cards."""

    deck: str


class AddNote(ContractModel):
    """Arguments for one confirmed note creation in a selected deck."""

    deck: str
    model: str
    fields: dict[str, str] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)


def _failed(detail: str) -> CommandOutcomePayload:
    """Return a conservative recovery result; an unconfirmed write is never repeated."""
    return CommandOutcomePayload(status=OutcomeStatus.FAILED, path=OutcomePath.AUTO, detail=detail)


def _executed(result: dict[str, Any]) -> CommandOutcomePayload:
    """Return the recovery result for a write verified inside the collection."""
    return CommandOutcomePayload(
        status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO, result=result
    )


def operation_id(command_id: str) -> str:
    """Derive the operation id from the command alone, so a retry names the same operation."""
    return hashlib.sha256(command_id.encode("utf-8")).hexdigest()[:16]


def marker_tag(operation: str) -> str:
    """Return the tag that lets a later check find what this operation created."""
    return f"{MARKER_PREFIX}-{operation}"


def fields_hash(fields: dict[str, str]) -> str:
    """Hash the requested field values canonically; the digest is the receipt's evidence."""
    canonical = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _text(value: str, *, name: str, limit: int) -> str:
    """Validate one owner-supplied name-like string, refusing empty or oversized values."""
    clean = value.strip()
    if not clean or len(clean) > limit or any(ord(char) < 32 for char in clean):
        raise Refused(f"{name} must be a short single-line value.")
    return clean


class NoteWriter:
    """Validate a deck-scoped note and verify it in Anki before any receipt is returned."""

    def __init__(self, connector: Connector) -> None:
        self.connector = connector
        with connector.runtime.transaction() as conn:
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {OPERATIONS_TABLE} ("
                "command_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL, "
                "note_id INTEGER NOT NULL, deck TEXT NOT NULL, model TEXT NOT NULL, "
                "tags TEXT NOT NULL, fields_hash TEXT NOT NULL, created_at TEXT NOT NULL)"
            )

    def _normalized(self, args: AddNote) -> tuple[str, str, dict[str, str], list[str]]:
        """Return the deck, model, fields and tags this connector is willing to write."""
        deck = _text(args.deck, name="The deck name", limit=MAX_NAME_CHARS)
        if deck not in self.connector.decks:
            raise Refused("The requested deck is not selected on this connector.")
        model = _text(args.model, name="The note type name", limit=MAX_NAME_CHARS)
        if not args.fields or len(args.fields) > MAX_FIELDS:
            raise Refused(f"A note needs between 1 and {MAX_FIELDS} fields.")
        fields: dict[str, str] = {}
        for raw_name, raw_value in args.fields.items():
            name = _text(raw_name, name="A field name", limit=MAX_NAME_CHARS)
            if not isinstance(raw_value, str) or len(raw_value) > MAX_FIELD_CHARS:
                raise Refused(f"The field {name} exceeds {MAX_FIELD_CHARS} characters.")
            fields[name] = raw_value
        if not any(value.strip() for value in fields.values()):
            raise Refused("A note needs at least one non-empty field.")
        if len(args.tags) > MAX_TAGS:
            raise Refused(f"A note accepts at most {MAX_TAGS} tags.")
        tags = [_text(tag, name="A tag", limit=MAX_NAME_CHARS) for tag in args.tags]
        if any(len(tag.split()) != 1 for tag in tags):
            raise Refused("An Anki tag cannot contain whitespace.")
        return deck, model, fields, tags

    def recorded(self, command_id: str) -> dict[str, Any] | None:
        """Return an earlier receipt for this exact command, so a retry changes nothing."""
        with self.connector.runtime.transaction() as conn:
            row = conn.execute(
                f"SELECT operation_id, note_id, deck, model, tags, fields_hash "
                f"FROM {OPERATIONS_TABLE} WHERE command_id = ?",
                (command_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "operation_id": str(row[0]),
            "note_id": int(row[1]),
            "deck": str(row[2]),
            "model": str(row[3]),
            "tags": json.loads(str(row[4])),
            "fields_hash": str(row[5]),
            "verified_in_anki": True,
        }

    def remember(self, command_id: str, receipt: dict[str, Any]) -> None:
        """Record the landed operation so a retry and a reconcile both find it."""
        with self.connector.runtime.transaction() as conn:
            conn.execute(
                f"INSERT OR REPLACE INTO {OPERATIONS_TABLE} "
                "(command_id, operation_id, note_id, deck, model, tags, fields_hash, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    command_id,
                    str(receipt["operation_id"]),
                    int(receipt["note_id"]),
                    str(receipt["deck"]),
                    str(receipt["model"]),
                    json.dumps(list(receipt["tags"])),
                    str(receipt["fields_hash"]),
                    datetime.now(UTC).isoformat(),
                ),
            )

    async def _marker_notes(self, marker: str) -> list[int]:
        """Find the notes carrying this operation's exact tag; a prefix match is not enough."""
        found = await self.connector.client.call("findNotes", query=f"tag:{marker}")
        if not isinstance(found, list):
            raise AnkiRefused("Anki did not answer with a note search result.")
        candidates = [
            note_id
            for note_id in found
            if isinstance(note_id, int) and not isinstance(note_id, bool) and note_id > 0
        ]
        if not candidates:
            return []
        info = await self.connector.client.call("notesInfo", notes=candidates)
        if not isinstance(info, list):
            raise AnkiRefused("Anki did not answer with note information.")
        exact = []
        for note in info:
            if not isinstance(note, dict):
                continue
            tags = note.get("tags")
            if isinstance(tags, list) and marker in tags and isinstance(note.get("noteId"), int):
                exact.append(int(note["noteId"]))
        return exact

    async def _verified(
        self,
        note_id: int,
        *,
        operation: str,
        deck: str,
        model: str,
        fields: dict[str, str],
        tags: list[str],
        marker: str,
    ) -> dict[str, Any]:
        """Read the note back and refuse a receipt for anything Anki did not store as asked."""
        info = await self.connector.client.call("notesInfo", notes=[note_id])
        if not isinstance(info, list) or not info or not isinstance(info[0], dict):
            raise Refused("Anki did not return the note after writing; inspect the deck.")
        note = info[0]
        if note.get("noteId") != note_id or note.get("modelName") != model:
            raise Refused(
                "Anki returned a different note than the one requested; inspect the deck."
            )
        stored = note.get("fields")
        if not isinstance(stored, dict):
            raise Refused("Anki did not return the note's fields; inspect the deck.")
        for name, value in fields.items():
            cell = stored.get(name)
            if not isinstance(cell, dict) or cell.get("value") != value:
                raise Refused(
                    f"Anki stored a different value for the field {name}; nothing was retried."
                )
        stored_tags = note.get("tags")
        if not isinstance(stored_tags, list) or marker not in stored_tags:
            raise Refused("Anki did not keep this operation's tag; inspect the deck.")
        card_ids = note.get("cards")
        if not isinstance(card_ids, list) or not card_ids:
            raise Refused("Anki did not create a card for the note; inspect the deck.")
        cards = await self.connector.client.call("cardsInfo", cards=[card_ids[0]])
        if not isinstance(cards, list) or not cards or not isinstance(cards[0], dict):
            raise Refused("Anki did not return the note's card; inspect the deck.")
        if cards[0].get("deckName") != deck:
            raise Refused("Anki put the note in a different deck; inspect the deck.")
        # The receipt describes the note as the collection reports it: the marker tag is there.
        return {
            "operation_id": operation,
            "note_id": note_id,
            "deck": deck,
            "model": model,
            "tags": sorted({*tags, marker}),
            "fields_hash": fields_hash(fields),
            "verified_in_anki": True,
        }

    async def landed(self, args: AddNote, command_id: str) -> dict[str, Any] | None:
        """Return the receipt of an operation that already landed, or None; never writes."""
        recorded = self.recorded(command_id)
        if recorded is not None:
            return recorded
        deck, model, fields, tags = self._normalized(args)
        operation = operation_id(command_id)
        marker = marker_tag(operation)
        found = await self._marker_notes(marker)
        if len(found) > 1:
            raise Refused("Anki already holds more than one note for this operation; inspect it.")
        if not found:
            return None
        return await self._verified(
            found[0],
            operation=operation,
            deck=deck,
            model=model,
            fields=fields,
            tags=tags,
            marker=marker,
        )

    async def add(self, args: AddNote, command_id: str) -> dict[str, Any]:
        """Create one note, or return the note an earlier delivery of this command created."""
        landed = await self.landed(args, command_id)
        if landed is not None:
            return landed
        deck, model, fields, tags = self._normalized(args)
        operation = operation_id(command_id)
        created = await self.connector.client.call(
            "addNote",
            note={
                "deckName": deck,
                "modelName": model,
                "fields": fields,
                "tags": [*tags, marker_tag(operation)],
                "options": {"allowDuplicate": False, "duplicateScope": "deck"},
            },
        )
        if not isinstance(created, int) or isinstance(created, bool) or created <= 0:
            # AnkiConnect answers null when it declined, for example for a duplicate.
            raise Refused("Anki did not create the note; the same content may already exist.")
        receipt = await self._verified(
            created,
            operation=operation,
            deck=deck,
            model=model,
            fields=fields,
            tags=tags,
            marker=marker_tag(operation),
        )
        self.remember(command_id, receipt)
        return receipt


async def due_summary(connector: Connector, args: DueSummary) -> dict[str, Any]:
    """Count due and new cards in one selected deck; the collection itself is never listed."""
    deck = _text(args.deck, name="The deck name", limit=MAX_NAME_CHARS)
    if deck not in connector.decks:
        raise Refused("The requested deck is not selected on this connector.")
    if '"' in deck:
        # The search grammar has no escape for a quote in a deck name.
        raise Refused("This deck name cannot be counted by Anki's search grammar.")
    counts = {}
    for key, search in (("due", "is:due"), ("new", "is:new")):
        found = await connector.client.call("findCards", query=f'deck:"{deck}" {search}')
        if not isinstance(found, list):
            raise AnkiRefused("Anki did not answer with a card search result.")
        counts[key] = len(found)
    return {"deck": deck, "due": counts["due"], "new": counts["new"]}


def register(runtime: AppRuntime, connector: Connector, *, allow_writes: bool) -> None:
    """Register the read tool, and the confirmed write tools only when they were opted into."""

    @runtime.tool("anki.due_summary")
    async def due(call: ToolCall) -> dict[str, Any]:
        try:
            args = DueSummary.model_validate(call.args)
        except ValidationError as exc:
            raise Refused("The deck summary arguments are not valid.") from exc
        try:
            return await due_summary(connector, args)
        except AnkiRefused as exc:
            raise Refused(f"Anki refused the deck summary: {exc}") from exc

    if not allow_writes:
        return

    writer = NoteWriter(connector)

    @runtime.reconcile("anki.add_note")
    async def reconcile_add(command: Message) -> CommandOutcomePayload:
        try:
            args = AddNote.model_validate(command.payload)
        except ValidationError as exc:
            return _failed(f"Interrupted Anki write has unusable arguments: {exc.error_count()}")
        async with connector.lock:
            try:
                receipt = await writer.landed(args, command.id)
            except Refused as exc:
                return _failed(f"Interrupted Anki write was not repeated: {exc.reason}")
            except AnkiRefused as exc:
                return _failed(f"Interrupted Anki write could not be checked: {exc}")
        if receipt is None:
            return _failed("Interrupted Anki write was not repeated.")
        return _executed(receipt)

    @runtime.tool("anki.add_note")
    async def add(call: ToolCall) -> dict[str, Any]:
        try:
            args = AddNote.model_validate(call.args)
        except ValidationError as exc:
            raise Refused("The card write arguments are not valid.") from exc
        async with connector.lock:
            try:
                return await writer.add(args, call.command_id)
            except AnkiRefused as exc:
                raise Refused(f"Anki refused the card write: {exc}") from exc
