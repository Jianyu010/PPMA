"""Every workflow that fetches main's scripts fetches what those scripts import (#2168).

A job fetches main's code through the contents API, one file per `curl`, and runs an entry point
from it. A module the entry point imports at load time but the list omits fails the job with
``ImportError`` before it starts, which is how the Nightly's `tag` job broke when `ci_release`
grew ``ci_release_evidence``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.ci import script_imports
from tests.ci.script_imports import script_closure

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def fetch_lists() -> list[tuple[str, set[str]]]:
    """Each shell download list in a workflow, as module names, with its workflow."""
    lists = []
    for workflow in sorted((*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml"))):
        text = workflow.read_text(encoding="utf-8")
        for match in re.finditer(r"for \w+ in ([^;]+); do", text):
            entries = match.group(1).replace("\\", " ").split()
            listed = {Path(entry).stem for entry in entries if entry.endswith(".py")}
            if listed:
                lists.append((workflow.name, listed))
    return lists


def test_every_fetch_list_covers_the_imports_of_what_it_downloads() -> None:
    lists = fetch_lists()
    assert lists, "no fetch list matched: the workflows changed shape"
    for workflow, listed in lists:
        needed = set().union(*(script_closure(name) for name in listed))
        assert needed <= listed, (
            f"{workflow} fetches {sorted(listed)} but the scripts import "
            f"{sorted(needed - listed)}: fetch them too"
        )


def test_nightly_e2e_fetch_loops_are_not_skipped() -> None:
    nightly = [listed for workflow, listed in fetch_lists() if workflow == "nightly.yml"]
    assert {"ci_api", "ci_e2e_closure", "ci_e2e_nightly"} in nightly
    assert {"ci_live_app_e2e", "ci_obsidian_e2e_probe"} in nightly


def test_class_body_import_is_in_load_time_closure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "entry.py").write_text(
        "class Config:\n    from scripts import helper\n", encoding="utf-8"
    )
    (tmp_path / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
    monkeypatch.setattr(script_imports, "SCRIPTS", tmp_path)
    assert script_closure("entry") == {"entry", "helper"}
