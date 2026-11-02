"""Every scenario lane names itself, and the runner accepts the name it is given (#2215)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

from tests.scenarios.runner import LANE

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
# The lanes that run the reservoir. A new lane is added here as well as in its workflow, so the
# list cannot drift into "some lane forgot to say who it was".
EXPECTED = {
    "nightly.yml/scenarios-live",
    "nightly.yml/secondary-run",
    "cadence-evidence.yml/weekly",
    "cadence-evidence.yml/weekly_fake",
    "gui-report.yml/report",
    "scenarios.yml/scenarios-fake",
}


def _commands(source: str) -> Iterator[str]:
    """Each `python -m tests.scenarios run` step, joined across its backslash continuations."""
    lines = source.splitlines()
    for start, line in enumerate(lines):
        if "python -m tests.scenarios run" not in line or line.lstrip().startswith("#"):
            continue
        if "--help" in line:
            continue  # a capability probe, not a selection
        command = [line]
        while command[-1].rstrip().endswith("\\") and start + len(command) < len(lines):
            command.append(lines[start + len(command)])
        yield "\n".join(command)


def _lanes(source: str) -> set[str]:
    """Every `--lane` value a workflow passes to the runner.

    Scanned file-wide because a lane may be assembled into an argument array well above the
    `python -m tests.scenarios run` step, as `nightly.yml`'s `scenarios-live` job does.
    """
    return set(re.findall(r"--lane\s+([A-Za-z0-9_./-]+)", source))


def test_every_workflow_scenario_run_names_its_lane() -> None:
    found: set[str] = set()
    for path in sorted(WORKFLOWS.glob("*.yml")):
        found |= _lanes(path.read_text(encoding="utf-8"))
    assert found == EXPECTED


def test_the_runner_accepts_every_lane_the_workflows_name() -> None:
    # A value the runner's own identity check refuses would stop the lane before any case runs.
    for lane in EXPECTED:
        assert LANE.fullmatch(lane), lane


def test_every_scenario_invocation_has_its_own_lane() -> None:
    for path in sorted(WORKFLOWS.glob("*.yml")):
        source = path.read_text(encoding="utf-8")
        invocations = list(_commands(source))
        lanes = _lanes(source)
        assert len(lanes) >= len(invocations), f"{path.name}: {len(invocations)} runs, {lanes}"
