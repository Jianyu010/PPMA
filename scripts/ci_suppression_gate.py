"""Reject blanket Bandit suppressions across PPMA's declared Python workspace.

Bandit searches Python COMMENT tokens for `# nosec` directives. The guard
intentionally follows that parsing boundary: string literals cannot suppress
findings, while an explicit `Bnnn` ID is mandatory for each directive.
"""

from __future__ import annotations

import re
import tokenize
import tomllib
from pathlib import Path

_NOSEC = re.compile(r"#\s*nosec\b", re.IGNORECASE)
_QUALIFIED = re.compile(r"(?::\s*|\s+)B\d{3}\b", re.IGNORECASE)


def production_roots(root: Path) -> tuple[str, ...]:
    """Use uv's workspace membership so adding a new package expands scanning."""
    config = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    members = config["tool"]["uv"]["workspace"]["members"]
    if not isinstance(members, list) or not members:
        raise ValueError("missing uv workspace members")
    roots = {"src"}
    for pattern in members:
        if not isinstance(pattern, str) or not pattern or Path(pattern).is_absolute():
            raise ValueError("invalid uv workspace member")
        # A workspace member is a package directory: a README, a licence or a PDF beside the
        # packages matches the glob without being one, and uv ignores it too (#1981).
        matches = [path for path in sorted(root.glob(pattern)) if path.is_dir()]
        if not matches:
            raise ValueError(f"unmatched uv workspace member: {pattern}")
        for package in matches:
            if not package.resolve().is_relative_to(root.resolve()):
                raise ValueError(f"invalid uv workspace member path: {pattern}")
            roots.add((package / "src").relative_to(root).as_posix())
    return tuple(sorted(roots))


def scan(root: Path, roots: tuple[str, ...] | None = None) -> list[str]:
    """Report unqualified nosec directives and incomplete scanning conditions."""
    if roots is None:
        try:
            roots = production_roots(root)
        except (OSError, KeyError, ValueError, TypeError, tomllib.TOMLDecodeError) as exc:
            return [f"cannot determine production roots: {type(exc).__name__}: {exc}"]
    if not roots:
        return ["no production source roots"]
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
            label = path.relative_to(root).as_posix()
            try:
                with tokenize.open(path) as stream:
                    for token in tokenize.generate_tokens(stream.readline):
                        if token.type != tokenize.COMMENT:
                            continue
                        for marker in _NOSEC.finditer(token.string):
                            if not _QUALIFIED.match(token.string[marker.end() :]):
                                problems.append(
                                    f"{label}:{token.start[0]}: nosec needs explicit B-rule"
                                )
            except (OSError, SyntaxError, UnicodeError, tokenize.TokenError) as exc:
                problems.append(f"{label}: cannot inspect comments ({type(exc).__name__})")
    return problems


def main() -> int:
    """Print suppression problems and fail closed on incomplete evidence."""
    errors = scan(Path(__file__).resolve().parents[1])
    for error in errors:
        print(f"CI_SUPPRESSION_FAILED: {error}")
    if not errors:
        print("CI_SUPPRESSION_PASS: no blanket suppressions in uv workspace sources")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
