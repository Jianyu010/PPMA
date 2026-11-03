"""What the code connector's manifest says about its events and execution policy."""

from ppma_code.manifest import MANIFEST
from ppma_contracts.manifest import ToolEffect

EXTERNAL = {
    "code.ready_for_review": 0.85,
    "code.draft_review_comment": 0.5,
    "code.discard_draft_review": 0.7,
    "code.claim_issue": 0.8,
    "code.release_claim": 0.5,
    "code.open_issue": 0.85,
}
"""ADR-0045 re-check: this connector's external writes keep their own numbers, each below the
0.85 effect default, so they still ask until PPMA has earned them on that tool."""


def test_no_code_event_responds_to_ppma() -> None:
    """Git and GitHub activity is the user's, other people's or bots', never a reply to PPMA, so
    PPMA never asks whether it can place it (ADR-0032 Amendment 3, PPMA#1278)."""
    assert MANIFEST.emits
    assert not any(decl.responds_to_ppma for decl in MANIFEST.emits)


def test_external_writes_keep_their_own_thresholds() -> None:
    """Each external tool's number stays what the connector chose for it."""
    assert {
        tool.name: tool.default_threshold
        for tool in MANIFEST.tools
        if tool.effect is ToolEffect.EXTERNAL
    } == EXTERNAL


def test_reads_are_free() -> None:
    reads = [tool for tool in MANIFEST.tools if tool.effect is ToolEffect.NONE]
    assert reads
    assert all(tool.default_threshold == 0.0 for tool in reads)
