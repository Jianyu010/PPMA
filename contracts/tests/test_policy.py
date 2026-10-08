from ppma_contracts.manifest import (
    PolicyEntry,
    PolicyOrigin,
    ToolDecl,
    ToolEffect,
    apply_learned_threshold,
    should_auto_execute,
)


def _tool(
    effect: ToolEffect = ToolEffect.create,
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
    assert entry.origin == PolicyOrigin.default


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
    tool = _tool(effect=ToolEffect.none)
    entry = PolicyEntry.from_tool(tool).model_copy(update={"always_ask": True})
    assert should_auto_execute(0.0, entry, tool) is True


def test_apply_learned_threshold_updates_values_and_origin() -> None:
    tool = _tool(default_threshold=0.8)
    entry = PolicyEntry.from_tool(tool)
    updated = apply_learned_threshold(entry, threshold=0.6, always_ask=False)
    assert updated.threshold == 0.6
    assert updated.always_ask is False
    assert updated.origin == PolicyOrigin.learned
    assert updated.pinned is False
    assert entry.threshold == 0.8


def test_apply_learned_threshold_leaves_pinned_entry_unchanged() -> None:
    tool = _tool(default_threshold=0.8)
    entry = PolicyEntry.from_tool(tool).model_copy(
        update={"pinned": True, "origin": PolicyOrigin.user}
    )
    updated = apply_learned_threshold(entry, threshold=0.1, always_ask=True)
    assert updated is entry
    assert updated.threshold == 0.8
    assert updated.origin == PolicyOrigin.user
