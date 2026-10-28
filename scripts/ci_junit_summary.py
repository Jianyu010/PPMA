"""Export bounded pytest JUnit counts as a GitHub job output (#1837).

This is advisory evidence, not a new required gate. Missing or invalid XML
emits no output; it must not turn a passing `make check` red or invent zeros.
"""

from __future__ import annotations

import json
import os
import sys
from importlib import import_module
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]


def summary(path: Path) -> dict[str, int] | None:
    """Reuse the board's JUnit interpretation and export counts, not case text."""
    if not path.is_file():
        return None
    if str(ROOT / "dashboard") not in sys.path:
        sys.path.insert(0, str(ROOT / "dashboard"))
    try:
        # The dashboard is a vendored runtime tree, not a mypy import root.
        # Load its canonical JUnit parser only when evidence is present.
        parsed = import_module("gsb.reports").junit(path.read_text(encoding="utf-8"))
    except (ImportError, OSError, UnicodeError, ValueError, TypeError, ET.ParseError):
        return None
    if not parsed:
        return None
    fields = ("tests", "passed", "failed", "skipped", "flaky")
    result = {key: parsed.get(key) for key in fields}
    if any(type(value) is not int or value < 0 for value in result.values()):
        return None
    if result["tests"] != sum(result[key] for key in fields if key != "tests"):
        return None
    return result


def main() -> int:
    """Never fail a check because diagnostic evidence is absent or unwriteable."""
    path = os.environ.get("PYTEST_JUNIT_XML")
    output = os.environ.get("GITHUB_OUTPUT")
    if path and output:
        try:
            counts = summary(Path(path))
            if counts is not None:
                with Path(output).open("a", encoding="utf-8") as stream:
                    stream.write("json=" + json.dumps(counts, separators=(",", ":")) + "\n")
        except (OSError, ValueError, TypeError):
            # A missing source, malformed report or refused output is not a
            # substitute for pytest's own exit status (already preserved).
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
