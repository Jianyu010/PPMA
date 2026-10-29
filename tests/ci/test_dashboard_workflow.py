"""PPMA's board stays private: local-only collection, read-only workflow, no Pages (#1299)."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/dashboard.yml"
CONFIG = ROOT / "dashboard/board-config.ppma.json"


def workflow_names() -> set[str]:
    names: set[str] = set()
    for path in (ROOT / ".github/workflows").glob("*.yml"):
        match = re.search(r"(?m)^name:\s*(.+?)\s*$", path.read_text(encoding="utf-8"))
        if match:
            names.add(match.group(1))
    return names


def test_the_board_watches_this_repository_only() -> None:
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    assert config["deployments"] == {
        "Jianyu010/PPMA": {
            "environment": "local",
            "label": "PPMA",
            "repository": "Jianyu010/PPMA",
        }
    }
    patterns = [pattern for lane in config["workflows"].values() for pattern in lane]
    names = workflow_names()
    for pattern in patterns:
        assert any(re.search(pattern, name) for name in names), f"{pattern} matches no workflow"


WEEKLY_WORKFLOWS = (
    "Weekly proof (read-only)",
    "Weekly checkpoint (create-only)",
    "Weekly manual rollback (attested)",
    "Cadence evidence (report-only)",
)


def test_the_weekly_lane_pin_keeps_every_weekly_workflow() -> None:
    """A configured lane kind replaces the collector's defaults instead of extending them (#2015).

    Pinning one extra name is what draws `Cadence evidence`; forgetting the default `weekly` word
    in the same key would take the three `Weekly*` workflows off the calendar at the same time, so
    both halves are asserted here rather than left to the collector's merge order.
    """
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    weekly = config["workflows"]["weekly"]
    assert any(re.search("weekly", pattern, re.I) for pattern in weekly), (
        "the pin must repeat the default word it replaces"
    )
    names = workflow_names()
    drawn = {name for name in names if any(re.search(p, name, re.I) for p in weekly)}
    for name in WEEKLY_WORKFLOWS:
        assert name in names, f"{name} is no longer a workflow name"
        assert name in drawn, f"{name} would fall out of the weekly lane"


def test_the_workflow_collects_with_read_only_permissions() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    block = re.search(r"(?ms)^permissions:\n(.*?)^\S", source)
    assert block is not None
    granted = dict(re.findall(r"(?m)^\s+([a-z-]+):\s*([a-z]+)", block.group(1)))
    # Nothing may write: the board is private and has no publication target.
    assert set(granted.values()) == {"read"}
    # checks/statuses are read so PR cards can show CI state and merge-gate contexts.
    assert set(granted) == {
        "contents",
        "actions",
        "issues",
        "pull-requests",
        "checks",
        "statuses",
    }

    assert "workflow_dispatch:" in source
    assert "runs-on: [self-hosted, ppma-gate]" in source
    assert "runs-on: [self-hosted, ppma-ci-cn-hygiene]" not in source
    assert "actions/checkout" not in source
    assert "REF: ${{ github.workflow_sha }}" in source
    assert "tarball/$REF" in source
    assert "--location-trusted --proto-redir =https" in source
    assert "--max-time 120 --retry 2" in source
    assert "--no-same-owner --no-same-permissions" in source
    assert 'GSB_ALLOW_PRIVATE: "1"' in source
    assert "upload-artifact@v4" in source
    assert "github.ref == 'refs/heads/main'" in source
    # No publish path: the upstream publisher would refuse a private target anyway.
    assert "--publish-repo" not in source
    assert "deploy-pages" not in source
    assert "pages: write" not in source
    assert "contents: write" not in source
    # Incremental history needs that publisher to keep .sync/ between runs, so the
    # workflow neither asks for it nor caches a checkpoint it would never write.
    assert "--incremental" not in source
    assert "actions/cache" not in source
    assert "dashboard/.sync" not in source


def test_the_vendored_tree_is_kept_out_of_the_gate_linters() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r"(?m)^extend-exclude = \[(.*?)\]$", pyproject)
    assert match is not None
    assert '"dashboard"' in match.group(1)
