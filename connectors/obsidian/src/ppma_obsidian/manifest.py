"""The Obsidian app's knowledge-change events and opt-in write tools.

Writes are absent by default and appear only when the owner starts the connector with
``--allow-writes``. Every event is labelled personal; excerpts are absent unless the owner
explicitly enables them, and no event contains a whole note or a vault dump.
"""

from collections.abc import Sequence
from typing import Any

from ppma_contracts.flow import Sensitivity
from ppma_contracts.manifest import AppManifest, EventTypeDecl, ToolDecl, ToolEffect

APP = "obsidian"
VERSION = "0.2.0"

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
    "vault_label": _STRING,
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
_WRITE_CONTENT = {
    "type": "string",
    "maxLength": 800_000,
    "description": "Complete UTF-8 Markdown content; update_note replaces the whole note.",
}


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
                    "vault_label": _STRING,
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
                    "vault_label": _STRING,
                    "note_id": _STRING,
                    "path": _STRING,
                    "reason": {"enum": ["private", "ignored_or_symlink", "oversized"]},
                },
                ["vault_id", "note_id", "path", "reason"],
            ),
        ),
    ),
)

_WRITE_RESULT_FIELDS = {
    "vault_id": _STRING,
    "vault_label": _STRING,
    "path": _STRING,
    "content_hash": _STRING,
    "verified_on_disk": {"type": "boolean", "const": True},
}

Vaults = Sequence[tuple[str, str]]
"""The selected vaults as ``(vault_id, label)`` pairs, in selection order."""


def _vault_field(vaults: Vaults) -> dict[str, Any]:
    """The ``vault_id`` argument: the selected vaults by id, so the model never guesses (#1691)."""
    field: dict[str, Any] = {
        "type": "string",
        "description": "The vault_id of a selected vault (see the tool description); its label "
        "is accepted too. May be omitted when exactly one vault is selected.",
    }
    if vaults:
        field["enum"] = [vault_id for vault_id, _ in vaults]
    return field


def _vaults_text(vaults: Vaults) -> str:
    """Name the selected vaults in a tool description: the one thing the model cannot sense."""
    if not vaults:
        return " No vault is selected yet."
    named = ", ".join(f"{label!r} = {vault_id}" for vault_id, label in vaults)
    if len(vaults) == 1:
        return f" The selected vault is {named}; vault_id may be omitted."
    return f" Selected vaults (label = vault_id): {named}."


def _write_tools(vaults: Vaults) -> tuple[ToolDecl, ...]:
    """The create and update tools, naming the vaults they may write into (#1691)."""
    vault_required = [] if len(vaults) == 1 else ["vault_id"]
    return (
        ToolDecl(
            name="obsidian.create_note",
            description=(
                "Create one Markdown note in an existing directory of an explicitly selected "
                "vault." + _vaults_text(vaults)
            ),
            input_schema=_object(
                {
                    "vault_id": _vault_field(vaults),
                    "path": {
                        "type": "string",
                        "description": (
                            "Vault-relative .md path; traversal and hidden paths are refused."
                        ),
                    },
                    "content": _WRITE_CONTENT,
                },
                [*vault_required, "path", "content"],
            ),
            output_schema=_object(
                _WRITE_RESULT_FIELDS,
                ["vault_id", "vault_label", "path", "content_hash", "verified_on_disk"],
            ),
            effect=ToolEffect.CREATE,
            reversible=True,
            default_threshold=0.5,
        ),
        ToolDecl(
            name="obsidian.update_note",
            description=(
                "Replace the complete Markdown content of an observed note, only if it has not "
                "changed since the connector last read it." + _vaults_text(vaults)
            ),
            input_schema=_object(
                {"vault_id": _vault_field(vaults), "note_id": _STRING, "content": _WRITE_CONTENT},
                [*vault_required, "note_id", "content"],
            ),
            output_schema=_object(
                {**_WRITE_RESULT_FIELDS, "note_id": _STRING},
                ["vault_id", "vault_label", "path", "content_hash", "verified_on_disk", "note_id"],
            ),
            effect=ToolEffect.UPDATE,
            # Nothing retains the replaced body, so a whole-note update cannot be undone (#1521 F9).
            # ADR-0045: an irreversible update is seeded 0.85, above the cold-start ceiling, so the
            # default it inherits is the strict one; this tool states no threshold of its own.
            reversible=False,
        ),
    )


_WRITE_TOOLS = _write_tools(())


def manifest(*, allow_writes: bool = False, vaults: Vaults = ()) -> AppManifest:
    """Return the default sensor manifest or the explicitly write-enabled variant.

    With writes, ``vaults`` names the selected vaults in the write tools: the Commander senses
    only what the connector reports, and a vault id it was never told cannot be issued (#1691).
    """
    if not allow_writes:
        return MANIFEST
    return MANIFEST.model_copy(
        update={
            "display_name": "Obsidian (writes enabled)",
            "version": VERSION,
            "tools": _write_tools(vaults),
        }
    )
