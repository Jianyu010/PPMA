"""The ``ppma`` command. ``ppma serve --profile fake`` lands in Phase 2."""

import argparse

_SPEC = "docs/specs/2026-10-08-day0-foundation-design.md"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ppma", description="PPMA backend.")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="Run a PPMA backend (Phase 2).")
    serve.add_argument("--profile", default="fake", choices=["fake"])
    args = parser.parse_args(argv)
    if args.command == "serve":
        parser.exit(2, f"ppma serve: not implemented yet (Phase 2, see {_SPEC})\n")
    return 0
