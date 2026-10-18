"""Every workflow on a `ppma-gate` runner is admitted by the runners' job-started hook (#624)."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"
HOOK = ROOT / "tools/ci/gate-job-started"


def _allowed() -> set[str]:
    text = HOOK.read_text(encoding="utf-8")
    return set(re.findall(r'"\$repo/\.github/workflows/([\w.-]+\.yml)@refs/', text))


def test_every_ppma_gate_workflow_is_allowlisted() -> None:
    on_gate = {
        path.name
        for path in WORKFLOWS.glob("*.yml")
        if re.search(r"(?m)^\s*runs-on:.*ppma-gate", path.read_text(encoding="utf-8"))
    }
    assert on_gate, "no workflow runs on ppma-gate: the check is blind"
    missing = on_gate - _allowed()
    assert not missing, (
        f"{sorted(missing)} run on ppma-gate but tools/ci/gate-job-started refuses them: "
        "add them there (main's code only) and install the hook on hp-laptop (AGENTS.md §11)"
    )


def test_allowlist_names_only_existing_workflows_and_only_main() -> None:
    """These workflows run main's code on non-tag triggers: `refs/heads/main` is the one ref."""
    text = HOOK.read_text(encoding="utf-8")
    assert _allowed() <= {p.name for p in WORKFLOWS.glob("*.yml")}
    assert set(re.findall(r'\.yml@(refs/[^")\s]+)"', text)) == {"refs/heads/main"}
    for name in _allowed():
        source = (WORKFLOWS / name).read_text(encoding="utf-8")
        assert not re.search(r"(?m)^\s+tags:", source), f"{name} triggers on tags"
