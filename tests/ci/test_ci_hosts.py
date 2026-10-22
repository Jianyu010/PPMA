"""Which self-hosted pool runs which job (#1163, ADR-0021 Amendments 11 and 12)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import yaml  # type: ignore[import-untyped]

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
CHECK_POOL = ["self-hosted", "ppma-ci-cn-check"]
HYGIENE_POOL = ["self-hosted", "ppma-ci-cn-hygiene"]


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
    moved = {"ci.yml": {"check"}, "hygiene.yml": {"hygiene"}}
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for name, job in jobs(path.name).items():
            if name in moved.get(path.name, set()):
                continue
            joined = [label for label in labels(job) if label.startswith("ppma-ci-cn")]
            assert not joined, f"{path.name}: {name} moved to the CN pools ({joined})"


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
