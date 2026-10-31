"""Which self-hosted pool runs which job (#1163, ADR-0021 Amendments 11 and 12)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import yaml  # type: ignore[import-untyped]

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
CHECK_POOL = ["self-hosted", "ppma-ci-cn-check"]
HYGIENE_POOL = ["self-hosted", "ppma-ci-cn-hygiene"]
# Only these main-only read reports may use the trusted ppma-gate pool.
# They never join the CN pools that execute PR-controlled code (#1163).
GATE_REPORT_JOBS = {
    "ai-issue-queue.yml": {"candidates"},
    "dashboard.yml": {"collect"},
    "e2e-closure.yml": {"inventory"},
}


def jobs(workflow: str) -> dict[str, dict[str, Any]]:
    parsed = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))
    return cast(dict[str, dict[str, Any]], parsed["jobs"])


def labels(job: dict[str, Any]) -> list[str]:
    runs_on = job.get("runs-on")
    return runs_on if isinstance(runs_on, list) else []


def test_tier_one_stages_have_their_own_pools() -> None:
    assert labels(jobs("ci.yml")["check"]) == CHECK_POOL
    assert labels(jobs("hygiene.yml")["hygiene"]) == HYGIENE_POOL


def test_no_other_job_joins_a_cn_pool() -> None:
    # `scenarios-fake` (#2202) is tier 1's deterministic scenario run: it fetches the same PR tree
    # as `check`, makes no model call, and stays advisory (never a required check). It keeps its
    # own workflow so a failing run cannot revoke the gate that watches `CI`.
    moved = {"ci.yml": {"check"}, "hygiene.yml": {"hygiene"}, "scenarios.yml": {"scenarios-fake"}}
    # Amendment 17 (#1553): the GUI browser lane is the one exception, and
    # `test_the_gui_lane_on_a_cn_pool_stays_main_only_and_read_only` pins its boundary.
    moved["gui-report.yml"] = {"admission", "report"}
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for name, job in jobs(path.name).items():
            if name in moved.get(path.name, set()):
                continue
            joined = [label for label in labels(job) if label.startswith("ppma-ci-cn")]
            assert not joined, f"{path.name}: {name} moved to the CN pools ({joined})"


def test_the_gui_lane_on_a_cn_pool_stays_main_only_and_read_only() -> None:
    """Amendment 17: a pool that runs PR code may carry this lane only on main's own tree."""
    source = (WORKFLOWS / "gui-report.yml").read_text(encoding="utf-8")
    parsed = yaml.safe_load(source)
    assert all(value == "read" for value in parsed["permissions"].values())
    assert "pull_request" not in parsed[True]
    assert "actions/checkout" not in source
    assert "PPMA_LLM_API_KEY" not in source
    gui = jobs("gui-report.yml")
    for name in ("admission", "report"):
        assert labels(gui[name]) == CHECK_POOL
    # Only `main` reaches the browser: the admission job refuses every other ref, and the
    # evidence job cannot run without it.
    assert "refs/heads/main" in gui["admission"]["steps"][0]["run"]
    assert gui["report"]["needs"] == ["admission"]
    # The exact tree comes from the API by SHA, never from an event ref.
    assert "tarball/$GITHUB_SHA" in json.dumps(gui["report"])


def test_trusted_gate_reports_stay_bounded_read_only_and_main_only() -> None:
    for workflow, names in GATE_REPORT_JOBS.items():
        source = (WORKFLOWS / workflow).read_text(encoding="utf-8")
        parsed = yaml.safe_load(source)
        assert all(value == "read" for value in parsed["permissions"].values()), workflow
        assert "pull_request" not in parsed[True], workflow
        assert "pull_request_target" not in parsed[True], workflow
        assert "actions/checkout" not in source, workflow
        assert set(jobs(workflow)) == names, workflow
        for name in names:
            job = jobs(workflow)[name]
            assert labels(job) == ["self-hosted", "ppma-gate"], (workflow, name)
            assert "github.ref == 'refs/heads/main'" in job["if"], workflow
            assert 0 < job["timeout-minutes"] <= 20, workflow


def test_the_nightly_check_reuses_tier_one() -> None:
    check = jobs("nightly.yml")["check"]
    assert check["uses"] == "./.github/workflows/ci.yml"
    # A called workflow cannot pick its caller's runner: the label comes from ci.yml.
    assert "runs-on" not in check


def test_the_model_pools_are_unchanged() -> None:
    # runs-on is an expression here (SOAK_RUNNER), so it is not a label list to compare.
    assert labels(jobs("nightly.yml")["soak"]) == []
    assert '"self-hosted","ppma-gate"' in (WORKFLOWS / "nightly.yml").read_text(encoding="utf-8")
    assert "runs-on: [self-hosted, ppma-ci]" in (WORKFLOWS / "perf-xdist-ab.yml").read_text(
        encoding="utf-8"
    )
    assert "runs-on: [self-hosted, opencode-review]" in (
        WORKFLOWS / "opencode-review.yml"
    ).read_text(encoding="utf-8")
    assert "runs-on: [self-hosted, ppma-gate]" in (WORKFLOWS / "gate.yml").read_text(
        encoding="utf-8"
    )
