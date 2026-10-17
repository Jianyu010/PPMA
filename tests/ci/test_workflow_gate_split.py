"""A PR lists only Gate jobs that run on its events (gate.yml / gate-queue.yml split)."""

from __future__ import annotations

import re
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github/workflows"


def _parts(name: str) -> tuple[set[str], str]:
    """The workflow's trigger names and its `jobs:` section, read as text (no YAML dependency)."""
    source = (WORKFLOWS / name).read_text(encoding="utf-8")
    on = re.search(r"(?ms)^on:\n(.*?)^\S", source)
    assert on is not None, f"{name} has no on: block"
    return set(re.findall(r"(?m)^  (\w+):", on.group(1))), source.split("\njobs:\n", 1)[1]


def test_the_pr_gate_run_has_no_job_that_can_be_skipped() -> None:
    triggers, jobs = _parts("gate.yml")
    assert triggers == {"pull_request_target"}
    assert re.findall(r"(?m)^  (\w+):", jobs) == ["guard"]
    assert not re.search(r"(?m)^    (if|needs):", jobs)


def test_the_queue_never_runs_on_a_pr_event_and_keeps_its_jobs() -> None:
    triggers, jobs = _parts("gate-queue.yml")
    assert triggers == {"workflow_run", "workflow_dispatch", "schedule"}
    assert re.findall(r"(?m)^  (\w+):", jobs) == ["revoke", "auto", "merge"]
    source = (WORKFLOWS / "gate-queue.yml").read_text(encoding="utf-8")
    assert "workflows: [CI, PR hygiene, OpenCode Review, Gate]" in source
    assert "workflow_run.name != 'Gate'" in jobs  # the automatic route ignores the Gate run
    assert "types: [completed]" in source  # a tier-1 run that starts wakes nothing (#500)
    merge = jobs.split("  merge:", 1)[1]
    assert "REQUIRED_CHECKS: check,hygiene" in merge
    assert "CHECKS_TOKEN: ${{ github.token }}" in merge  # the merge token has no Checks access


def test_every_gate_checkout_gives_up_quickly() -> None:
    for name, count in (("gate.yml", 1), ("gate-queue.yml", 3)):
        source = (WORKFLOWS / name).read_text(encoding="utf-8")
        assert source.count("uses: actions/checkout@v7\n        timeout-minutes: 2") == count
