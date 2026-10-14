"""PPMA Python architecture boundary checker.

Keep dependency direction stable:
contracts -> core -> bridge -> apps.
The checker intentionally stays lightweight and dependency-free for CI bootstrap.
"""

from __future__ import annotations

import ast
from pathlib import Path
import sys

ROOT = Path("src/ppma")


FORBIDDEN = {
    "core": ("ppma.apps",),
    "contracts": ("ray", "torch", "fastapi", "ppma.runtime"),
}


def layer(path: Path) -> str | None:
    parts = path.parts
    if "ppma" not in parts:
        return None
    index = parts.index("ppma")
    return parts[index + 1] if len(parts) > index + 1 else None


def imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    result: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            result.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            result.append(node.module)
    return result


def main() -> int:
    violations: list[str] = []
    for file in ROOT.rglob("*.py"):
        current = layer(file)
        if current not in FORBIDDEN:
            continue
        for imported in imports(file):
            for forbidden in FORBIDDEN[current]:
                if imported == forbidden or imported.startswith(forbidden + "."):
                    violations.append(f"{file}: {current} imports forbidden {imported}")

    if violations:
        print("ARCHITECTURE_GATE_FAILED")
        print("\n".join(violations))
        return 1

    print("ARCHITECTURE_GATE_PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
