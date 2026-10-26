"""The Anki app's review events and its opt-in card-write tool (#1002).

Reading review outcomes is the first capability: one ``anki.review_recorded`` per answered card,
and one ``anki.weak_topic`` when the same deck topic lapses repeatedly. Card text never leaves
the collection: an event names decks, card and note ids, tags and scheduling numbers, never a
field value. ``anki.add_note`` exists only when the owner starts the connector with
``--allow-writes``, and PPMA asks before it is ever called.
"""

from typing import Any

from ppma_contracts.flow import Sensitivity
from ppma_contracts.manifest import AppManifest, EventTypeDecl, ToolDecl, ToolEffect

APP = "anki"
VERSION = "0.1.0"

_STRING = {"type": "string"}
_TIME = {"type": "string", "format": "date-time"}
_INT = {"type": "integer"}
_IDS = {"type": "array", "items": _INT, "maxItems": 20}
_DECKS = {"type": "array", "items": _STRING, "maxItems": 50}
_TOPIC_SOURCE = {"enum": ["tag", "deck"]}


def _object(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    """Return a closed JSON object schema for one event payload."""
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def _event(type_: str, description: str, schema: dict[str, Any]) -> EventTypeDecl:
    """Declare one app event under the personal-data flow label."""
    return EventTypeDecl(
        type=f"{APP}.{type_}",
        description=description,
        payload_schema=schema,
        sensitivity=Sensitivity.PERSONAL,
    )


MANIFEST = AppManifest(
    app=APP,
    version=VERSION,
    display_name="Anki (read-only)",
    emits=(
        _event(
            "review_recorded",
            "One card was answered in a selected deck; scheduling numbers, never card text.",
            _object(
                {
                    "deck": _STRING,
                    "card_id": _INT,
                    "note_id": {"type": ["integer", "null"]},
                    "topic": _STRING,
                    "topic_source": _TOPIC_SOURCE,
                    "ease": {"type": "integer", "minimum": 1, "maximum": 4},
                    "review_type": {"type": "integer", "minimum": 0, "maximum": 4},
                    "interval_days": _INT,
                    "previous_interval_days": _INT,
                    "lapsed": {"type": "boolean"},
                    "answered_at": _TIME,
                },
                [
                    "deck",
                    "card_id",
                    "note_id",
                    "topic",
                    "topic_source",
                    "ease",
                    "review_type",
                    "interval_days",
                    "previous_interval_days",
                    "lapsed",
                    "answered_at",
                ],
            ),
        ),
        _event(
            "weak_topic",
            "A deck topic lapsed repeatedly inside one window; the evidence is the card ids.",
            _object(
                {
                    "deck": _STRING,
                    "topic": _STRING,
                    "topic_source": _TOPIC_SOURCE,
                    "lapses": _INT,
                    "window_days": _INT,
                    "threshold": _INT,
                    "card_ids": _IDS,
                    "first_lapse_at": _TIME,
                    "last_lapse_at": _TIME,
                },
                [
                    "deck",
                    "topic",
                    "topic_source",
                    "lapses",
                    "window_days",
                    "threshold",
                    "card_ids",
                    "first_lapse_at",
                    "last_lapse_at",
                ],
            ),
        ),
        _event(
            "reviews_unavailable",
            "Anki review outcomes could not be read; the reason is typed, never a card text.",
            _object(
                {
                    "reason": {"enum": ["not_running", "refused", "api_unsupported", "error"]},
                    "detail": {"type": "string", "maxLength": 300},
                },
                ["reason", "detail"],
            ),
        ),
        _event(
            "reviews_available",
            "Review outcomes are readable again after an outage in a selected deck set.",
            _object({"decks": _DECKS, "reviews_seen": _INT}, ["decks", "reviews_seen"]),
        ),
    ),
    tools=(
        ToolDecl(
            name="anki.due_summary",
            description="Count the cards a selected deck owes now, without reading card text.",
            input_schema=_object({"deck": _STRING}, ["deck"]),
            output_schema=_object(
                {"deck": _STRING, "due": _INT, "new": _INT}, ["deck", "due", "new"]
            ),
            effect=ToolEffect.NONE,
            reversible=True,
        ),
    ),
)

_WRITE_TOOLS = (
    ToolDecl(
        name="anki.add_note",
        description=(
            "Create one note in a selected deck after explicit approval; the note is read back "
            "from the collection before the outcome claims it exists."
        ),
        input_schema=_object(
            {
                "deck": _STRING,
                "model": _STRING,
                "fields": {
                    "type": "object",
                    "maxProperties": 20,
                    "additionalProperties": {"type": "string", "maxLength": 5_000},
                },
                "tags": {"type": "array", "items": _STRING, "maxItems": 20},
            },
            ["deck", "model", "fields"],
        ),
        output_schema=_object(
            {
                "operation_id": _STRING,
                "note_id": _INT,
                "deck": _STRING,
                "model": _STRING,
                # The receipt reports the note as Anki holds it: the 20 requested tags plus the
                # ``ppma-op-<id>`` marker, so the honest maximum is 21 (#1002 F2).
                "tags": {"type": "array", "items": _STRING, "maxItems": 21},
                "fields_hash": _STRING,
                "verified_in_anki": {"type": "boolean", "const": True},
            },
            [
                "operation_id",
                "note_id",
                "deck",
                "model",
                "tags",
                "fields_hash",
                "verified_in_anki",
            ],
        ),
        effect=ToolEffect.CREATE,
        # Anki keeps the note in the collection until the user deletes it, but deleting it is a
        # plain action the owner can take, so the write is reversible.
        reversible=True,
        # Creating a card is a durable change to the owner's study material: PPMA asks first.
        requires_confirmation=True,
        default_threshold=0.5,
    ),
)


def manifest(*, allow_writes: bool = False) -> AppManifest:
    """Return the default sensor manifest or the explicitly write-enabled variant."""
    if not allow_writes:
        return MANIFEST
    return MANIFEST.model_copy(
        update={
            "display_name": "Anki (writes enabled)",
            "version": VERSION,
            "tools": (*MANIFEST.tools, *_WRITE_TOOLS),
        }
    )
