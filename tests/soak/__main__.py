"""``python -m tests.soak``: one soak night (``make soak``; #330, #442).

Builds the default-path app in process (SQLite in a temporary data directory) on the chosen
agent (default ``claude-code``) with recording on, plays the scenario, writes the JSON report and
compares it with the previous night of the same agent and model.
The exit code is 0 when every check passed, 1 when one failed; metric breaches never change it.
``--max-calls`` caps the night's live model calls: past it asks are refused, the driver skips the
phases still to come, and the ``call_cap`` check fails the night.

It runs nightly on hp-laptop (``nightly.yml``'s ``soak`` job, ADR-0021 Amendment 3 point 3; on
since 2026-10-17, repository variable ``SOAK_NIGHTLY=true``), and by hand during development;
never in PR CI.
The night's answers are recorded (``--inference record``), so they can be read later; a replay
of a whole night no longer matches, since the default path's ids and times are fresh on every run
(ADR-0031).
"""

import argparse
import asyncio
import logging
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ppma.bootstrap import build
from ppma.bootstrap.wiring import AGENTS
from ppma.hyper_agent.ports.ask import DEFAULT_ASK_SECONDS
from tests.soak import driver
from tests.soak.checks import run_checks
from tests.soak.metrics import measure
from tests.soak.report import PREFIX, build_report, git_head, previous_report, summary, write_report

DEFAULT_OUT = Path(".ppma/soak")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m tests.soak", description=__doc__)
    parser.add_argument("--agent", choices=AGENTS, default="claude-code")
    parser.add_argument("--agent-model", default=None, help="model for claude-code")
    parser.add_argument(
        "--agent-timeout",
        type=float,
        default=None,
        help="per-ask wall limit in seconds for asks that set none (default 120; #564)",
    )
    parser.add_argument("--inference", choices=("record", "replay", "live"), default="record")
    parser.add_argument("--cassette", type=Path, default=None, help="default: next to the report")
    parser.add_argument(
        "--synthetic",
        action="store_true",
        help="the night's data is made up: record next to the report, in the checkout (#463)",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="report directory")
    parser.add_argument("--previous", type=Path, default=None, help="default: newest in --out")
    # Derived from the configured ask limit (see ``_stall_seconds``), so one slow answer is not a
    # stall. ``--agent-timeout`` is parsed above, so the guard follows it (#564).
    parser.add_argument("--stall-seconds", type=float, default=None)
    parser.add_argument("--phase-timeout", type=float, default=3600.0)
    parser.add_argument("--drain-timeout", type=float, default=1800.0)
    parser.add_argument(
        "--max-calls", type=int, default=None, help="cap on the night's live model calls"
    )
    return parser


def _stall_seconds(args: argparse.Namespace) -> float:
    """The driver's stall guard: above two asks (one re-ask) plus a lane backoff (#564).

    At the 120 s default that is 600 s; a longer ``--agent-timeout`` raises it with the ask, so a
    model answering within its configured bound is never reported as stalled.
    """
    if args.stall_seconds is not None:
        return float(args.stall_seconds)
    ask = args.agent_timeout if args.agent_timeout is not None else DEFAULT_ASK_SECONDS
    return max(600.0, 2 * ask + 120.0)


async def night(args: argparse.Namespace, *, report_path: Path) -> dict[str, Any]:
    """Run one night as ``args`` say and write its report to ``report_path``."""
    cassette = args.cassette or report_path.with_name(report_path.stem + ".cassette.json")
    if args.inference == "replay" and args.cassette is None:
        raise SystemExit("--inference replay needs --cassette")
    previous = args.previous or previous_report(
        report_path.parent, before=report_path, agent=args.agent, agent_model=args.agent_model
    )
    started = datetime.now(UTC)
    stall_seconds = _stall_seconds(args)
    with tempfile.TemporaryDirectory(prefix="ppma-soak-") as data:
        app = build(
            "default",
            data_dir=Path(data),
            agent=args.agent,
            agent_model=args.agent_model,
            agent_timeout=args.agent_timeout,
            inference=args.inference,
            cassette=cassette if args.inference != "live" else None,
            synthetic=args.synthetic and args.inference == "record",
            # The night's data is synthetic: the engine may see every label (ADR-0033).
            agent_clear=("health", "financial", "personal"),
            max_calls=args.max_calls,
        )
        async with app.router.lifespan_context(app):
            seen = await driver.play(
                app,
                stall_seconds=stall_seconds,
                phase_timeout=args.phase_timeout,
                drain_timeout=args.drain_timeout,
            )
    run = {
        "started_at": started.isoformat(),
        "finished_at": datetime.now(UTC).isoformat(),
        "agent": args.agent,
        "agent_model": args.agent_model,
        "max_calls": args.max_calls,
        "agent_timeout": args.agent_timeout,
        "stall_seconds": stall_seconds,
        "inference": args.inference,
        "cassette": str(cassette) if args.inference != "live" else None,
        "git_head": git_head(),
        "phases": seen.phases,
    }
    report = build_report(
        run=run, checks=run_checks(seen), metrics=measure(seen), previous=previous
    )
    write_report(report_path, report)
    return report


def main(argv: list[str] | None = None) -> int:
    """Parse ``argv``, run one night, print the summary; 0 on pass, 1 on a failed check."""
    args = _parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    # Microseconds: two nights started in the same second must not share a report or a cassette.
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    report_path = args.out / f"{PREFIX}{stamp}.json"
    report = asyncio.run(night(args, report_path=report_path))
    print(summary(report))
    print(f"report: {report_path}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
