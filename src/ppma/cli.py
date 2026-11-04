"""The ``ppma`` command: ``ppma serve`` runs PPMA; ``--profile fake`` runs the mock (ADR-0031).

``ppma export`` writes the owner's readable copy of a space (#462, ADR-0035).
``ppma backup <path>`` copies the data directory, ``ppma restore <path>`` puts a copy back into
an empty one (#461).
``ppma deliveries`` lists this install's deliveries and which publication waits for the owner's
activation; ``ppma promote <delivery>`` activates one (ADR-0053, #2229). Both are clients of the
running server's owner routes, its one door to state it owns.
"""

import argparse
import asyncio
import json
import logging
import math
import socket
import sqlite3
import sys
import unicodedata
from pathlib import Path
from typing import Any, NamedTuple

import uvicorn
from fastapi import FastAPI

from ppma.api.app import stop_streams
from ppma.api.auth import OWNER_TOKEN_PATH, owner_token
from ppma.api.owner_client import (
    DEFAULT_SERVER_URL,
    DEFAULT_TIMEOUT,
    OwnerClient,
    OwnerRefused,
    OwnerTimedOut,
    OwnerUnreachable,
    OwnerUnreadable,
)
from ppma.bootstrap import AUTH_MODES, INFERENCE_MODES, PROFILES, build
from ppma.bootstrap.backups import (
    BackupError,
    backup_once,
    check_backup_dir,
    default_backup_dir,
    refuse_interrupted_restore,
    restore_into,
)
from ppma.bootstrap.data_dir import DataDir, DataDirInUse, default_data_dir
from ppma.bootstrap.export import export_space
from ppma.bootstrap.host_zone import host_zone
from ppma.bootstrap.trust import TRUST_LEVELS, parse_cleared
from ppma.bootstrap.wiring import AGENTS
from ppma.common.version import build_version
from ppma.core.delivery import DeliveryRecord, PromotionState
from ppma.core.records import OWNER_SPACE
from ppma.runtime.observe.export import PLAINTEXT_NOTICE
from ppma.runtime.timers.backup import DEFAULT_INTERVAL


def _log_to_stderr() -> None:
    """Show PPMA's own INFO lines (the startup inference line, cassette hits) next to uvicorn's."""
    root = logging.getLogger("ppma")
    root.setLevel(logging.INFO)
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s: %(message)s"))
        root.addHandler(handler)


def _backup_dir(value: str | None, data_dir: Path) -> Path | None:
    """``--backup-dir``: ``none`` turns backups off; unset is ``<data dir>-backup``."""
    if value is None:
        return default_backup_dir(data_dir)
    return None if value.strip().lower() == "none" else Path(value)


def _backup_commands(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    backup = commands.add_parser(
        "backup", help="Copy PPMA's data (a server may be running) into a backup directory."
    )
    backup.add_argument("path", type=Path, help="Backup directory (created if missing).")
    backup.add_argument("--data-dir", type=Path, help="Data directory (default: the usual one).")
    restore = commands.add_parser(
        "restore", help="Restore a backup into an empty data directory (no server running)."
    )
    restore.add_argument("path", type=Path, help="A backup directory, or one copy in it.")
    restore.add_argument("--data-dir", type=Path, help="Data directory (default: the usual one).")


def _run_backup_command(args: argparse.Namespace) -> int:
    data_dir = args.data_dir or default_data_dir()
    try:
        if args.command == "backup":
            report = backup_once(args.path, data_dir)
            if report.outcome != "ok":
                print(f"ppma backup: failed: {report.error}", file=sys.stderr)
                return 1
            print(
                f"Backed up {data_dir} to {args.path / str(report.copy)}. The copy is not "
                "encrypted: keep it where you would keep the data itself."
            )
        else:
            report = restore_into(args.path, data_dir)
            print(
                f"Restored the backup of {report.at.isoformat()} (PPMA {report.ppma_version}) "
                f"into {data_dir}. Start PPMA with `ppma serve`."
            )
    except (BackupError, DataDirInUse, OSError, ValueError) as exc:
        print(f"ppma {args.command}: {exc}", file=sys.stderr)
        return 1
    return 0


def _owner_arguments(
    parser: argparse.ArgumentParser, *, json_help: str = "Print the delivery record(s) as JSON."
) -> None:
    """The options the commands over the owner routes share."""
    parser.add_argument(
        "--server",
        default=DEFAULT_SERVER_URL,
        metavar="URL",
        help=f"The running PPMA to call (default {DEFAULT_SERVER_URL}).",
    )
    parser.add_argument("--space", default=OWNER_SPACE, help="The space to act in (default: me).")
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        metavar="SECONDS",
        help=f"Wall seconds one request may take (default {DEFAULT_TIMEOUT:g}).",
    )
    parser.add_argument("--json", action="store_true", help=json_help)


