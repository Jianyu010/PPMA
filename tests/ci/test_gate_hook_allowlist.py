"""Every workflow on a `ppma-gate` runner is admitted by the runners' job-started hook (#624)."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"
HOOK = ROOT / "tools/ci/gate-job-started"
EXACT = re.compile(r'^"\$repo/\.github/workflows/([\w.-]+\.ya?ml)@refs/heads/main"$')
TAG_TRIGGERS = {"release", "create", "tags", "tags-ignore"}


def _workflows() -> list[Path]:
    return sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])


def _alternatives() -> list[str]:
    """The hook's `case` alternatives, whole (a glob or a loose quote stays visible)."""
    text = HOOK.read_text(encoding="utf-8")
    body = re.search(r"(?s)case \$ref in\n(.*?)\n\s*\*\)", text)
    assert body is not None, "the hook has no case $ref block"
    flat = body.group(1).replace("\\\n", "")
    return [a.strip() for a in re.split(r"\)\s*;;|\|", flat) if a.strip()]


def _allowed() -> set[str]:
    names = set()
    for alt in _alternatives():
        match = EXACT.match(alt)
        assert match, f"hook alternative {alt!r} is not an exact main-only workflow ref"
        names.add(match.group(1))
    return names


def _trigger_keys(path: Path) -> set[str]:
    on = re.search(r"(?ms)^on:\n(.*?)^\S", path.read_text(encoding="utf-8") + "\nx")
    assert on is not None, f"{path.name} has no on: block"
    return set(re.findall(r"(?m)^\s+([\w-]+):", on.group(1)))


def test_every_ppma_gate_workflow_is_allowlisted() -> None:
    on_gate = {
        path.name
        for path in _workflows()
        if re.search(r"(?m)^\s*runs-on:.*ppma-gate", path.read_text(encoding="utf-8"))
    }
    assert on_gate, "no workflow runs on ppma-gate: the check is blind"
    missing = on_gate - _allowed()
    assert not missing, (
        f"{sorted(missing)} run on ppma-gate but tools/ci/gate-job-started refuses them: "
        "add them there (main's code only) and install the hook on hp-laptop (AGENTS.md §11)"
    )


def test_allowlist_is_exact_existing_main_only_workflows_with_no_tag_triggers() -> None:
    """Each entry is one exact workflow at `refs/heads/main`; none can fire at a tag ref."""
    assert _allowed() <= {p.name for p in _workflows()}
    for name in _allowed():
        tagged = _trigger_keys(WORKFLOWS / name) & TAG_TRIGGERS
        assert not tagged, f"{name} has tag triggers {sorted(tagged)}; the hook admits main only"
