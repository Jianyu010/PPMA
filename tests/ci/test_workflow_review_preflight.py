"""No OpenCode model call before the head's static check passed (#805, #1529).

The static half of #805 (#808) made `CI / check` stop at its first failing step. This is the
cross-workflow half: OpenCode Review must not start beside a `check` that already failed, and a
skipped review must never be read as a passed one.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REVIEW = ROOT / ".github/workflows/opencode-review.yml"
GATE = ROOT / ".github/workflows/gate-queue.yml"
GUARD = ROOT / "scripts/ci_review_guard.py"
FETCH = "Fetch main's review preflight (contents API, not git)"
PREFLIGHT = "Review preflight"
REVIEW_STEP = "Review with OpenCode"


def _step(source: str, name: str) -> str:
    header = f"      - name: {name}\n"
    assert source.count(header) == 1, name
    return source.split(header, 1)[1].split("\n      - ", 1)[0]


def test_the_review_starts_only_on_the_preflights_admission() -> None:
    source = REVIEW.read_text(encoding="utf-8")
    review = _step(source, REVIEW_STEP)
    assert "if: steps.preflight.outputs.admit == 'true'" in review
    assert "review-pr" in review


def test_the_fetched_code_is_mains_not_the_prs() -> None:
    fetch = _step(REVIEW.read_text(encoding="utf-8"), FETCH)
    assert "REF: ${{ github.workflow_sha }}" in fetch
    assert "contents/scripts/$f?ref=$REF" in fetch
    assert "for f in ci_review_guard.py ci_gate.py" in fetch
    assert "ref=${{" not in fetch  # no pull-request value decides which code runs


def test_the_preflight_runs_before_the_review_and_after_the_fetch() -> None:
    source = REVIEW.read_text(encoding="utf-8")
    assert (
        source.index(f"      - name: {FETCH}\n")
        < source.index(f"      - name: {PREFLIGHT}\n")
        < source.index(f"      - name: {REVIEW_STEP}\n")
    )
    preflight = _step(source, PREFLIGHT)
    assert "id: preflight" in preflight
    assert "python3 -m scripts.ci_review_guard --pr" in preflight
    assert "continue-on-error:" not in preflight  # it must be able to fail the job
    assert "timeout-minutes:" in preflight


def test_every_event_value_reaches_the_preflight_through_env() -> None:
    preflight = _step(REVIEW.read_text(encoding="utf-8"), PREFLIGHT)
    run = preflight.split("run:", 1)[1]
    assert "${{" not in run
    for value in (
        "PR: ${{ github.event.pull_request.number || inputs.pr }}",
        "EVENT: ${{ github.event_name }}",
        "EVENT_SHA: ${{ github.event.pull_request.head.sha }}",
        "EVENT_BASE: ${{ github.event.pull_request.base.ref }}",
        "REF: ${{ github.ref }}",
        "DEFAULT_BRANCH: ${{ github.event.repository.default_branch }}",
    ):
        assert value in preflight


def test_the_preflight_may_read_the_check_and_the_runs() -> None:
    source = REVIEW.read_text(encoding="utf-8")
    assert "checks: read" in source
    assert "actions: read" in source


def test_the_gate_and_its_required_checks_are_unchanged() -> None:
    gate = GATE.read_text(encoding="utf-8")
    assert "REQUIRED_CHECKS: check,hygiene" in gate
    # A skipped review is not a review: the gate stays pending until one exists (fail closed).
    assert "no OpenCode review of this commit yet" in (ROOT / "scripts/ci_gate.py").read_text(
        encoding="utf-8"
    )


def test_the_residual_limitation_is_documented() -> None:
    guard = GUARD.read_text(encoding="utf-8")
    assert "Residual limitation" in guard
    assert "second guard immediately before each paid batch" in guard
    assert "No model call starts before the preflight admits the head" in REVIEW.read_text(
        encoding="utf-8"
    )
