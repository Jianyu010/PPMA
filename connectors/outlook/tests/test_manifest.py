"""What the connector tells PPMA it can do: the #411 manifest, mirroring eventkit's (#402)."""

from ppma_contracts.flow import Sensitivity
from ppma_contracts.manifest import ToolEffect
from ppma_outlook.manifest import APP, EVENT_FIELDS, MANIFEST, REMINDER_FIELDS

TOOLS = {
    "add_block": (ToolEffect.CREATE, 0.5, True),
    "move_block": (ToolEffect.UPDATE, 0.5, True),
    "remove_block": (ToolEffect.DELETE, 0.7, False),
    "add_reminder": (ToolEffect.CREATE, 0.5, True),
    "complete_reminder": (ToolEffect.UPDATE, 0.5, True),
    "remove_reminder": (ToolEffect.DELETE, 0.7, False),
    "find_free_time": (ToolEffect.NONE, 0.0, True),
}


def test_the_app_is_outlook_and_the_tools_are_the_issues_set() -> None:
    assert APP == "outlook"
    assert {tool.name.removeprefix("outlook.") for tool in MANIFEST.tools} == set(TOOLS)


def test_the_thresholds_follow_the_issue() -> None:
    """Create and move run at 0.5, deletes need 0.7 (ADR-0006); reads run at 0.0."""
    for tool in MANIFEST.tools:
        effect, threshold, reversible = TOOLS[tool.name.removeprefix("outlook.")]
        assert tool.effect is effect, tool.name
        assert tool.default_threshold == threshold, tool.name
        assert tool.reversible is reversible, tool.name


def test_the_events_are_eventkits_shape_on_the_outlook_app() -> None:
    assert [event.type for event in MANIFEST.emits] == [
        "outlook.event_added",
        "outlook.event_changed",
        "outlook.event_removed",
        "outlook.reminder_added",
        "outlook.reminder_changed",
        "outlook.reminder_completed",
        "outlook.reminder_removed",
    ]
    assert set(EVENT_FIELDS) == {
        "id",
        "title",
        "start",
        "end",
        "all_day",
        "calendar",
        "location",
        "ppma",
    }
    assert set(REMINDER_FIELDS) == {"id", "title", "list", "due", "completed", "ppma"}


def test_every_event_is_labelled_personal_for_the_flow_policy() -> None:
    assert {event.sensitivity for event in MANIFEST.emits} == {Sensitivity.PERSONAL}


def test_no_tool_acts_outward() -> None:
    assert all(tool.effect is not ToolEffect.EXTERNAL for tool in MANIFEST.tools)
