"""Offline commands for the PPMA regression scenario reservoir."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from tests.scenarios.runner import run
from tests.scenarios.schema import ValidationProblem, load_reservoir


def main(argv: list[str] | None = None) -> int:
    """Validate the checked-in manifest or print a reviewable Markdown index."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("check", "index", "run"))
    parser.add_argument("--root", type=Path, default=Path(__file__).parent)
    parser.add_argument("--tier", choices=("nightly", "weekly", "biweekly"))
    parser.add_argument("--agent")
    parser.add_argument("--agent-model")
    parser.add_argument("--backend")
    parser.add_argument("--platform")
    parser.add_argument("--max-calls", type=int)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if args.command == "run":
        if (
            not all(
                (
                    args.tier,
                    args.agent,
                    args.agent_model,
                    args.backend,
                    args.platform,
                    args.out,
                )
            )
            or args.max_calls is None
        ):
            parser.error(
                "run requires --tier, --agent, --agent-model, --backend, "
                "--platform, --max-calls and --out"
            )
        return run(
            root=Path(__file__).resolve().parents[2],
            scenario_root=args.root.resolve(),
            tier=args.tier,
            agent=args.agent,
            model=args.agent_model,
            backend=args.backend,
            platform=args.platform,
            max_calls=args.max_calls,
            out=args.out,
            sha=os.environ.get("CANDIDATE_SHA", ""),
        )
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
