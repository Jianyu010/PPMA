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


def test_the_queue_uses_main_for_comment_events_and_keeps_its_jobs() -> None:
    triggers, jobs = _parts("gate-queue.yml")
    assert triggers == {
        "workflow_run",
        "workflow_dispatch",
        "issue_comment",
        "schedule",
    }
    assert re.findall(r"(?m)^  (\w+):", jobs) == ["revoke", "auto", "merge"]
    source = (WORKFLOWS / "gate-queue.yml").read_text(encoding="utf-8")
    assert "workflows: [CI, PR hygiene, OpenCode Review, Gate]" in source
    # Only a posted comment wakes a job; an edit or a deletion runs nothing at all (#2150).
    assert source.count("types: [created]\n") == 1
    assert "edited, deleted" not in source
    assert "workflow_run.name != 'Gate'" in jobs  # the automatic route ignores the Gate run
    assert "types: [completed]" in source  # a tier-1 run that starts wakes nothing (#500)
    assert "github.event.issue.pull_request" in jobs
    assert "inputs.pr || github.event.issue.number" in jobs
    assert "pull_request_review_comment" not in source
    merge = jobs.split("  merge:", 1)[1]
    assert "REQUIRED_CHECKS: check,hygiene" in merge
    assert "CHECKS_TOKEN: ${{ github.token }}" in merge  # the merge token has no Checks access


def test_gate_jobs_fetch_main_scripts_without_git() -> None:
    # A git checkout on the wiped workspace hung for minutes when github.com stalled (#510).
    for name, jobs in (("gate.yml", 1), ("gate-queue.yml", 3)):
        source = (WORKFLOWS / name).read_text(encoding="utf-8")
        assert "actions/checkout" not in source
        assert source.count("Fetch main's gate scripts (contents API, not git)") == jobs
        # At most 55 s a file (#513 review F2); each fetch step covers its serial downloads.
        fetch = "curl -fsSL --connect-timeout 10 --max-time 15 --retry 3 --retry-delay 2 "
        assert source.count(fetch + "--retry-max-time 55") == jobs
        assert "/contents/scripts/$f?ref=$REF" in source
    queue = (WORKFLOWS / "gate-queue.yml").read_text(encoding="utf-8")
    # Trusted main rules, at the commit that supplied this workflow. This must never be
    # github.sha: review-comment events set that to the PR merge commit (#986 review F1).
    assert queue.count("REF: ${{ github.workflow_sha }}") == 3
    assert "REF: ${{ github.sha }}" not in queue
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
    group = (
        "gate-auto-${{ github.event.workflow_run.pull_requests[0].number || "
        "github.event.workflow_run.head_sha || inputs.pr || "
        "github.event.issue.number || 'sweep' }}"
    )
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
    # One end-of-round summary comment wakes both re-evaluation and the merger directly; plain
    # answers and thread resolutions accumulate and wait for the sweep (#2150).
    comment = "github.event_name == 'issue_comment' && github.event.issue.pull_request"
    assert comment in auto
    assert comment in merge
    assert "github.event.comment.user.type != 'Bot'" in auto
    assert "github.event.comment.user.type != 'Bot'" in merge
    merger_mark = "!contains(github.event.comment.body, '<!-- ci-merge:')"
    assert merger_mark in auto
    assert merger_mark in merge
    # The literal is ci_gate.EVALUATE_MARKER; the status instruction names the same marker.
    marker = "contains(github.event.comment.body, '<!-- ppma-gate:evaluate -->')"
    assert marker in auto
    assert marker in merge
    from scripts.ci_gate import EVALUATE_MARKER

    assert EVALUATE_MARKER == "<!-- ppma-gate:evaluate -->"
    assert marker.count(EVALUATE_MARKER) == 1


def test_the_runner_timer_dispatches_just_the_sweep() -> None:
    """hp-laptop's timer dispatches the sweep; GitHub's `schedule` stays the fallback (#943)."""
    _, jobs = _parts("gate-queue.yml")
    source = (WORKFLOWS / "gate-queue.yml").read_text(encoding="utf-8")
    assert "sweep:\n        description:" in source
    assert "default: true" in source  # a manual run with no input sweeps, as the schedule did
    assert "required: false\n        type: number" in source  # a sweep dispatch has no PR
    auto, merge = jobs.split("  auto:", 1)[1].split("  merge:", 1)
    for section in (auto, merge):
        assert "(inputs.sweep || inputs.pr)" in section, (
            "a dispatch with neither input runs nothing"
        )
    assert "SWEEP: ${{ github.event_name == 'schedule' || inputs.sweep }}" in auto
    assert "auto --all" in auto
    assert 'cron: "*/15 * * * *"' in source
    # `-f pr=<n>` names one PR even though the sweep input defaults to true (#943 review F1).
    run = auto.split('if [ -n "$PR" ]', 1)[1]
    assert run.index("auto --pr") < run.index("auto --all") < run.index("auto --sha")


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


def test_merger_owner_token_comment_negative_cases() -> None:
    """A merger notice by a User must not start auto/merge again (PR #986 F5)."""
    _, jobs = _parts("gate-queue.yml")
    auto, merge = jobs.split("  auto:", 1)[1].split("  merge:", 1)
    merger = (Path(__file__).resolve().parents[2] / "scripts/ci_merge.py").read_text(
        encoding="utf-8"
    )
    assert 'CONFLICT_MARK = "<!-- ci-merge:conflict sha={sha} -->"' in merger
    assert 'REFUSED_MARK = "<!-- ci-merge:refused-{action} sha={sha} -->"' in merger
    for section in (auto, merge):
        clause = section.split("github.event_name == 'issue_comment'", 1)[1].split(
            "|| (github.event_name == 'workflow_dispatch'", 1
        )[0]
        assert "github.event.issue.pull_request" in clause
        assert "github.event.comment.user.type != 'Bot'" in clause
        exclusions = re.findall(r"!contains\(github\.event\.comment\.body, '([^']+)'\)", clause)
        assert exclusions == ["<!-- ci-merge:"]
        # One end-of-round summary comment is the only comment that wakes the jobs (#2150).
        required = re.findall(r"(?<!!)contains\(github\.event\.comment\.body, '([^']+)'\)", clause)
        assert required == ["<!-- ppma-gate:evaluate -->"]
        for action, body, author_type, expected in [
            ("created", "F5: addressed by the author", "User", False),
            ("created", "ordinary conversation reply", "User", False),
            ("created", "summary\nF5: fixed\n<!-- ppma-gate:evaluate -->", "User", True),
            ("created", "<!-- ppma-gate:evaluate -->", "User", True),
            # an edit or a deletion is not even a trigger, so the marker cannot wake it (#2150)
            ("edited", "<!-- ppma-gate:evaluate -->", "User", False),
            ("deleted", "<!-- ppma-gate:evaluate -->", "User", False),
            ("created", "<!-- ppma-gate:evaluate -->", "Bot", False),
            (
                "created",
                "conflict\n<!-- ci-merge:conflict sha=abc -->\n<!-- ppma-gate:evaluate -->",
                "User",
                False,
            ),
            ("created", "refused\n<!-- ci-merge:refused-merge sha=abc -->", "User", False),
        ]:
            accepted = (
                action == "created"  # `issue_comment: types: [created]`
                and author_type != "Bot"
                and all(excluded not in body for excluded in exclusions)
                and all(mark in body for mark in required)
            )
            assert accepted is expected, (action, body, author_type)
