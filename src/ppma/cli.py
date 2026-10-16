"""The ``ppma`` command: ``ppma serve`` runs PPMA; ``--profile fake`` runs the mock (ADR-0031)."""

import argparse
from pathlib import Path

import uvicorn

from ppma.bootstrap import AUTH_MODES, INFERENCE_MODES, PROFILES, build
from ppma.bootstrap.wiring import AGENTS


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
        default="fake",
        choices=AGENTS,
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
    serve.add_argument("--suite-guide", type=Path, help="UTF-8 Markdown suite guide.")
    serve.add_argument(
        "--inference",
        default="live",
        choices=INFERENCE_MODES,
        help="Live agent calls, or a live agent recorded into / replayed from --cassette.",
    )
    serve.add_argument("--cassette", type=Path, help="Cassette file to record into or replay from.")
    serve.add_argument(
        "--calibration", type=Path, help="Per-command-type calibrated confidence TOML."
    )
    args = parser.parse_args(argv)
    if args.command == "serve":
        if args.data_dir is not None and args.profile == "fake":
            parser.error("--data-dir applies to the default path; the fake profile keeps nothing")
        if args.inference in {"record", "replay"} and args.cassette is None:
            parser.error("--cassette is required with --inference record or replay")
        app = build(
            args.profile,
            data_dir=args.data_dir,
            suite_guide=args.suite_guide,
            inference=args.inference,
            cassette=args.cassette,
            calibration=args.calibration,
            agent=args.agent,
            agent_model=args.agent_model,
            plugins=args.plugins,
            auth=args.auth,
        )
        uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
