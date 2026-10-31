"""#2202: the deterministic scenario cases run in PR CI, offline and without a model call."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import yaml  # type: ignore[import-untyped]

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def _ci() -> dict[str, Any]:
    return cast(
        dict[str, Any],
        yaml.safe_load((WORKFLOWS / "scenarios.yml").read_text(encoding="utf-8")),
    )


def _job() -> dict[str, Any]:
    return cast(dict[str, Any], _ci()["jobs"]["scenarios-fake"])


def _steps() -> dict[str, dict[str, Any]]:
    return {step.get("name", ""): step for step in _job()["steps"]}


def test_the_deterministic_cases_run_on_a_pull_request_only() -> None:
    # A push to main and the nightly's `workflow_call` reuse already run `check`, and the cadence
    # fake lanes run on main's own tree: this job is the PR's own evidence.
    # `on:` parses as the boolean `True`, so the mapping's keys are not all strings.
    parsed = cast(dict[Any, Any], _ci())
    assert list(parsed[True]) == ["pull_request"]
    assert set(parsed[True]["pull_request"]["types"]) == {
        "opened",
        "reopened",
        "synchronize",
        "ready_for_review",
        "converted_to_draft",
    }
    assert _job()["runs-on"] == ["self-hosted", "ppma-ci-cn-check"]
    # No git from github.com (#518, #892): the tree is the API tarball.
    assert not [step for step in _job()["steps"] if "checkout" in str(step.get("uses", ""))]


def test_it_is_not_part_of_the_workflow_the_gate_watches() -> None:
    """F1 of #2203: in `ci.yml` a red case would fail the run and revoke `merge-gate`.

    gate-queue's revoke path fails the gate on any watched workflow that ends without success,
    whatever `REQUIRED_CHECKS` says, so the advisory job needs a workflow of its own that the
    `workflow_run` list below does not name.
    """
    queue = yaml.safe_load((WORKFLOWS / "gate-queue.yml").read_text(encoding="utf-8"))
    watched = queue[True]["workflow_run"]["workflows"]
    assert _ci()["name"] not in watched
    # And no gate file names the job: it is not a required check either.
    for name in ("gate.yml", "gate-queue.yml"):
        source = (WORKFLOWS / name).read_text(encoding="utf-8")
        assert "scenarios-fake" not in source


def test_it_executes_every_case_of_the_deterministic_row() -> None:
    execute = _steps()["Execute the deterministic cases"]["run"]
    # The whole set, not only the cases the diff touched: a changed product path can break a case
    # the PR never edited, and the fake row costs no model call.
    assert "--tier biweekly" in execute
    # The receipt names this lane, so a `biweekly` tier on a PR is never read as a release week.
    assert "--lane scenarios.yml/scenarios-fake" in execute
    assert "--agent fake" in execute
    assert "--agent-model fake" in execute
    assert "--backend fake" in execute
    assert "--platform linux" in execute
    # The runner refuses any other cap with the fake backend (§7.2): a call here would be a leak.
    assert "--max-calls 0" in execute


def test_no_provider_credential_or_import_path_reaches_the_run() -> None:
    execute = _steps()["Execute the deterministic cases"]["run"]
    assert "env -u PYTHONPATH -u PYTHONSAFEPATH" in execute
    for key in ("PPMA_LLM_API_KEY", "OPENAI_API_KEY", "PPMA_LLM_BASE_URL", "PPMA_LLM_MODEL"):
        assert f"-u {key}" in execute


def test_the_receipt_names_the_tree_it_executed() -> None:
    # The tarball unpacks the event's merge commit, so that is the SHA a receipt may name — never
    # the PR head, which is not the tree that ran.
    assert _job()["env"]["CANDIDATE_SHA"] == "${{ github.sha }}"


def test_the_receipt_is_published_even_when_a_case_fails() -> None:
    upload = _steps()["Upload the receipt"]
    assert upload["if"] == "${{ always() }}"
    assert upload["continue-on-error"] is True
    assert upload["with"]["path"] == "${{ runner.temp }}/scenarios/scenario-execution.json"
    assert "github.run_id" in upload["with"]["name"]
    assert "github.run_attempt" in upload["with"]["name"]
