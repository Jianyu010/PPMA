"""Keep the browser a locked, opt-in test group, never a PPMA dependency (#1293)."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
_PIN = "playwright==1.57.0"


def _project() -> dict[str, Any]:
    return tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def test_playwright_is_not_a_runtime_or_dev_dependency() -> None:
    """`make check` and the nightly install neither the browser nor its download."""
    project = _project()
    runtime = " ".join(project["project"].get("dependencies") or []).lower()
    graphs = project["dependency-groups"]
    assert "playwright" not in runtime
    assert "playwright" not in " ".join(graphs["dev"]).lower()
    assert _PIN in graphs["gui"]
    assert {name for name in graphs if "playwright" in " ".join(graphs[name]).lower()} == {"gui"}


def test_lock_resolves_playwright_only_inside_the_gui_group() -> None:
    """A group that is not in `uv.lock` would install silently differently in CI."""
    lock = tomllib.loads((_ROOT / "uv.lock").read_text(encoding="utf-8"))
    ppma = next(package for package in lock["package"] if package["name"] == "ppma")
    requires_dev = ppma["metadata"]["requires-dev"]
    assert requires_dev["gui"] == [{"name": "playwright", "specifier": "==1.57.0"}]
    assert "playwright" not in " ".join(str(requires_dev["dev"])).lower()
    assert "playwright" not in " ".join(str(ppma["metadata"]["requires-dist"])).lower()
    versions = {
        package["version"] for package in lock["package"] if package["name"] == "playwright"
    }
    assert versions == {"1.57.0"}


def test_gui_report_workflow_opts_into_the_group() -> None:
    """The manual workflow must install the locked group, not an unpinned overlay."""
    workflow = (_ROOT / ".github" / "workflows" / "gui-report.yml").read_text(encoding="utf-8")
    assert "uv sync ${PPMA_UV_LOCK:---locked} --group gui" in workflow
    assert "uv run ${PPMA_UV_LOCK:---locked} --group gui" in workflow
    assert "--with playwright" not in workflow
    # The validator does not import a browser and runs in the plain locked environment.
    assert "uv run ${PPMA_UV_LOCK:---locked} python scripts/ci/validate_gui_report.py" in workflow


def test_gui_driver_imports_playwright_lazily() -> None:
    """Module import must not require the group; only a run does."""
    source = (_ROOT / "tests" / "scenarios" / "gui_browser.py").read_text(encoding="utf-8")
    top_level = [
        line for line in source.splitlines() if re.match(r"\s*(?:from|import)\s+playwright\b", line)
    ]
    assert top_level == []
    assert 'import_module("playwright.sync_api")' in source


def test_gui_report_workflow_covers_both_seeded_cases_without_promotion() -> None:
    """The manual gate must not accidentally validate one case twice."""
    workflow = (_ROOT / ".github" / "workflows" / "gui-report.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in workflow
    assert "schedule:" not in workflow
    assert "pull_request:" not in workflow
    assert workflow.count("for case in web-request-box settings-controls; do") == 2
    assert '--case "tests/scenarios/gui-controls/cases/$case/case.yaml"' in workflow
    assert '--out ".ppma/gui-results/$case"' in workflow
    assert '".ppma/gui-results/$case/report.json"' in workflow
    assert '"tests/scenarios/gui-controls/cases/$case/case.yaml"' in workflow
    assert "path: .ppma/gui-results/" in workflow
    assert "if-no-files-found: error" in workflow


def test_manual_gui_report_exercises_the_canonical_fake_scenario_runner() -> None:
    """The trusted manual job must exercise executable cases as well as driver reports."""
    workflow = (_ROOT / ".github" / "workflows" / "gui-report.yml").read_text(encoding="utf-8")
    assert "Execute canonical fake GUI scenario cases (report-only)" in workflow
    # Chromium is installed before the worker swaps HOME to a private directory.
    # One pool-wide directory for the six runners on the one host, written to `$GITHUB_ENV` so the
    # install, the case steps and the canonical run all read the same absolute path, which the HOME
    # swap cannot move (#1921).
    assert "PLAYWRIGHT_BROWSERS_PATH: ${{ runner.tool_cache }}" not in workflow
    assert "PLAYWRIGHT_BROWSERS_PATH: ${{ runner.temp }}" not in workflow
    assert 'echo "PLAYWRIGHT_BROWSERS_PATH=$browsers" >> "$GITHUB_ENV"' in workflow
    assert "CANDIDATE_SHA: ${{ github.sha }}" in workflow
    assert "python -m tests.scenarios run" in workflow
    assert "--tier weekly --lane gui-report.yml/report" in workflow
    assert "--backend fake --agent fake --agent-model fake" in workflow
    assert (
        "--platform linux --max-calls 0 --gui --out .ppma/gui-results/scenario-runner" in workflow
    )
    assert "python -m tests.scenarios.gui_evidence" in workflow
    verifier = (_ROOT / "tests/scenarios/gui_evidence.py").read_text(encoding="utf-8")
    assert 'report.get("observed_calls_used") != 0' in verifier
    assert '("gui-controls", "web-request-box")' in verifier
    assert '("gui-controls", "settings-controls")' in verifier
    assert "GUI_SCENARIO_OBSERVED_ONLY" in verifier
    assert "workflow_dispatch:" in workflow
    assert "schedule:" not in workflow