def _owner_commands(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    deliveries = commands.add_parser(
        "deliveries",
        help="List deliveries and the publications that wait for your activation.",
        description=(
            "List this install's deliveries, newest first, and mark the ones a target withheld "
            "and the owner's policy left pending (a draft pull request, an unsent message; "
            "ADR-0053). Reads the running server's owner route; --json prints one record per "
            "line."
        ),
    )
    _owner_arguments(deliveries)
    promote = commands.add_parser(
        "promote",
        help="Activate a publication that waits for you.",
        description=(
            "Activate one withheld publication through the running server's owner route and "
            "print where it is now active. Repeating the call is not an error; a target that "
            "refuses is reported with its reason and can be retried. `ppma deliveries` prints "
            "the ids."
        ),
    )
    promote.add_argument("delivery", help="The delivery id to activate.")
    _owner_arguments(promote)


def _attention_days(value: str) -> int:
    """``--days``: the report window the owner route accepts, checked before any request."""
    try:
        days = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"days must be an integer, not {value!r}") from exc
    if not 1 <= days <= 366:
        raise argparse.ArgumentTypeError(f"days must be in [1, 366], not {days}")
    return days


def _attention_command(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    attention = commands.add_parser(
        "attention",
        help="Report the north-star attention numbers from PPMA's own records (#181).",
        description=(
            "Print the last N UTC days from the running server's owner-only attention report: "
            "explicit user inputs, the share of executed actions PPMA did without asking, "
            "questions and how many were unwanted (dismissed or expired unanswered), and the "
            "outcome-proxy Brier score, with the M8 targets alongside. Every number is a proxy "
            "from durable records, never a user rating."
        ),
    )
    _owner_arguments(attention, json_help="Print the server's whole report as one JSON object.")
    attention.add_argument(
        "--days",
        type=_attention_days,
        default=7,
        metavar="N",
        help="UTC days to report, today included and partial (default 7, at most 366).",
    )


def _run_owner_command(args: argparse.Namespace) -> int:
    """Run one command over the owner routes; every failure is one line on stderr."""
    command = f"ppma {args.command}"
    what, busy, silent = _OWNER_ADVICE.get(args.command, _DEFAULT_ADVICE)
    try:
        client = OwnerClient(args.server, owner_token(), args.timeout)
    except (RuntimeError, ValueError) as exc:  # an owner token or server URL this install refuses
        print(f"{command}: {exc}", file=sys.stderr)
        return 1
    try:
        if args.command == "attention":
            return _report_attention(client, args)
        if args.command == "promote":
            return _promote_delivery(client, args, command=command)
        return _list_deliveries(client, args)
    except OwnerRefused as exc:
        print(f"{command}: {_refusal(exc, what=what, busy=busy)}", file=sys.stderr)
    except OwnerTimedOut as exc:
        print(
            f"{command}: the server at {client.base_url} did not answer: {exc}. {silent}",
            file=sys.stderr,
        )
    except OwnerUnreachable as exc:
        print(
            f"{command}: no PPMA server answered at {client.base_url} ({exc}). Start it with "
            "`ppma serve`, or pass --server.",
            file=sys.stderr,
        )
    except OwnerUnreadable as exc:
        print(
            f"{command}: the server answered something this PPMA cannot read: {exc}",
            file=sys.stderr,
        )
    return 1


def _report_attention(client: OwnerClient, args: argparse.Namespace) -> int:
    """Print the north-star report: the server's own JSON, or the table the issue reads."""
    report = client.attention(args.space, days=args.days)
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(_attention_report(report))
    return 0


def _attention_report(report: dict[str, Any]) -> str:
    """The four north-star numbers per UTC day, their totals and the M8 targets (#181).

    ``daily`` is what the server reported, oldest day first and today last and partial. The
    targets are counted over whole days only, so a morning at the desk never reads as a day.
    Dates and the zone are the server's own text, so they go through ``_printable`` like every
    other remote string; a truncated scan says so rather than passing for the whole record.
    """
    daily: list[dict[str, Any]] = list(report.get("daily") or [])
    totals: dict[str, Any] = dict(report.get("totals") or {})
    space = _printable(str(report.get("space", "")))
    zone = _printable(str(report.get("timezone") or "UTC"))
    through = _printable(str(daily[-1]["date"] if daily else report.get("as_of", ""))[:10])
    days = f"{len(daily)} day{'s' if len(daily) != 1 else ''} in {zone}"
    lines = [
        f"North-star attention, space '{space}', {days} through {through} (today is partial)",
        f"{'DATE':<10}  {'INPUTS':>6}  {'AUTO/EXEC':>9}  {'QUESTIONS':>9}  "
        f"{'UNWANTED':>8}  {'BRIER':>6}",
    ]
    lines.extend(_attention_row(_printable(str(day["date"])), day) for day in daily)
    lines.append(_attention_row("TOTAL", totals))
    whole = daily[:-1]  # today is partial: it never counts as a day over a target
    over_inputs = [
        (_printable(str(day["date"])), _count_of(day, "explicit_inputs"))
        for day in whole
        if _count_of(day, "explicit_inputs") > 3
    ]
    over_unwanted = [
        (_printable(str(day["date"])), _unwanted(day)) for day in whole if _unwanted(day) > 1
    ]
    if report.get("truncated"):
        lines.append(
            "WARNING: the server's scan was truncated, so these counts and the targets may be "
            "incomplete."
        )
    lines.extend(
        [
            "Targets (#181): at most 3 explicit inputs a day, at most 1 unwanted interruption a "
            "day",
            _over_target("explicit inputs", over_inputs, len(whole)),
            _over_target("unwanted interruptions", over_unwanted, len(whole)),
            "Unwanted counts dismissed or expired-unanswered questions: a proxy, not a user "
            "rating.",
        ]
    )
    return "\n".join(lines)


def _attention_row(label: str, counts: dict[str, Any]) -> str:
    """One table row: inputs, auto/executed actions, questions, unwanted, Brier (``-`` if none)."""
    executed = _count_of(counts, "actions_executed")
    autonomy = f"{_count_of(counts, 'actions_auto')}/{executed}" if executed else "-/-"
    brier = counts.get("outcome_proxy_brier")
    brier_text = f"{brier:.3f}" if isinstance(brier, (int, float)) else "-"
    return (
        f"{label:<10}  {_count_of(counts, 'explicit_inputs'):>6}  {autonomy:>9}  "
        f"{_count_of(counts, 'questions'):>9}  {_unwanted(counts):>8}  {brier_text:>6}"
    )


def _count_of(counts: dict[str, Any], key: str) -> int:
    """A cohort count; a field this PPMA does not know reads as zero rather than crashing."""
    value = counts.get(key)
    return int(value) if isinstance(value, (int, float)) else 0


def _unwanted(counts: dict[str, Any]) -> int:
    """Dismissed or expired-unanswered questions: the issue's proxy for unwanted interruptions."""
    return _count_of(counts, "questions_dismissed") + _count_of(
        counts, "questions_unanswered_expired"
    )


def _over_target(name: str, over: list[tuple[str, int]], whole: int) -> str:
    """One target line: how many whole days are over, naming each day and its count."""
    days = f"{whole} whole day{'s' if whole != 1 else ''}"
    if not over:
        return f"- {name} over target: 0 of {days}"
    named = ", ".join(f"{date}: {value}" for date, value in over)
    return f"- {name} over target: {len(over)} of {days} ({named})"


def _promote_delivery(client: OwnerClient, args: argparse.Namespace, *, command: str) -> int:
    record = client.promote(args.delivery, args.space)
    if args.json:
        print(record.model_dump_json())
    if record.promotion is PromotionState.PROMOTED:
        if not args.json:
            print(_activated(record))
        return 0
    # A target may refuse after the delivery succeeded; the record keeps why, and the owner
    # can retry the same command (`promotion: failed`).
    reason = record.promotion_error or f"the delivery stands at {record.promotion.value}"
    print(
        f"{command}: {_printable(record.delivery_id)} is not active: {_printable(reason)}",
        file=sys.stderr,
    )
    return 1


def _activated(record: DeliveryRecord) -> str:
    """What the owner reads after an activation: the record, where it is, how it was published."""
    url = record.promotion_url or record.url or "the target"
    kind = record.promotion_kind
    return f"Activated {_printable(record.delivery_id)}: {_printable(url)} is now active" + (
        f" (published as {_printable(kind)})." if kind else "."
    )


def _list_deliveries(client: OwnerClient, args: argparse.Namespace) -> int:
    records = client.deliveries(args.space)
    if args.json:
        for record in records:
            print(record.model_dump_json())
        return 0
    if not records:
        print(f"No deliveries in space {args.space!r}.")
        return 0
    standings = [_standing(record) for record in records]
    ids = [_printable(record.delivery_id) for record in records]
    id_width = max(len(delivery_id) for delivery_id in ids)
    standing_width = max(len(standing) for standing in standings)
    print(f"{'DELIVERY ID':<{id_width}}  {'STATUS':<{standing_width}}  TARGET  TITLE")
    for record, standing, delivery_id in zip(records, standings, ids, strict=True):
        print(
            f"{delivery_id:<{id_width}}  {standing:<{standing_width}}  "
            f"{_printable(record.target)}  {_one_line(record.title)}"
        )
    waiting = standings.count(PromotionState.PENDING.value)
    if waiting:
        print(f"{waiting} of these wait for activation: ppma promote <delivery id>.")
    return 0


def _standing(record: DeliveryRecord) -> str:
    """One word for where a delivery stands: an open activation first, else the delivery itself."""
    if record.promotion is PromotionState.NONE:
        return record.state.value
    return record.promotion.value


def _one_line(text: str, limit: int = 60) -> str:
    """A title on one row of the listing: whitespace folded, cut at ``limit`` characters."""
    folded = " ".join(_printable(text).split())
    return folded if len(folded) <= limit else folded[: limit - 1] + "…"


def _printable(text: str) -> str:
    """``text`` with every control or format character turned into a space, for a terminal.

    A title or target is whatever a remote system or a model wrote: an escape sequence kept
    verbatim can clear the owner's screen, hide the real rows, or drive a terminal feature. The
    Unicode ``C`` categories are exactly those characters; nothing an owner reads is one. A space
    rather than nothing, because a newline or a zero-width space still separates two words.
    """
    return "".join(" " if unicodedata.category(char)[0] == "C" else char for char in text)


class _Advice(NamedTuple):
    """What one owner command's owner reads when the route is absent, busy, or silent."""

    what: str
    busy: str
    silent: str


def _refusal(
    exc: OwnerRefused,
    *,
    what: str = "owner delivery routes",
    busy: str = "this server has no delivery target wired",
) -> str:
    """What to say about a server that said no, naming the next step where there is one."""
    if exc.status == 401:
        return (
            "the server rejected the owner token: PPMA_OWNER_TOKEN, or "
            f"{OWNER_TOKEN_PATH}, must hold the token the server was started with"
        )
    if exc.status == 403:
        return "this token speaks for an app, not the owner"
    if exc.status == 404:
        return f"this server does not serve the {what} (a version mismatch?)"
    if exc.status == 503:
        return f"{busy} ({exc.reason})"
    return exc.reason


# What each owner command says when the server answers 404, answers 503, or does not answer:
# a delivery's next step is `ppma deliveries`, a report's is a narrower window.
_OWNER_ADVICE: dict[str, _Advice] = {
    "attention": _Advice(
        what="attention report",
        busy="the server could not answer the report; retry, or check that the server is healthy",
        silent=(
            "The report scans the whole ledger, so a large install takes a while: retry, or "
            "narrow --days"
        ),
    ),
}
_DEFAULT_ADVICE = _Advice(
    what="owner delivery routes",
    busy="this server has no delivery target wired",
    silent="It may still be working on it; `ppma deliveries` shows where it stands",
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ppma", description="PPMA backend.")
    parser.add_argument(
        "--version", action="version", version=f"ppma {build_version()}", help="Print the build."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="Run a PPMA backend.")
    serve.add_argument(
        "--profile",
        default="default",
        choices=PROFILES,
        help=(
            "default: the real path, kept in ~/.local/share/ppma; fake: in-memory, fresh state "
            "on every boot (CI, conformance, app development)."
        ),
    )
    serve.add_argument(
        "--data-dir",
        type=Path,
        help="Keep PPMA's data here instead of ~/.local/share/ppma (tests; default path only).",
    )
    serve.add_argument(
        "--agent",
        default=None,
        choices=(*AGENTS, "configured"),
        help="Default: saved GUI engines; fake profile uses fake. openai uses PPMA_LLM_*.",
    )
    serve.add_argument(
        "--agent-model", help="Optional model for --agent claude-code, codex or opencode."
    )
    serve.add_argument(
        "--agent-timeout",
        type=float,
        metavar="SECONDS",
        help=(
            "Per-ask wall limit of every ask that sets none (default 120). A slow model can be "
            "given longer; a task with its own bound, such as a dispatch's envelope, keeps it."
        ),
    )
    serve.add_argument(
        "--engine-settings",
        type=Path,
        help="Non-secret GUI engine settings file (configured agent only).",
    )
    serve.add_argument(
        "--agent-trust",
        choices=TRUST_LEVELS,
        help=(
            "How far the agent's engine is trusted with your data (ADR-0033): local, "
            "approved-cloud (a no-retention agreement) or cloud. Default: fake is local, "
            "everything else cloud (a model on this machine too, until you say local). For the "
            "app's configured engines: the default of a slot not pinned in Settings > Privacy."
        ),
    )
    serve.add_argument(
        "--agent-clear",
        help=(
            "Comma-separated sensitive labels the engine may see (health, financial, personal; "
            "'none' for none). Default: local all, approved-cloud personal, cloud none."
        ),
    )
    serve.add_argument(
        "--plugins", type=Path, help="Directory of suite plug-ins registered at startup."
    )
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument(
        "--auth",
        default="dev",
        choices=AUTH_MODES,
        help=(
            "dev: any bearer token is the owner and every app (app development); strict: the "
            "owner token (PPMA_OWNER_TOKEN or ~/.config/ppma/setup-token) and minted app tokens."
        ),
    )
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--suite-guide", type=Path, help="UTF-8 Markdown suite guide.")
    serve.add_argument(
        "--inference",
        default="live",
        choices=INFERENCE_MODES,
        help="Live agent calls, or a live agent recorded into / replayed from --cassette.",
    )
    serve.add_argument(
        "--cassette",
        type=Path,
        help=(
            "Cassette file to record into or replay from. record defaults to "
            "<data dir>/cassettes/<UTC stamp>.json; replay needs it."
        ),
    )
    serve.add_argument(
        "--synthetic",
        action="store_true",
        help=(
            "With --inference record, the run's data is made up: the cassette may be inside a "
            "git work tree, and its header says synthetic (default: refused there)."
        ),
    )
    serve.add_argument(
        "--cassette-reuse",
        action="store_true",
        help=(
            "With --inference record, answer repeated questions from an existing --cassette "
            "(counted as hits) instead of refusing it (default: a fresh cassette, all live)."
        ),
    )
    serve.add_argument(
        "--calibration", type=Path, help="Per-command-type calibrated confidence TOML."
    )
    serve.add_argument(
        "--fake-script",
        type=Path,
        help=(
            "Fake profile only: a JSON object of model answers by task (the fake agent's own "
            "script), so a run can decide and ask the user deterministically. The GUI lane "
            "seeds one feed question with it (#1293)."
        ),
    )
    serve.add_argument(
        "--backup-dir",
        help=(
            "Back up the default path here about every --backup-interval seconds, when something "
            "changed (default: <data dir>-backup, i.e. ~/.local/share/ppma-backup; none: off)."
        ),
    )
    serve.add_argument(
        "--backup-interval",
        type=float,
        default=DEFAULT_INTERVAL,
        help=f"Seconds between automatic backups (default {DEFAULT_INTERVAL:g}).",
    )
    _backup_commands(commands)
    _owner_commands(commands)
    _attention_command(commands)
    export = commands.add_parser(
        "export",
        help="Write a readable copy of a space (a zip of JSON and files; not encrypted).",
        description=(
            "Write everything PPMA holds about a space to a zip of JSON and files "
            "(docs/specs/export-format.md). Works while the server runs. " + PLAINTEXT_NOTICE
        ),
    )
    export.add_argument("path", type=Path, help="Where to write the zip.")
    export.add_argument("--space", default="me", help="The space to export (default: me).")
    export.add_argument(
        "--data-dir", type=Path, help="Read this data directory instead of ~/.local/share/ppma."
    )
    export.add_argument("--force", action="store_true", help="Replace an existing file.")
    args = parser.parse_args(argv)
    if args.command in {"deliveries", "promote", "attention"}:
        return _run_owner_command(args)
    if args.command == "export":
        return _export(args)
    if args.command in {"backup", "restore"}:
        return _run_backup_command(args)
    if args.command == "serve":
        if args.data_dir is not None and args.profile == "fake":
            parser.error("--data-dir applies to the default path; the fake profile keeps nothing")
        if args.inference == "replay" and args.cassette is None:
            parser.error("--cassette is required with --inference replay")
        if args.inference == "record" and args.cassette is None and args.profile == "fake":
            parser.error("--cassette is required with --inference record on the fake profile")
        if args.backup_dir is not None and args.profile == "fake":
            parser.error("--backup-dir applies to the default path; the fake profile keeps nothing")
        if args.backup_interval <= 0:
            parser.error("--backup-interval must be a positive number of seconds")
        if args.agent_timeout is not None and not (
            math.isfinite(args.agent_timeout) and args.agent_timeout > 0
        ):
            parser.error("--agent-timeout must be a positive, finite number of seconds")
        if args.cassette_reuse and args.inference != "record":
            parser.error("--cassette-reuse is only valid with --inference record")
        if args.synthetic and args.inference != "record":
            parser.error("--synthetic is only valid with --inference record")
        fake_script: dict[str, Any] | None = None
        if args.fake_script is not None:
            if args.profile != "fake" or args.agent not in (None, "fake"):
                parser.error("--fake-script applies to the fake profile's fake agent only")
            if args.inference == "replay":
                parser.error("--fake-script never applies to replay inference")
            try:
                loaded: Any = json.loads(args.fake_script.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                parser.error(f"--fake-script cannot read {args.fake_script}: {exc}")
            if not isinstance(loaded, dict) or not all(
                isinstance(key, str) and key for key in loaded
            ):
                parser.error("--fake-script must be a JSON object keyed by task name")
            fake_script = loaded
        try:
            agent_clear = parse_cleared(args.agent_clear)
        except ValueError as exc:
            parser.error(str(exc))
        backup_dir = (
            _backup_dir(args.backup_dir, args.data_dir or default_data_dir())
            if args.profile == "default"
            else None
        )
        data_dir = (args.data_dir or default_data_dir()).expanduser()
        try:
            if backup_dir is not None:
                check_backup_dir(backup_dir, data_dir)
            if args.profile == "default":
                refuse_interrupted_restore(DataDir(data_dir))
        except (ValueError, BackupError) as exc:
            parser.error(str(exc))
        _log_to_stderr()
        app = build(
            args.profile,
            data_dir=args.data_dir,
            suite_guide=args.suite_guide,
            inference=args.inference,
            cassette=args.cassette,
            cassette_reuse=args.cassette_reuse,
            synthetic=args.synthetic,
            calibration=args.calibration,
            agent=args.agent or ("fake" if args.profile == "fake" else "configured"),
            agent_model=args.agent_model,
            fake_script=fake_script,
            agent_timeout=args.agent_timeout,
            plugins=args.plugins,
            auth=args.auth,
            agent_trust=args.agent_trust,
            agent_clear=agent_clear,
            engine_settings_path=args.engine_settings,
            backup_dir=backup_dir,
            backup_interval=args.backup_interval,
            default_zone=host_zone(),
        )
        _run_server(app, host=args.host, port=args.port)
    return 0


GRACEFUL_SHUTDOWN = 5
"""Seconds a stopping server waits for open requests before it cancels them (#495)."""


class _Server(uvicorn.Server):
    """Uvicorn, ending the apps' open ``/stream`` responses as soon as shutdown starts."""

    def __init__(self, config: uvicorn.Config, app: FastAPI) -> None:
        super().__init__(config)
        self._app = app

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        stop_streams(self._app)
        await super().shutdown(sockets)


def _run_server(app: FastAPI, *, host: str, port: int) -> None:
    """Serve until SIGTERM/SIGINT; a stop never waits on clients for more than a few seconds.

    Linked apps keep ``/stream`` open and never hang up; uvicorn would wait for them forever, and
    the orphaned server would keep the data directory's lock.
    """
    config = uvicorn.Config(
        app, host=host, port=port, log_level="info", timeout_graceful_shutdown=GRACEFUL_SHUTDOWN
    )
    _Server(config, app).run()


def _export(args: argparse.Namespace) -> int:
    print(f"ppma export: {PLAINTEXT_NOTICE}", file=sys.stderr)
    try:
        manifest = asyncio.run(
            export_space(args.path, space=args.space, data_dir=args.data_dir, overwrite=args.force)
        )
    # No data, an existing or directory target, unwritable, disk full; a corrupt database.
    except (OSError, sqlite3.Error) as exc:
        print(f"ppma export: {exc}", file=sys.stderr)
        return 1
    counts = manifest["counts"]
    print(
        f"Exported space {args.space!r} to {args.path}: {counts['entries']} entries, "
        f"{counts['events']} events, {counts['files']} files "
        f"(export_version {manifest['export_version']})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
