"""Fail closed on unqualified Bandit suppressions in production packages.

This check uses only the Python standard library and can therefore run on the
dedicated CI machine without new dependency pins. It is not a substitute for
the separately provisioned full Bandit audit.
"""

from __future__ import annotations

import re
import tokenize
from pathlib import Path

PRODUCTION_ROOTS = (
    "src",
    "contracts/src",
    "conformance/src",
    "bridge/src",
    "connectors/eventkit/src",
)
_NOSEC = re.compile(r"\bnosec\b", re.IGNORECASE)
_QUALIFIED = re.compile(r"^\s+B\d{3}\b", re.IGNORECASE)


def scan(root: Path, roots: tuple[str, ...] = PRODUCTION_ROOTS) -> list[str]:
    """Return stable failure reasons, checking only real Python comment tokens."""
    problems: list[str] = []
    for folder in roots:
        base = root / folder
        if not base.is_dir():
            problems.append(f"missing source directory: {folder}")
            continue
        paths = sorted(base.rglob("*.py"))
        if not paths:
            problems.append(f"no Python sources in: {folder}")
            continue
        for path in paths:
            try:
                with tokenize.open(path) as stream:
                    for token in tokenize.generate_tokens(stream.readline):
                        if token.type != tokenize.COMMENT:
                            continue
                        for marker in _NOSEC.finditer(token.string):
                            if not _QUALIFIED.match(token.string[marker.end() :]):
                                label = path.relative_to(root).as_posix()
                                problems.append(
                                    f"{label}:{token.start[0]}: nosec needs explicit B-rule"
                                )
            except (OSError, SyntaxError, UnicodeError, tokenize.TokenError) as exc:
                label = path.relative_to(root).as_posix()
                problems.append(f"{label}: cannot inspect comments ({type(exc).__name__})")
    return problems


def main() -> int:
    """Print suppression violations and return nonzero if any are present."""
    root = Path(__file__).resolve().parents[1]
    errors = scan(root)
    for error in errors:
        print(f"CI_SUPPRESSION_FAILED: {error}")
    if not errors:
        print("CI_SUPPRESSION_PASS: no blanket suppression in production sources")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
