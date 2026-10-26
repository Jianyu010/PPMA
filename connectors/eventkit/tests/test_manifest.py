"""The connector's manifest thresholds, re-checked against ADR-0045's effect defaults."""

from ppma_contracts.manifest import ToolEffect
from ppma_eventkit.manifest import APP, MANIFEST

EXPECTED = {
    "add_block": (ToolEffect.CREATE, 0.5),
    "move_block": (ToolEffect.UPDATE, 0.5),
    "remove_block": (ToolEffect.DELETE, 0.7),
    "add_reminder": (ToolEffect.CREATE, 0.5),
    "complete_reminder": (ToolEffect.UPDATE, 0.5),
    "remove_reminder": (ToolEffect.DELETE, 0.7),
    "find_free_time": (ToolEffect.NONE, 0.0),
}


def test_the_thresholds_are_the_connectors_own_numbers() -> None:
    """ADR-0045: an explicit manifest default wins and these lower numbers stay the connector's
    own (create and update 0.5, delete 0.7, reads 0.0)."""
    assert {
        tool.name.removeprefix(f"{APP}."): (tool.effect, tool.default_threshold)
        for tool in MANIFEST.tools
    } == EXPECTED
