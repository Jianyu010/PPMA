"""Work in progress takes no runner job and no review tokens (#1217)."""

from __future__ import annotations

import re
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github/workflows"


def _on_block(source: str) -> str:
    block = re.search(r"(?ms)^on:\n(.*?)^\S", source)
    assert block is not None
    return block.group(1)


def test_opencode_review_has_no_push_trigger() -> None:
    on = _on_block((WORKFLOWS / "opencode-review.yml").read_text(encoding="utf-8"))
    assert not re.search(r"(?m)^  push:", on)
    assert "ready_for_review" in on


def test_opencode_review_skips_drafts() -> None:
    source = (WORKFLOWS / "opencode-review.yml").read_text(encoding="utf-8")
    assert "!github.event.pull_request.draft" in source


def test_pr_status_runs_on_a_draft_only_for_its_conversion() -> None:
    source = (WORKFLOWS / "pr-status.yml").read_text(encoding="utf-8")
    job = re.search(r"(?ms)^  status:\n(.*?)^    runs-on:", source)
    assert job is not None
    cond = job.group(1)
    assert "!github.event.pull_request.draft" in cond
    assert "github.event.action == 'converted_to_draft'" in cond
    assert "github.event.workflow_run.conclusion != 'skipped'" in cond
    # Only a PR's run has labels to set (#1229).
    assert 'fromJSON(\'["pull_request","pull_request_target"]\')' in cond
    assert "github.event.workflow_run.event" in cond
    assert "ready_for_review" in _on_block(source)


def test_pr_status_settles_an_empty_body_read_before_labelling() -> None:
    source = (WORKFLOWS / "pr-status.yml").read_text(encoding="utf-8")
    # A read in a write's in-flight window can return an empty body (#2316);
    # the script must back off and re-read before pr/no-issue or the mirrored
    # labels are computed. There is no event-payload fallback: a cached body
    # can be staler than an empty read, so labelling from one could mask a
    # body edit (#2316 round 2).
    assert "body read empty" in source
    assert "event payload body" not in source
    assert source.index("body read empty") < source.index("want('pr/no-issue'")
    # Every re-fetch of `pr` is settled again, including the mergeability poll
    # that runs between the two calls (#2316 F3).
    assert source.count("await settleBody()") == 2
