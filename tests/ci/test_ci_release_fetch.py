"""#1288: the release job's fetched scripts cover every module its commands import."""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
WORKFLOW = ROOT / ".github" / "workflows" / "release-ppma.yml"

INVOKED = re.compile(r"python3? -m scripts\.([A-Za-z_][A-Za-z0-9_]*)")

# Imports that only exist under an annotation guard are not loaded at runtime.
GUARD = "TYPE_CHECKING"


def _imports(tree: ast.AST) -> set[str]:
    """``scripts`` modules an import statement loads while this module is imported."""
    found: set[str] = set()

    def visit(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            return
        if isinstance(node, ast.If) and isinstance(node.test, ast.Name) and node.test.id == GUARD:
            return
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            parts = node.module.split(".")
            if node.module == "scripts":
                found.update(alias.name for alias in node.names)
            elif len(parts) == 2 and parts[0] == "scripts":
                found.add(parts[1])
        elif isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if len(parts) == 2 and parts[0] == "scripts":
                    found.add(parts[1])
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    return found


def _direct(module: str) -> set[str]:
    """Every ``scripts`` module a file imports at import time, including a try/except fallback."""
    tree = ast.parse((SCRIPTS / f"{module}.py").read_text(encoding="utf-8"))
    return {name for name in _imports(tree) if (SCRIPTS / f"{name}.py").is_file()}


def _closure(module: str) -> set[str]:
    """``module`` plus everything it imports transitively inside ``scripts/``."""
    seen: set[str] = set()
    stack = [module]
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        if not (SCRIPTS / f"{current}.py").is_file():
            raise AssertionError(f"{current} is imported but absent from scripts/")
        seen.add(current)
        stack.extend(_direct(current) - seen)
    return seen


def test_the_fetch_list_is_the_import_closure_of_the_commands_the_job_runs() -> None:
    """A command that imports a file the fetch step skipped dies before its first API call."""
    workflow = WORKFLOW.read_text(encoding="utf-8")
    block = workflow.split("for f in ", 1)[1].split("; do", 1)[0]
    fetched = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*\.py", block))
    invoked = set(INVOKED.findall(workflow))
    assert {"ci_release", "ci_connectors", "ci_release_report"} <= invoked
    needed = {f"{name}.py" for module in invoked for name in _closure(module)}
    assert fetched == needed, (
        f"missing {sorted(needed - fetched)}; stale {sorted(fetched - needed)}"
    )


def test_the_evidence_reader_and_the_matrix_it_judges_are_fetched() -> None:
    """The #1288 regression: the release commands import the reader, it imports the matrix."""
    workflow = WORKFLOW.read_text(encoding="utf-8")
    for name in ("ci_release_evidence.py", "ci_release_matrix.py", "ci_capability_probe.py"):
        assert name in workflow
