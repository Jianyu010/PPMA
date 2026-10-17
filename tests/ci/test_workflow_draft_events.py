"""Guard the required PR checks across Ready/Draft lifecycle transitions."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
EVENTS = {"opened", "reopened", "synchronize", "ready_for_review", "converted_to_draft"}


def _events(workflow: str, trigger: str) -> set[str]:
    """Read explicit PR event types without YAML 1.1's 'on' boolean ambiguity."""
    source = (ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8")
    pattern = rf"(?m)^  {trigger}:\\s*\\n    types: \\[([^\\]\\n]+)\\]"
    match = re.search(pattern.replace("\\\\", "\\"), source)
    assert match is not None, f"{workflow} needs explicit {trigger} events"
    return {event.strip() for event in match.group(1).split(",")}


@pytest.mark.parametrize("workflow", ["ci.yml", "hygiene.yml"])
def test_required_checks_recheck_ready_to_draft_transition(workflow: str) -> None:
    assert EVENTS <= _events(workflow, "pull_request")


def test_hygiene_still_rechecks_metadata_edits() -> None:
    assert "edited" in _events("hygiene.yml", "pull_request")


def test_draft_jobs_keep_the_same_check_names_and_skip_untrusted_code() -> None:
    ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    hygiene = (ROOT / ".github/workflows/hygiene.yml").read_text(encoding="utf-8")
    assert "  check:\n" in ci
    assert "  hygiene:\n" in hygiene
    assert "pull_request.draft" in ci
    assert "!github.event.pull_request.draft" in hygiene
    assert "branches: [main]" in ci


def test_privileged_gate_handles_draft_conversion() -> None:
    assert "converted_to_draft" in _events("gate.yml", "pull_request_target")
    gate = (ROOT / ".github/workflows/gate.yml").read_text(encoding="utf-8")
    assert "merge-gate" in gate
