"""The ``ppma`` command: ``ppma serve`` runs PPMA; ``--profile fake`` runs the mock (ADR-0031).

``ppma export`` writes the owner's readable copy of a space (#462, ADR-0035).
"""

import argparse
import asyncio
import logging
import sys
from pathlib import Path

import uvicorn

from ppma.bootstrap import AUTH_MODES, INFERENCE_MODES, PROFILES, build
from ppma.bootstrap.export import NoDataDir, export_space
from ppma.bootstrap.trust import TRUST_LEVELS, parse_cleared
from ppma.bootstrap.wiring import AGENTS
from ppma.runtime.observe.export import PLAINTEXT_NOTICE


def _log_to_stderr() -> None:
    """Show PPMA's own INFO lines (the startup inference line, cassette hits) next to uvicorn's."""
    root = logging.getLogger("ppma")
    root.setLevel(logging.INFO)
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s: %(message)s"))
        root.addHandler(handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ppma", description="PPMA backend.")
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
    if args.command == "export":
        return _export(args)
    if args.command == "serve":
        if args.data_dir is not None and args.profile == "fake":
            parser.error("--data-dir applies to the default path; the fake profile keeps nothing")
        if args.inference == "replay" and args.cassette is None:
            parser.error("--cassette is required with --inference replay")
        if args.inference == "record" and args.cassette is None and args.profile == "fake":
            parser.error("--cassette is required with --inference record on the fake profile")
        if args.cassette_reuse and args.inference != "record":
            parser.error("--cassette-reuse is only valid with --inference record")
        if args.synthetic and args.inference != "record":
            parser.error("--synthetic is only valid with --inference record")
        try:
            agent_clear = parse_cleared(args.agent_clear)
        except ValueError as exc:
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
            plugins=args.plugins,
            auth=args.auth,
            agent_trust=args.agent_trust,
            agent_clear=agent_clear,
            engine_settings_path=args.engine_settings,
        )
        uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def _export(args: argparse.Namespace) -> int:
    print(f"ppma export: {PLAINTEXT_NOTICE}", file=sys.stderr)
    try:
        manifest = asyncio.run(
            export_space(args.path, space=args.space, data_dir=args.data_dir, overwrite=args.force)
        )
    except (NoDataDir, FileExistsError) as exc:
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
