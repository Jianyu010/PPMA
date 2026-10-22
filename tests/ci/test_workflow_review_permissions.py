"""The OpenCode review's token can read the linked Issues its relevance judgement needs (#1095)."""

from __future__ import annotations

import re
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/opencode-review.yml"


def test_the_review_token_may_read_issues() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    block = re.search(r"(?ms)^permissions:\n(.*?)^\S", source)
    assert block is not None
    granted = dict(re.findall(r"(?m)^\s+([a-z-]+):\s*([a-z]+)", block.group(1)))
    # Without it a private repo answers 403 on /issues/{n}: relevance is never judged.
    assert granted.get("issues") in {"read", "write"}
    assert granted.get("pull-requests") == "write"
