"""A PR whose base is not the default branch gets tier 1 only (#1298)."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TARGET = "github.event.pull_request.base.ref == github.event.repository.default_branch"


def _source(workflow: str) -> str:
    return (ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8")


def _job_if(source: str, job: str) -> str:
    """One job's folded ``if:`` expression, on one line."""
    block = re.search(rf"(?ms)^  {job}:\n(.*?)(?=^  \S|\Z)", source)
    assert block is not None, f"job {job} not found"
    found = re.search(r"(?ms)^    if: >-\n(.*?)(?=^    \S)", block.group(1))
    assert found is not None, f"job {job} has no folded if"
    return " ".join(found.group(1).split())


def test_the_automatic_review_runs_only_for_the_default_branch() -> None:
    condition = _job_if(_source("opencode-review.yml"), "review")
    assert TARGET in condition
    # The label and a dispatch stay explicit overrides for any base.
    assert "github.event.label.name == 'opencode-review'" in condition
    assert "github.event_name == 'workflow_dispatch'" in condition


def test_the_gate_runs_only_for_the_default_branch() -> None:
    assert TARGET in _job_if(_source("gate.yml"), "guard")
