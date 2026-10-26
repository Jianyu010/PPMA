"""What the code connector's manifest says about its events."""

from ppma_code.manifest import MANIFEST


def test_no_code_event_responds_to_ppma() -> None:
    """Git and GitHub activity is the user's, other people's or bots', never a reply to PPMA, so
    PPMA never asks whether it can place it (ADR-0032 Amendment 3, PPMA#1278)."""
    assert MANIFEST.emits
    assert not any(decl.responds_to_ppma for decl in MANIFEST.emits)
