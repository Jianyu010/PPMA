"""The conformance manifest relies on the execution-policy default (ADR-0045, contract §6).

The manifest the suite ships omits ``default_threshold``, so every conformance app seeds the
effect default and the auto/ask boundary sits where docs/contract.md §6 says it does. The full
table by effect lives in ``contracts/tests/test_policy.py``.
"""

from ppma_conformance.builders import TOUCH_TOOL, conformance_manifest
from ppma_contracts.manifest import PolicyEntry, should_auto_execute


def test_the_shipped_tool_seeds_the_reversible_update_default() -> None:
    tool = conformance_manifest().tool(TOUCH_TOOL)
    assert tool is not None
    entry = PolicyEntry.from_tool(tool)
    assert (entry.threshold, entry.origin.value) == (0.7, "default")
    assert should_auto_execute(0.7, entry, tool) is True
    assert should_auto_execute(0.69, entry, tool) is False
