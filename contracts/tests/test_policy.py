from enum import StrEnum

import pytest
from pydantic import BaseModel, ValidationError

from ppma_contracts.manifest import (
    PolicyEntry,
    PolicyOrigin,
    ToolDecl,
    ToolEffect,
    apply_learned_threshold,
    should_auto_execute,
)


def _tool(
    effect: ToolEffect = ToolEffect.CREATE,
    requires_confirmation: bool = False,
    default_threshold: float = 0.8,
) -> ToolDecl:
    return ToolDecl(
        name="calendar.add_block",
        description="x",
        input_schema={},
        effect=effect,
        reversible=True,
        requires_confirmation=requires_confirmation,
        default_threshold=default_threshold,
    )


def test_from_tool_seeds_threshold_and_default_origin() -> None:
    tool = _tool(default_threshold=0.7)
    entry = PolicyEntry.from_tool(tool)
    assert entry.tool == "calendar.add_block"
    assert entry.threshold == 0.7
    assert entry.origin == PolicyOrigin.DEFAULT


def test_auto_executes_at_or_above_threshold() -> None:
    tool = _tool(default_threshold=0.8)
    entry = PolicyEntry.from_tool(tool)
    assert should_auto_execute(0.8, entry, tool) is True
    assert should_auto_execute(1.0, entry, tool) is True


def test_asks_below_threshold() -> None:
    tool = _tool(default_threshold=0.8)
    entry = PolicyEntry.from_tool(tool)
    assert should_auto_execute(0.79, entry, tool) is False


def test_always_ask_forces_ask() -> None:
    tool = _tool(default_threshold=0.0)
    entry = PolicyEntry.from_tool(tool).model_copy(update={"always_ask": True})
    assert should_auto_execute(1.0, entry, tool) is False


def test_requires_confirmation_forces_ask_even_at_confidence_one() -> None:
    tool = _tool(requires_confirmation=True, default_threshold=0.0)
    entry = PolicyEntry.from_tool(tool)
    assert should_auto_execute(1.0, entry, tool) is False


def test_effect_none_auto_executes_even_with_always_ask() -> None:
    tool = _tool(effect=ToolEffect.NONE)
    entry = PolicyEntry.from_tool(tool).model_copy(update={"always_ask": True})
    assert should_auto_execute(0.0, entry, tool) is True


def test_apply_learned_threshold_updates_values_and_origin() -> None:
    tool = _tool(default_threshold=0.8)
    entry = PolicyEntry.from_tool(tool)
    updated = apply_learned_threshold(entry, threshold=0.6, always_ask=False)
    assert updated.threshold == 0.6
    assert updated.always_ask is False
    assert updated.origin == PolicyOrigin.LEARNED
    assert updated.pinned is False
    assert entry.threshold == 0.8


def test_apply_learned_threshold_leaves_pinned_entry_unchanged() -> None:
    tool = _tool(default_threshold=0.8)
    entry = PolicyEntry.from_tool(tool).model_copy(
        update={"pinned": True, "origin": PolicyOrigin.USER}
    )
    updated = apply_learned_threshold(entry, threshold=0.1, always_ask=True)
    assert updated is entry
    assert updated.threshold == 0.8
    assert updated.origin == PolicyOrigin.USER


def test_send_always_asks_whatever_the_confidence_or_threshold() -> None:
    # #1033: a message in the user's name (mail, chat) is never auto-executed, even when the tool
    # forgot requires_confirmation and its entry sits at threshold 0.
    tool = _tool(effect=ToolEffect.SEND, default_threshold=0.0)
    entry = PolicyEntry.from_tool(tool)
    assert should_auto_execute(1.0, entry, tool) is False


def test_a_learned_threshold_cannot_make_a_send_auto() -> None:
    tool = _tool(effect=ToolEffect.SEND, default_threshold=0.9)
    learned = apply_learned_threshold(PolicyEntry.from_tool(tool), threshold=0.0, always_ask=False)
    assert learned.origin == PolicyOrigin.LEARNED
    assert should_auto_execute(1.0, learned, tool) is False


def test_a_user_pinned_entry_cannot_make_a_send_auto() -> None:
    tool = _tool(effect=ToolEffect.SEND)
    entry = PolicyEntry(
        tool=tool.name, threshold=0.0, always_ask=False, pinned=True, origin=PolicyOrigin.USER
    )
    assert should_auto_execute(1.0, entry, tool) is False


def test_external_stays_threshold_routed() -> None:
    # `external` (an upstream write such as a private draft) is not a send: confidence decides.
    tool = _tool(effect=ToolEffect.EXTERNAL, default_threshold=0.5)
    entry = PolicyEntry.from_tool(tool)
    assert should_auto_execute(0.9, entry, tool) is True
    assert should_auto_execute(0.4, entry, tool) is False


def test_an_unknown_effect_reads_as_send_and_is_always_asked() -> None:
    # ADR-0024: an effect this reader does not know falls back to `send`, the strictest effect.
    tool = ToolDecl.model_validate_json(
        '{"name": "calendar.broadcast", "description": "x", "input_schema": {},'
        ' "effect": "broadcast", "reversible": false, "default_threshold": 0.0}'
    )
    assert tool.effect is ToolEffect.SEND
    assert should_auto_execute(1.0, PolicyEntry.from_tool(tool), tool) is False


def test_a_reader_from_before_send_refuses_it_rather_than_reading_it_as_external() -> None:
    # contracts 0.6.0 knew no `send` and had no fallback: it rejects the tool, so an older SDK can
    # never route a send down the threshold path that `external` takes.
    class OldEffect(StrEnum):
        NONE = "none"
        CREATE = "create"
        UPDATE = "update"
        DELETE = "delete"
        EXTERNAL = "external"

    class OldTool(BaseModel):
        effect: OldEffect

    with pytest.raises(ValidationError):
        OldTool.model_validate({"effect": "send"})


def test_the_rule_is_default_deny_for_effects_it_does_not_route() -> None:
    # #1033 review F2: only create/update/delete/external are threshold-routed; `none` always runs
    # and anything else (today `send`) is always asked, so a later effect starts out asked.
    routed = {ToolEffect.CREATE, ToolEffect.UPDATE, ToolEffect.DELETE, ToolEffect.EXTERNAL}
    for effect in ToolEffect:
        tool = _tool(effect=effect, default_threshold=0.0)
        auto = should_auto_execute(1.0, PolicyEntry.from_tool(tool), tool)
        assert auto is (effect is ToolEffect.NONE or effect in routed), effect
