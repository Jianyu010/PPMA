"""The read-only Obsidian app's declared knowledge-change events.

The connector never writes notes. Every event is labelled personal; excerpts are absent unless
the owner explicitly enables them, and no event contains a whole note or a vault dump.
"""

from typing import Any

from ppma_contracts.flow import Sensitivity
from ppma_contracts.manifest import AppManifest, EventTypeDecl

APP = "obsidian"
VERSION = "0.1.0"

_STRING = {"type": "string"}
_TIME = {"type": "string", "format": "date-time"}
_STRINGS = {"type": "array", "items": _STRING, "maxItems": 100}
_LINKS = {"type": "array", "items": {"type": "string", "maxLength": 240}, "maxItems": 100}
_RELATION = {
    "type": "object",
    "properties": {
        "kind": {"enum": ["links_to", "tagged_with"]},
        "target": {"type": "string", "maxLength": 240},
        "source_path": _STRING,
        "line": {"type": "integer", "minimum": 1},
        "evidence": {"type": "string", "maxLength": 160},
    },
    "required": ["kind", "target", "source_path", "line", "evidence"],
    "additionalProperties": False,
}
_NOTE_FIELDS: dict[str, Any] = {
    "vault_id": _STRING,
    "note_id": _STRING,
    "path": _STRING,
    "title": _STRING,
    "modified_at": _TIME,
    "tags": _STRINGS,
    "links": _LINKS,
    "relations": {"type": "array", "items": _RELATION, "maxItems": 100},
    "excerpt": {"type": "string", "maxLength": 800},
}
_NOTE_REQUIRED = [
    "vault_id",
    "note_id",
    "path",
    "title",
    "modified_at",
    "tags",
    "links",
    "relations",
]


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
    display_name="Obsidian (read-only)",
    emits=(
        _event(
            "note_observed",
            "A note found during the initial bounded scan, with its original modification time.",
            _object(_NOTE_FIELDS, _NOTE_REQUIRED),
        ),
        _event(
            "note_created",
            "A new Markdown note appeared in an explicitly selected vault.",
            _object(_NOTE_FIELDS, _NOTE_REQUIRED),
        ),
        _event(
            "note_updated",
            "The content of an existing note changed; note_id remains stable.",
            _object(_NOTE_FIELDS, _NOTE_REQUIRED),
        ),
        _event(
            "note_renamed",
            "A note moved to a new relative path; note_id remains stable.",
            _object({**_NOTE_FIELDS, "old_path": _STRING}, [*_NOTE_REQUIRED, "old_path"]),
        ),
        _event(
            "note_deleted",
            "A previously observed note was absent in two consecutive scans.",
            _object(
                {
                    "vault_id": _STRING,
                    "note_id": _STRING,
                    "path": _STRING,
                    "title": _STRING,
                    "deleted_at": _TIME,
                },
                ["vault_id", "note_id", "path", "title", "deleted_at"],
            ),
        ),
        _event(
            "note_excluded",
            "A previously observed note is now excluded by local privacy or ignore rules.",
            _object(
                {
                    "vault_id": _STRING,
                    "note_id": _STRING,
                    "path": _STRING,
                    "reason": {"enum": ["private", "ignored_or_symlink", "oversized"]},
                },
                ["vault_id", "note_id", "path", "reason"],
            ),
        ),
    ),
)
