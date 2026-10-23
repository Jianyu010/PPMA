"""Tokens the relevance judgement needs: the review reads Issues (#1095), the gate asks (#1255)."""

from __future__ import annotations

import re
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github/workflows"
WORKFLOW = WORKFLOWS / "opencode-review.yml"


def test_the_review_token_may_read_issues() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    block = re.search(r"(?ms)^permissions:\n(.*?)^\S", source)
    assert block is not None
    granted = dict(re.findall(r"(?m)^\s+([a-z-]+):\s*([a-z]+)", block.group(1)))
    # Without it a private repo answers 403 on /issues/{n}: relevance is never judged.
    assert granted.get("issues") in {"read", "write"}
    assert granted.get("pull-requests") == "write"


def test_the_gate_may_ask_for_a_relevance_re_check() -> None:
    source = (WORKFLOWS / "gate-queue.yml").read_text(encoding="utf-8")
    job = re.search(r"(?ms)^  auto:\n(.*?)^  [a-z]+:\n", source)
    assert job is not None
    block = re.search(r"(?ms)^    permissions:\n(.*?)^    \S", job.group(1))
    assert block is not None
    granted = dict(re.findall(r"(?m)^\s+([a-z-]+):\s*([a-z]+)", block.group(1)))
    # The re-check posts its request comment on the PR first; read-only answers 403 (#1255).
    assert granted.get("issues") == "write"
    assert granted.get("pull-requests") == "write"
    assert granted.get("actions") == "write"
