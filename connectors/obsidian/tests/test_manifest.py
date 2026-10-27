"""The write-enabled manifest's execution-policy thresholds (ADR-0045)."""

from ppma_contracts.manifest import ToolEffect
from ppma_obsidian.manifest import manifest


def test_writes_are_opt_in_and_seeded_by_effect() -> None:
    """The sensor manifest offers no tools; opt-in writes seed by effect, so the whole-note
    replacement, which cannot be undone, gets the strict 0.85 rather than an explicit 0.5."""
    assert not manifest().tools
    tools = {tool.name: tool for tool in manifest(allow_writes=True).tools}
    create = tools["obsidian.create_note"]
    assert (create.effect, create.default_threshold) == (ToolEffect.CREATE, 0.5)
    update = tools["obsidian.update_note"]
    assert (update.effect, update.reversible, update.default_threshold) == (
        ToolEffect.UPDATE,
        False,
        0.85,
    )
