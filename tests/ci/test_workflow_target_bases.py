"""A PR whose base is not `main` gets tier 1 only (#1298)."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TARGET = "github.event.pull_request.base.ref == 'main'"


def _source(workflow: str) -> str:
    return (ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8")


def _concurrency_group(source: str) -> str:
    """The workflow's folded ``concurrency.group`` expression, on one line."""
    found = re.search(r"(?ms)^  group: >-\n(.*?)(?=^  \S)", source)
    assert found is not None, "no folded concurrency group"
    return " ".join(found.group(1).split())


def _job_if(source: str, job: str) -> str:
    """One job's folded ``if:`` expression, on one line."""
    block = re.search(rf"(?ms)^  {job}:\n(.*?)(?=^  \S|\Z)", source)
    assert block is not None, f"job {job} not found"
    found = re.search(r"(?ms)^    if: >-\n(.*?)(?=^    \S)", block.group(1))
    assert found is not None, f"job {job} has no folded if"
    return " ".join(found.group(1).split())


def test_the_automatic_review_runs_only_for_main() -> None:
    condition = _job_if(_source("opencode-review.yml"), "review")
    assert TARGET in condition
    # The label and a dispatch stay explicit overrides for any base.
    assert "github.event.label.name == 'opencode-review'" in condition
    assert "github.event_name == 'workflow_dispatch'" in condition


def test_the_gate_runs_only_for_main() -> None:
    assert TARGET in _job_if(_source("gate.yml"), "guard")


def test_a_run_that_reviews_nothing_keeps_its_own_group() -> None:
    # The group applies before the job's `if`: a run the `if` skips must not cancel a review
    # the label asked for (#1298, review F8).
    group = _concurrency_group(_source("opencode-review.yml"))
    assert "format('skip-{0}', github.run_id)" in group
    assert "github.event.pull_request.base.ref != 'main'" in group
    # Every skip in the job's `if`: a draft, another base, an outside contributor.
    assert '"OWNER","MEMBER","COLLABORATOR"' in group
    assert "author_association" in group
