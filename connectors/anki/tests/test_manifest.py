"""The Anki manifest declares bounded reading and opt-in, confirmed writing (#1002)."""

from __future__ import annotations

from ppma_anki.manifest import MANIFEST, manifest
from ppma_contracts.flow import Sensitivity
from ppma_contracts.manifest import ToolEffect


def test_reading_is_the_default_and_writing_is_opt_in() -> None:
    read_only = manifest()
    assert read_only.display_name == "Anki (read-only)"
    assert [tool.name for tool in read_only.tools] == ["anki.due_summary"]
    due = read_only.tools[0]
    assert (due.effect, due.requires_confirmation) == (ToolEffect.NONE, False)

    write = manifest(allow_writes=True)
    assert write.display_name == "Anki (writes enabled)"
    tools = {tool.name: tool for tool in write.tools}
    add = tools["anki.add_note"]
    # A note is a durable change to the owner's study material, and Anki asks first.
    assert (add.effect, add.requires_confirmation, add.default_threshold) == (
        ToolEffect.CREATE,
        True,
        0.5,
    )
    assert add.reversible is True


def test_every_declared_type_is_namespaced_under_the_app() -> None:
    for declared in MANIFEST.emits:
        assert declared.type.startswith("anki.")
    for tool in MANIFEST.tools:
        assert tool.name.startswith("anki.")


def test_every_event_is_personal_and_closed() -> None:
    for declared in MANIFEST.emits:
        assert declared.sensitivity is Sensitivity.PERSONAL
        assert declared.payload_schema["additionalProperties"] is False


def test_no_event_carries_a_field_for_card_text() -> None:
    forbidden = {"fields", "front", "back", "text", "content", "answer", "question", "note"}
    for declared in MANIFEST.emits:
        assert not forbidden & set(declared.payload_schema["properties"]), declared.type


def test_the_write_tool_reports_a_verified_receipt_only() -> None:
    add = {tool.name: tool for tool in manifest(allow_writes=True).tools}["anki.add_note"]
    receipt = add.output_schema
    assert receipt is not None
    properties = receipt["properties"]
    assert properties["verified_in_anki"] == {"type": "boolean", "const": True}
    assert set(receipt["required"]) >= {"operation_id", "note_id", "fields_hash"}
