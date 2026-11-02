"""The operator's cache-trial lane: who may spend, and what it never does (#1959 scope 3).

`scripts/ci_cache_trial.py` is tested offline in `test_ci_cache_trial.py`; this file pins the
workflow around it, because that is where a dispatch could otherwise spend model calls without
the script's own gates: the lane must be dispatch-only, main-only, operator-gated, and it must
never put the gateway's key into the workflow file.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "cache-trial.yml"


def _parsed() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return loaded


def _job() -> dict[str, Any]:
    jobs: dict[str, Any] = _parsed()["jobs"]
    return next(iter(jobs.values()))


def test_the_lane_never_runs_itself() -> None:
    triggers = next(value for key, value in _parsed().items() if str(key) in ("on", "True"))
    assert list(triggers) == ["workflow_dispatch"]


def test_only_a_trusted_operator_can_spend_its_calls() -> None:
    first = _job()["steps"][0]
    assert first["env"]["ACTOR"] == "${{ github.actor }}"
    assert "Jianyu010|lh913137941)" in first["run"]
    assert "exit 1" in first["run"]
    # main only: the tree and the gateway a dispatch reaches are main's.
    assert "github.ref == 'refs/heads/main'" in _job()["if"]


def test_the_run_is_the_scripts_own_gates_not_the_workflows() -> None:
    run = next(step for step in _job()["steps"] if step.get("name") == "Run the trial")
    # The literal and the ceiling reach the script as its own arguments; the workflow never
    # decides that a run is authorized itself.
    assert '--authorize "$AUTHORIZE"' in run["run"]
    assert '--max-calls "$MAX_CALLS"' in run["run"]
    assert "--out" in run["run"]
    assert run["env"]["AUTHORIZE"] == "${{ inputs.authorize }}"
    assert run["env"]["MAX_CALLS"] == "${{ inputs.max_calls }}"


def test_a_plan_dispatch_spends_nothing() -> None:
    run = next(step for step in _job()["steps"] if step.get("name") == "Run the trial")
    assert run["env"]["PLAN"] == "${{ inputs.plan }}"
    assert "--plan" in run["run"]
    triggers = next(value for key, value in _parsed().items() if str(key) in ("on", "True"))
    assert triggers["workflow_dispatch"]["inputs"]["plan"]["type"] == "boolean"


def test_the_lane_never_carries_the_gateway_key() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "secrets." not in source
    run = next(step for step in _job()["steps"] if step.get("name") == "Run the trial")
    # The runner's own key is copied into the variable the script reads, never printed.
    assert 'PPMA_CACHE_TRIAL_KEY="${PPMA_LLM_API_KEY:-}"' in run["run"]
    assert "echo" not in run["run"].split("PPMA_CACHE_TRIAL_KEY", 1)[1].splitlines()[0]


def test_the_lane_fetches_the_tree_without_git() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "uses: actions/checkout" not in source
    assert "/tarball/$GITHUB_SHA" in source
    # The install follows the runners' swappable lock flag (#1284).
    assert "uv sync ${PPMA_UV_LOCK:---locked}" in source


def test_the_fallback_runner_is_the_soaks_documented_one() -> None:
    """The gateway and the key are on the gate runner; an unset variable must land there (#2258 F1)."""
    nightly = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / ".github" / "workflows" / "nightly.yml").read_text(
            encoding="utf-8"
        )
    )
    soak = nightly["jobs"]["soak"]["runs-on"]
    assert _job()["runs-on"] == soak


def test_the_report_is_published_even_when_the_run_fails() -> None:
    upload = _job()["steps"][-1]
    assert "upload-artifact" in upload["uses"]
    assert upload["if"] == "${{ always() }}"
    assert upload["continue-on-error"] is True
    assert upload["with"]["if-no-files-found"] == "warn"
