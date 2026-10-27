"""Workflow-level and job-level `env` may not use the `runner` context (#1293 F1).

GitHub rejects the entire workflow file when a disallowed context appears in `env` at those
levels, and the push produces a run named after the file path with **no job at all**. Setting
`UV_CACHE_DIR: ${{ runner.temp }}/...` on the job (rather than on each step) did exactly that to
the GUI report, so this stays a hard, offline check over every workflow.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def _env_values(value: Any) -> list[str]:
    if not isinstance(value, dict):
        return []
    return [str(item) for item in value.values()]


def test_no_workflow_or_job_env_uses_the_runner_context() -> None:
    offenders: list[str] = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        parsed = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        scopes = {"<workflow>": _env_values(parsed.get("env"))}
        for name, job in (parsed.get("jobs") or {}).items():
            if isinstance(job, dict):
                scopes[name] = _env_values(job.get("env"))
        for name, values in scopes.items():
            if any("${{ runner." in value for value in values):
                offenders.append(f"{path.name}:{name}")
    assert not offenders, (
        "job/workflow-level env cannot use the runner context; put it on the step instead: "
        + json.dumps(offenders)
    )
