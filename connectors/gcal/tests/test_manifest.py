"""The Google Calendar manifest thresholds, re-checked against ADR-0045's effect defaults."""

from ppma_gcal.models import manifest


def test_the_thresholds_are_the_connectors_own_numbers() -> None:
    """ADR-0045: an explicit manifest default wins; this connector keeps 0.5 for its writes."""
    assert {
        tool.name: (tool.effect.value, tool.default_threshold) for tool in manifest().tools
    } == {"gcal.add_block": ("create", 0.5), "gcal.move_block": ("update", 0.5)}
