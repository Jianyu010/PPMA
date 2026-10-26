"""Offline commands for the PPMA regression scenario reservoir."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from tests.scenarios.schema import ValidationProblem, load_reservoir


def main(argv: list[str] | None = None) -> int:
    """Validate the checked-in manifest or print a reviewable Markdown index."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("check", "index"))
    parser.add_argument("--root", type=Path, default=Path(__file__).parent)
    args = parser.parse_args(argv)
    try:
        entries = load_reservoir(args.root)
    except ValidationProblem as exc:
        print(f"scenario reservoir: {exc}", file=sys.stderr)
        return 1
    if args.command == "check":
        count = sum(len(cases) for _, cases in entries)
        print(f"scenario reservoir: {len(entries)} scenarios, {count} cases valid")
    else:
        print("# PPMA regression reservoir (generated from main's scenario tree)\n")
        print(
            "The repository is canonical. Documented cases are not executed or considered PASS.\n"
        )
        columns = (
            "Scenario",
            "Family",
            "Case",
            "Cadence",
            "Implementation",
            "Platforms",
            "Backends",
            "Case hash",
        )
        print("| " + " | ".join(columns) + " |")
        print("| --- | --- | --- | --- | --- | --- | --- | --- |")
        for scenario, cases in entries:
            for case, digest in cases:
                fields = (
                    scenario.id,
                    scenario.family,
                    case.id,
                    case.tier,
                    case.implementation,
                    ", ".join(case.platforms),
                    ", ".join(case.backends),
                    f"`{digest[:16]}`",
                )
                print("| " + " | ".join(fields) + " |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
