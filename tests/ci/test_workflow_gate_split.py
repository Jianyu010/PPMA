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
    assert not re.search(r"(?m)^    needs:", jobs)
    # the only `if`: a draft's pushes and edits take no gate runner (#510)
    assert re.findall(r"(?m)^    if:", jobs) == ["    if:"]
    assert "!github.event.pull_request.draft" in jobs
    assert """'["opened","reopened","synchronize","edited"]'""" in jobs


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


def test_gate_jobs_fetch_main_scripts_without_git() -> None:
    # A git checkout on the wiped workspace hung for minutes when github.com stalled (#510).
    for name, jobs in (("gate.yml", 1), ("gate-queue.yml", 3)):
        source = (WORKFLOWS / name).read_text(encoding="utf-8")
        assert "actions/checkout" not in source
        assert source.count("Fetch main's gate scripts (contents API, not git)") == jobs
        # at most 55 s a file (#513 review F2), so the merger's two files fit its 2-minute step
        fetch = "curl -fsSL --connect-timeout 10 --max-time 15 --retry 3 --retry-delay 2 "
        assert source.count(fetch + "--retry-max-time 55") == jobs
        assert "/contents/scripts/$f?ref=$REF" in source
    queue = (WORKFLOWS / "gate-queue.yml").read_text(encoding="utf-8")
    # main's rules, at one commit: gate, merge and relevance modules from one tree.
    assert queue.count("REF: ${{ github.sha }}") == 3
    assert "for f in ci_gate.py ci_merge.py ci_pr_relevance.py; do" in queue
    assert "three requests can take 165 s" in queue
    assert "working-directory: ${{ runner.temp }}/gate" in queue


def test_queue_jobs_start_only_on_runs_that_can_change_a_gate() -> None:
    _, jobs = _parts("gate-queue.yml")
    revoke, rest = jobs.split("  auto:", 1)
    auto, merge = rest.split("  merge:", 1)
    # a draft's skipped tier-1 run does not fail the gate
    conclusion = "github.event.workflow_run.conclusion"
    assert f"""!contains(fromJSON('["success","skipped"]'), {conclusion})""" in revoke
    skipped_review = f"""!contains(fromJSON('["skipped","cancelled"]'), {conclusion})"""
    assert skipped_review in auto
    assert skipped_review in merge
    # a newer auto run for the same head replaces an older one; the merger never cancels
    group = "gate-auto-${{ github.event.workflow_run.head_sha || inputs.pr || 'sweep' }}"
    assert f"group: {group}" in auto
    assert "cancel-in-progress: true" in auto
    assert "group: merge-queue\n      cancel-in-progress: false" in merge
    # the merger wakes on a PR's success or review, a Gate run, or main moving; not on any run
    assert "github.event.workflow_run.name == 'Gate'" in merge
    # a draft's all-skipped Gate run wakes no merger (#513 review F3)
    gate_ran = "workflow_run.name == 'Gate' && github.event.workflow_run.conclusion != 'skipped'"
    assert gate_ran in merge
    main_moved = "workflow_run.name == 'CI' && github.event.workflow_run.event == 'push'"
    assert main_moved in merge


def test_relevance_label_provisioning_preserves_both_embedded_scripts() -> None:
    """Both github-script jobs must have balanced JS blocks (#924 review F6)."""
    source = (WORKFLOWS / "label-lint.yml").read_text(encoding="utf-8")
    jobs = source.split("\njobs:\n", 1)[1]
    lint, sync = jobs.split("\n  sync-relevance-label:\n", 1)
    for job in (lint, sync):
        script = job.split("          script: |\n", 1)[1].rstrip()
        assert script.endswith("}"), "github-script job ended before its closing brace"
        assert script.count("{") == script.count("}"), "unbalanced github-script block"


def test_auto_label_fetch_timeout_covers_three_serial_downloads() -> None:
    source = (WORKFLOWS / "auto-label.yml").read_text(encoding="utf-8")
    fetch = source.split("- name: Fetch main's script and the manifest", 1)[1].split(
        "\n      - name:", 1
    )[0]
    assert "scripts/ci_autolabel.py scripts/ci_issue_links.py LABELING.md" in fetch
    assert "timeout-minutes: 3" in fetch  # 3 x 55 s can exceed the old 2-minute limit
