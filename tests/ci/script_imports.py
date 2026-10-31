"""The sibling ``scripts`` modules a script loads at import time (#2168).

A workflow that fetches main's scripts through the contents API must fetch this closure, or its
entry point fails with ``ImportError: cannot import name …`` before it does anything: the tag job
fetched six files while ``ci_release`` had grown a third module, and every night broke.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _exists(module: str) -> bool:
    return (SCRIPTS / f"{module}.py").is_file()


def script_closure(module: str, seen: set[str] | None = None) -> set[str]:
    """``module`` and every sibling ``scripts`` module it imports at load time, transitively."""
    seen = set() if seen is None else seen
    if module in seen:
        return seen
    seen.add(module)
    tree = ast.parse((SCRIPTS / f"{module}.py").read_text(encoding="utf-8"))
    for node in load_time(tree):
        if isinstance(node, ast.ImportFrom) and not node.level and node.module:
            parts = node.module.split(".")
            if parts[0] != "scripts":
                continue
            # `from scripts import a, b` names modules; `from scripts.x import y` names x.
            imported = [alias.name for alias in node.names] if len(parts) == 1 else [parts[1]]
            for name in imported:
                if name != "*" and _exists(name):
                    script_closure(name, seen)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if len(parts) == 2 and parts[0] == "scripts" and _exists(parts[1]):
                    script_closure(parts[1], seen)
    return seen


def load_time(node: ast.AST) -> Iterator[ast.AST]:
    """What a module evaluates on import: blocks yes, function and class bodies no."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        yield child
        yield from load_time(child)
