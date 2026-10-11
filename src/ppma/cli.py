"""The ``ppma`` command; ``ppma serve --profile fake`` runs the mock backend (docs/contract.md)."""

import argparse

import uvicorn

from ppma.bootstrap import build


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ppma", description="PPMA backend.")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="Run a PPMA backend.")
    serve.add_argument("--profile", default="fake", choices=["fake", "demo"])
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    if args.command == "serve":
        app = build(args.profile)
        uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
