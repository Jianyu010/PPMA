"""Isolated child for an explicitly reviewed scenario entrypoint.

The parent accepts only a narrow, redacted assertion receipt. Stdout/stderr
from the entrypoint never enter Actions artifacts.
"""

from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path
from typing import Any


def main() -> int:
    if len(sys.argv) != 3:
        return 2
    request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    entrypoint = request["entrypoint"]
    path, _, selector = entrypoint.partition("::")
    root = Path(__file__).resolve().parents[2]
    source = (root / path).resolve()
    if (
        not source.is_relative_to(root)
        or not source.is_file()
        or not path.endswith(".py")
        or not selector
    ):
        return 2
    namespace: Any = runpy.run_path(str(source), run_name="__ppma_scenario__")
    parts = selector.split("::")
    target = namespace[parts[0]]
    for part in parts[1:]:
        target = getattr(target, part)
    if not callable(target):
        return 2
    receipt = target(request["case"], request["context"])
    # The parent validates types, lengths, hard predicates and cost ceiling.
    # Never serialize arbitrary objects, exceptions or model transcripts.
    if not isinstance(receipt, dict):
        return 2
    Path(sys.argv[2]).write_text(json.dumps(receipt), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
