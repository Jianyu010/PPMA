"""Unit tests for the message and manifest builders (docs/contract.md §3, §5)."""

from ppma_conformance.builders import (
    CONFORMANCE_APP,
    TOUCH_TOOL,
    conformance_manifest,
    make_command,
    make_event,
    manifest_for,
    new_space,
)
from ppma_contracts.envelope import Kind
from ppma_contracts.manifest import AppManifest, ToolEffect


def test_new_space_is_fresh_and_prefixed() -> None:
    a = new_space()
    b = new_space()
    assert a != b
    assert a.startswith("conf-")
    assert a == a.lower()


def test_make_event_is_valid() -> None:
    event = make_event("conf-x", "conformance.touch")
    assert event.kind is Kind.EVENT
    assert event.source.app == CONFORMANCE_APP
    assert event.space == "conf-x"
    assert event.type == "conformance.touch"
    assert event.confidence is None


def test_make_event_carries_correlation_id() -> None:
    event = make_event("conf-x", "conformance.touch", correlation_id="imp-1")
    assert event.correlation_id == "imp-1"
    assert make_event("conf-x", "conformance.touch").correlation_id is None


def test_make_command_is_valid() -> None:
    command = make_command("conf-x", "conformance.touch", target="conformance")
    assert command.kind is Kind.COMMAND
    assert command.target == "conformance"
    assert command.confidence is not None
    assert 0.0 <= command.confidence <= 1.0
    assert command.rationale is not None
    assert command.rationale != ""
    assert command.decision_id is not None
    assert command.expires_at is not None
    assert command.expires_at > command.occurred_at


def test_conformance_manifest_declares_touch() -> None:
    manifest = conformance_manifest()
    assert manifest.app == CONFORMANCE_APP
    tool = manifest.tool(TOUCH_TOOL)
    assert tool is not None
    assert tool.default_threshold == 0.5
    assert tool.effect is ToolEffect.UPDATE


def test_manifest_for_round_trips() -> None:
    manifest = manifest_for("notes")
    assert AppManifest.model_validate_json(manifest.model_dump_json()) == manifest
