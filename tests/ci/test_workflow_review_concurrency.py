"""An unrelated label never cancels a running OpenCode review (#515)."""

from __future__ import annotations

import re
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/opencode-review.yml"


def test_a_label_other_than_opencode_review_has_its_own_concurrency_group() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    block = re.search(r"(?ms)^concurrency:\n(.*?)^\S", source)
    assert block is not None
    group = block.group(1)
    assert "cancel-in-progress: true" in group
    labeled = group.index("github.event.action == 'labeled'")
    assert "github.event.label.name != 'opencode-review'" in group[labeled:]
    assert "github.run_id" in group[labeled:]
    assert labeled < group.index("github.event.pull_request.number")
