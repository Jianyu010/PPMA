"""The ``ppma`` command; ``ppma serve --profile fake`` runs the mock backend (docs/contract.md)."""

import argparse
import logging
import os
from datetime import date
from pathlib import Path

import uvicorn

from ppma.api.demo import is_loopback
from ppma.bootstrap import AUTH_MODES, build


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
    serve.add_argument("--profile", default="fake", choices=["fake", "demo"])
    serve.add_argument(
        "--agent",
        default="fake",
        choices=["fake", "claude-code", "openai"],
        help="The agent behind every model question (default fake; openai uses PPMA_LLM_*).",
    )
    serve.add_argument(
        "--agent-model", help="Model for --agent claude-code (default claude-sonnet-5-5)."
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
    serve.add_argument("--suite-guide", type=Path, help="UTF-8 Markdown suite guide (demo only).")
    serve.add_argument(
        "--inference",
        default="live",
        choices=["live", "record", "replay"],
        help="Live agent calls, or a live agent recorded into / replayed from --cassette.",
    )
    serve.add_argument(
        "--cassette", type=Path, help="Cassette file to record into or replay from (demo only)."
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
        "--calibration", type=Path, help="Per-command-type calibrated confidence TOML (demo only)."
    )
    serve.add_argument(
        "--settle-timeout",
        type=float,
        default=None,
        help=(
            "Wall seconds a demo clock move waits for the work it woke (demo only; "
            "default 5, or 1800 with a live agent)."
        ),
    )
    serve.add_argument(
        "--demo-epoch",
        type=date.fromisoformat,
        default=os.environ.get("PPMA_DEMO_EPOCH", "2026-10-13"),
        help="Suite epoch date shared by clock and relative fixtures (demo only).",
    )
    serve.add_argument(
        "--take-dir",
        type=Path,
        help="Keep the demo take (store, clock, sandbox) in DIR instead of a fresh temp dir.",
    )
    serve.add_argument(
        "--resume",
        action="store_true",
        help="Reopen --take-dir's store and clock instead of starting a fresh take (demo only).",
    )
    args = parser.parse_args(argv)
    if args.command == "serve":
        if (args.take_dir is not None or args.resume) and args.profile != "demo":
            parser.error("--take-dir and --resume are only valid with --profile demo")
        if args.resume and args.take_dir is None:
            parser.error("--resume requires --take-dir")
        if args.inference in {"record", "replay"} and args.cassette is None:
            parser.error("--cassette is required with --inference record or replay")
        if args.cassette_reuse and args.inference != "record":
            parser.error("--cassette-reuse is only valid with --inference record")
        if args.settle_timeout is not None and args.settle_timeout <= 0:
            parser.error("--settle-timeout must be greater than 0")
        if args.profile == "demo" and not is_loopback(args.host):
            parser.error(
                "--profile demo mounts unauthenticated /_demo routes; bind a loopback host"
            )
        _log_to_stderr()
        app = build(
            args.profile,
            suite_guide=args.suite_guide,
            demo_epoch=args.demo_epoch,
            inference=args.inference,
            cassette=args.cassette,
            cassette_reuse=args.cassette_reuse,
            calibration=args.calibration,
            settle_timeout=args.settle_timeout,
            take_dir=args.take_dir,
            agent=args.agent,
            agent_model=args.agent_model,
            plugins=args.plugins,
            resume=args.resume,
            auth=args.auth,
        )
        uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
