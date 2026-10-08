from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from ppma_contracts.manifest import (
    AppManifest,
    EventTypeDecl,
    ManifestReceipt,
    ResourceDecl,
    ToolDecl,
    ToolEffect,
)


@pytest.fixture
def calendar_manifest() -> AppManifest:
    return AppManifest(
        app="calendar",
        version="1.0.0",
        display_name="Calendar",
        emits=[
            EventTypeDecl(
                type="calendar.event_added",
                description="A calendar event was added.",
                payload_schema={"type": "object"},
            )
        ],
        tools=[
            ToolDecl(
                name="calendar.add_block",
                description="Add a block to the calendar.",
                input_schema={"type": "object"},
                effect=ToolEffect.create,
                reversible=True,
                default_threshold=0.7,
            ),
            ToolDecl(
                name="calendar.delete_block",
                description="Delete a block from the calendar.",
                input_schema={"type": "object"},
                effect=ToolEffect.delete,
                reversible=False,
                requires_confirmation=True,
            ),
        ],
        resources=[
            ResourceDecl(
                uri_template="calendar://event/{id}",
                name="event",
                description="A single calendar event.",
                mime_type="application/json",
            )
        ],
    )


def test_calendar_manifest_round_trips_through_json(calendar_manifest: AppManifest) -> None:
    assert AppManifest.model_validate_json(calendar_manifest.model_dump_json()) == calendar_manifest


def test_app_in_reserved_namespace_is_rejected() -> None:
    with pytest.raises(ValidationError, match="reserved namespace"):
        AppManifest(app="ppma", version="1.0.0", display_name="PPMA")


def test_foreign_namespace_tool_is_rejected(calendar_manifest: AppManifest) -> None:
    bad = calendar_manifest.model_dump()
    bad["tools"] = [
        {
            "name": "notes.add_block",
            "description": "x",
            "input_schema": {},
            "effect": "create",
            "reversible": True,
        }
    ]
    with pytest.raises(ValidationError, match="outside app namespace"):
        AppManifest.model_validate(bad)


def test_reserved_standard_tool_redeclared_is_rejected(calendar_manifest: AppManifest) -> None:
    bad = calendar_manifest.model_dump()
    bad["tools"] = [
        {
            "name": "ui.notify",
            "description": "x",
            "input_schema": {},
            "effect": "none",
            "reversible": False,
        }
    ]
    with pytest.raises(ValidationError, match="outside app namespace"):
        AppManifest.model_validate(bad)


def test_foreign_namespace_event_is_rejected(calendar_manifest: AppManifest) -> None:
    bad = calendar_manifest.model_dump()
    bad["emits"] = [{"type": "notes.page_saved", "description": "x", "payload_schema": {}}]
    with pytest.raises(ValidationError, match="outside app namespace"):
        AppManifest.model_validate(bad)


def test_duplicate_event_type_is_rejected(calendar_manifest: AppManifest) -> None:
    bad = calendar_manifest.model_dump()
    event = {"type": "calendar.event_added", "description": "x", "payload_schema": {}}
    bad["emits"] = [event, event]
    with pytest.raises(ValidationError, match="duplicate event type"):
        AppManifest.model_validate(bad)


def test_duplicate_tool_name_is_rejected(calendar_manifest: AppManifest) -> None:
    bad = calendar_manifest.model_dump()
    tool = {
        "name": "calendar.add_block",
        "description": "x",
        "input_schema": {},
        "effect": "create",
        "reversible": True,
    }
    bad["tools"] = [tool, tool]
    with pytest.raises(ValidationError, match="duplicate tool"):
        AppManifest.model_validate(bad)


def test_duplicate_resource_uri_is_rejected(calendar_manifest: AppManifest) -> None:
    bad = calendar_manifest.model_dump()
    resource = {"uri_template": "calendar://event/{id}", "name": "event", "description": "x"}
    bad["resources"] = [resource, resource]
    with pytest.raises(ValidationError, match="duplicate resource uri_template"):
        AppManifest.model_validate(bad)


def test_bad_resource_scheme_is_rejected(calendar_manifest: AppManifest) -> None:
    bad = calendar_manifest.model_dump()
    bad["resources"] = [{"uri_template": "notes://event/{id}", "name": "event", "description": "x"}]
    with pytest.raises(ValidationError, match="does not use scheme"):
        AppManifest.model_validate(bad)


def test_effect_none_with_confirmation_is_rejected() -> None:
    with pytest.raises(ValidationError, match="requires_confirmation must be False"):
        ToolDecl(
            name="calendar.read",
            description="x",
            input_schema={},
            effect=ToolEffect.none,
            reversible=False,
            requires_confirmation=True,
        )


def test_effect_none_without_confirmation_is_accepted() -> None:
    tool = ToolDecl(
        name="calendar.read",
        description="x",
        input_schema={},
        effect=ToolEffect.none,
        reversible=False,
    )
    assert tool.effect == ToolEffect.none
    assert tool.requires_confirmation is False


def test_unknown_fields_are_ignored(calendar_manifest: AppManifest) -> None:
    data = calendar_manifest.model_dump()
    data["future_field"] = 1
    parsed = AppManifest.model_validate(data)
    assert not hasattr(parsed, "future_field")


def test_tool_lookup_helper(calendar_manifest: AppManifest) -> None:
    assert calendar_manifest.tool("calendar.add_block") is not None
    assert calendar_manifest.tool("calendar.add_block").name == "calendar.add_block"
    assert calendar_manifest.tool("calendar.nope") is None


def test_manifest_receipt_round_trips_through_json() -> None:
    receipt = ManifestReceipt(
        app="calendar",
        version="1.0.0",
        registered_at=datetime(2026, 10, 9, 8, tzinfo=UTC),
    )
    assert ManifestReceipt.model_validate_json(receipt.model_dump_json()) == receipt
