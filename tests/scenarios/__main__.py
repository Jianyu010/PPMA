"""Offline commands for the PPMA regression scenario reservoir."""

from __future__ import annotations

import argparse
import contextlib
import os
import signal
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tests.scenarios.distill import distill, write_draft
from tests.scenarios.manual import load_manual_cases
from tests.scenarios.runner import run
from tests.scenarios.schema import (
    ValidationProblem,
    load_coverage,
    load_impact,
    load_reservoir,
)


def _install_cancel_handlers() -> Callable[[], bool]:
    """Stop starting attempts when the job or the operator cancels this run (#1286).

    The run keeps writing its redacted receipt instead of dying mid-attempt: the first
    SIGTERM/SIGINT asks it to finish the current attempt and stop, and a second one hands the
    signal back to the default action so a hung run can still be killed from outside.
    """
    state = {"cancelled": False}

    def handler(signum: int, _frame: Any) -> None:
        if state["cancelled"]:
            signal.signal(signum, signal.SIG_DFL)
            os.kill(os.getpid(), signum)
            return
        state["cancelled"] = True

    for name in ("SIGTERM", "SIGINT"):
        signum = getattr(signal, name, None)
        if signum is None:
            continue
        # A worker thread or an odd platform without these signals keeps the run going;
        # the runner then simply has no cancellation channel, which is what it had before.
        with contextlib.suppress(ValueError, OSError):
            signal.signal(signum, handler)
    return lambda: state["cancelled"]


def main(argv: list[str] | None = None) -> int:
    """Validate the checked-in manifest or print a reviewable Markdown index."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("check", "index", "run", "distill"))
    parser.add_argument("--root", type=Path, default=Path(__file__).parent)
    parser.add_argument("--tier", choices=("nightly", "weekly", "biweekly"))
    parser.add_argument("--agent")
    parser.add_argument("--agent-model")
    parser.add_argument("--backend")
    parser.add_argument("--platform")
    parser.add_argument("--max-calls", type=int)
    parser.add_argument(
        "--gui",
        action="store_true",
        help="allow `ui: web` cases; needs the opt-in gui group and a browser",
    )
    parser.add_argument(
        "--verify-runner",
        action="store_true",
        help="refuse to run unless the session probe confirms --platform (#1286)",
    )
    parser.add_argument(
        "--require-active",
        action="store_true",
        help="require all coverage cases to be active without probation (#2039)",
    )
    parser.add_argument(
        "--impact",
        action="store_true",
        help="nightly only: run the impact-selected core plus a shadow sample (#2095)",
    )
    parser.add_argument(
        "--changed-paths-file",
        type=Path,
        help="repository-relative paths changed since --last-green-sha, one per line",
    )
    parser.add_argument("--last-green-sha", help="the last fully green Nightly's SHA")
    parser.add_argument(
        "--lane",
        help="who selected this run, `<workflow>/<job>` (e.g. nightly.yml/scenarios-live); "
        "omitted for a local run (#2215)",
    )
    parser.add_argument(
        "--environment-digest",
        help="canonical digest of current environment (#2098)",
    )
    parser.add_argument(
        "--environment-drift",
        action="store_true",
        help="mark env_sensitive cases NOT_COMPARABLE on environment drift (#2098)",
    )
    parser.add_argument("--out", type=Path)
    parser.add_argument(
        "recording", type=Path, nargs="?", help="export zip of a recorded manual run (distill)"
    )
    parser.add_argument("--scenario", help="scenario ID the distilled case belongs to")
    parser.add_argument("--case-id", help="ID of the case.yaml draft to write")
    parser.add_argument("--synthetic", action="store_true", help="the recording holds made-up data")
    parser.add_argument("--title", help="override the draft's derived title")
    args = parser.parse_args(argv)
    if args.command == "distill":
        if not all((args.recording, args.scenario, args.case_id, args.out)) or not args.synthetic:
            parser.error(
                "distill requires <recording>, --scenario, --case-id, --synthetic and --out"
            )
        try:
            draft = distill(
                args.recording,
                case_id=args.case_id,
                scenario=args.scenario,
                synthetic=True,
                title=args.title,
            )
            write_draft(draft, args.out)
        except ValidationProblem as exc:
            print(f"scenario distill: {exc}", file=sys.stderr)
            return 1
        print(f"scenario distill: wrote a probation draft to {args.out}")
        return 0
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
        changed: list[str] = []
        if args.changed_paths_file is not None:
            try:
                changed = [
                    line.strip()
                    for line in args.changed_paths_file.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ]
            except OSError as exc:
                print(f"scenario run: changed paths unreadable: {exc}", file=sys.stderr)
                return 2
        cancelled = _install_cancel_handlers()
        code = run(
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
            gui=args.gui,
            verify_runner=args.verify_runner,
            cancelled=cancelled,
            impact=args.impact,
            changed_paths=changed,
            last_green_sha=args.last_green_sha,
            lane=args.lane,
            environment_digest=args.environment_digest,
            environment_drift=args.environment_drift,
        )
        # A signal that lands after the runner's last poll (during its final fsync, say) is
        # still a stop request: the caller must never read a cancelled run as a success.
        return 2 if cancelled() else code
    try:
        entries = load_reservoir(args.root)
        manuals = load_manual_cases(args.root)
    except ValidationProblem as exc:
        print(f"scenario reservoir: {exc}", file=sys.stderr)
        return 1
    if args.command == "check":
        try:
            impact, digest = load_impact(args.root.resolve(), entries)
        except ValidationProblem as exc:
            print(f"scenario impact: {exc}", file=sys.stderr)
            return 1
        try:
            coverage, cov_digest = load_coverage(
                args.root.resolve(), entries, require_active=args.require_active
            )
        except ValidationProblem as exc:
            print(f"scenario coverage: {exc}", file=sys.stderr)
            return 1
        count = sum(len(cases) for _, cases in entries)
        print(
            f"scenario reservoir: {len(entries)} scenarios, {count} cases and "
            f"{len(manuals)} manual checklists valid"
        )
        print(
            f"scenario impact: {len(impact.entries)} entries cover every scenario "
            f"(sha256 {digest[:16]})"
        )
        print(
            f"scenario coverage: {len(coverage.capabilities)} required capabilities valid "
            f"(sha256 {cov_digest[:16]})"
        )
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
        for scenario, manual, digest in manuals:
            manual_fields = (
                scenario.id,
                scenario.family,
                manual.id,
                "manual",
                f"manual ({manual.estimate_minutes} min)",
                ", ".join(manual.platforms),
                ", ".join(manual.backends),
                f"`{digest[:16]}`",
            )
            print("| " + " | ".join(manual_fields) + " |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
