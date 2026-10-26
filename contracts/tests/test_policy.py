from typing import cast

import pytest
from pydantic import ValidationError

from ppma_contracts.manifest import (
    PolicyEntry,
    PolicyOrigin,
    ToolDecl,
    ToolEffect,
    apply_learned_threshold,
    effect_default_threshold,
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


@pytest.mark.parametrize(
    ("effect", "reversible", "expected"),
    [
        (ToolEffect.NONE, True, 0.0),
        (ToolEffect.CREATE, True, 0.6),
        (ToolEffect.UPDATE, True, 0.7),
        (ToolEffect.UPDATE, False, 0.85),
        (ToolEffect.DELETE, False, 0.85),
        (ToolEffect.EXTERNAL, False, 0.85),
        (ToolEffect.SEND, False, 0.85),
    ],
)
def test_a_tool_without_a_threshold_gets_its_effect_default(
    effect: ToolEffect, reversible: bool, expected: float
) -> None:
    # ADR-0045 point 1: creating is cheaper to undo than deleting, so each effect seeds its own
    # threshold; `none` and `send` carry a value but the rule never consults it.
    tool = ToolDecl(
        name="calendar.effect_tool",
        description="x",
        input_schema={},
        effect=effect,
        reversible=reversible,
    )
    assert tool.default_threshold == expected
    assert effect_default_threshold(effect, reversible) == expected
    assert PolicyEntry.from_tool(tool).threshold == expected


def test_a_wire_form_string_still_gets_the_irreversible_default() -> None:
    # A hand-built manifest can hold the raw string; an `is` comparison would have read it as
    # reversible and seeded 0.7 for an irreversible update.
    assert effect_default_threshold(cast("ToolEffect", "update"), False) == 0.85
    assert effect_default_threshold(cast("ToolEffect", "update"), True) == 0.7


def test_an_explicit_threshold_wins_over_the_effect_default() -> None:
    tool = _tool(effect=ToolEffect.DELETE, default_threshold=0.7)
    assert tool.default_threshold == 0.7
    assert PolicyEntry.from_tool(tool).threshold == 0.7


def test_an_unknown_effect_gets_the_send_default() -> None:
    # ADR-0024's fallback is `send`; its default threshold is the strictest routed one, though
    # `should_auto_execute` never lets a send run unasked.
    tool = ToolDecl.model_validate_json(
        '{"name": "calendar.broadcast", "description": "x", "input_schema": {},'
        ' "effect": "broadcast", "reversible": false}'
    )
    assert tool.effect is ToolEffect.SEND
    assert tool.default_threshold == 0.85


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


@pytest.mark.parametrize("effect", ["None", "CREATE", "", None, 3])
def test_a_malformed_effect_still_fails_validation(effect: object) -> None:
    # #1108 review F4: only a well-formed unknown value falls back to `send`; a wrong-case,
    # empty or non-string effect is a producer mistake and fails loudly.
    with pytest.raises(ValidationError):
        ToolDecl.model_validate(
            {
                "name": "calendar.x",
                "description": "x",
                "input_schema": {},
                "effect": effect,
                "reversible": True,
            }
        )


def test_the_rule_is_default_deny_for_effects_it_does_not_route() -> None:
    # #1033 review F2: only create/update/delete/external are threshold-routed; `none` always runs
    # and anything else (today `send`) is always asked, so a later effect starts out asked.
    routed = {ToolEffect.CREATE, ToolEffect.UPDATE, ToolEffect.DELETE, ToolEffect.EXTERNAL}
    for effect in ToolEffect:
        tool = _tool(effect=effect, default_threshold=0.0)
        auto = should_auto_execute(1.0, PolicyEntry.from_tool(tool), tool)
        assert auto is (effect is ToolEffect.NONE or effect in routed), effect
