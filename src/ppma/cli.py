"""The ``ppma`` command; ``ppma serve --profile fake`` runs the mock backend (docs/contract.md)."""

import argparse
import os
from datetime import date
from pathlib import Path

import uvicorn

from ppma.bootstrap import build


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ppma", description="PPMA backend.")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="Run a PPMA backend.")
    serve.add_argument("--profile", default="fake", choices=["fake", "demo"])
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--suite-guide", type=Path, help="UTF-8 Markdown suite guide (demo only).")
    serve.add_argument(
        "--inference-fixtures", type=Path, help="Readable version-1 inference fixtures (demo only)."
    )
    serve.add_argument(
        "--demo-epoch",
        type=date.fromisoformat,
        default=os.environ.get("PPMA_DEMO_EPOCH", "2026-10-13"),
        help="Suite epoch date shared by clock and relative fixtures (demo only).",
    )
    args = parser.parse_args(argv)
    if args.command == "serve":
        app = build(
            args.profile,
            suite_guide=args.suite_guide,
            inference_fixtures=args.inference_fixtures,
            demo_epoch=args.demo_epoch,
        )
        uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
