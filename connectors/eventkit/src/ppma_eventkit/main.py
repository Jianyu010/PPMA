"""``ppma-eventkit``: run the connector on this Mac, then link it from PPMA's *Link your apps*.

It serves only the local pairing routes. ``--fake`` runs on an in-memory store (for development
and tests without calendar access).
"""

import argparse
import json
import logging
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from ppma_eventkit.connector import Connector
from ppma_eventkit.pairing import Pairing
from ppma_eventkit.state import StateFile
from ppma_eventkit.store import FakeStore, Store

DEFAULT_PORT = 8790
DEFAULT_DATA = Path("~/.local/share/ppma-eventkit")
DEFAULT_APP = Path("~/Applications/PPMA Calendar Connector.app")


def build(store: Store, data_dir: Path, address: str, poll_seconds: float = 30.0) -> FastAPI:
    """The connector's HTTP app: pairing routes, started and stopped with the server."""
    connector = Connector(store, StateFile(data_dir / "state.json"), poll_seconds=poll_seconds)
    pairing = Pairing(connector, data_dir, address)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await pairing.start()
        try:
            yield
        finally:
            await pairing.stop()

    app = FastAPI(title="PPMA connector: Calendar & Reminders (Mac)", lifespan=lifespan)
    app.include_router(pairing.router())
    app.state.pairing = pairing
    return app


def check(store: Store) -> dict[str, object]:
    """The ``--check`` report over the import window; reads only."""
    from datetime import UTC, datetime

    from ppma_eventkit.connector import FUTURE, PAST

    now = datetime.now(UTC)
    return store.check(now - PAST, now + FUTURE)


def install_app(args: argparse.Namespace) -> None:
    """Write the app bundle and open it: as the connector, or once with ``--check``.

    The bundle runs detached and writes to a log that a running connector shares, so with
    ``--check`` this opens a new instance with ``--args --check --report FILE``, waits for it to
    exit and prints that file. No file means the check failed: exit nonzero, pointing at the log.
    """
    from ppma_eventkit.bundle import make_bundle

    forwarded = [
        "--port",
        str(args.port),
        "--data-dir",
        str(args.data_dir.expanduser()),
        "--poll",
        str(args.poll),
    ]
    log = Path("~/Library/Logs/ppma-eventkit.log").expanduser()
    bundle = make_bundle(DEFAULT_APP.expanduser(), Path(sys.executable), forwarded, log)
    if not args.check:
        subprocess.run(["open", str(bundle)], check=True)
        print(f"Opened {bundle}; allow Calendar and Reminders when macOS asks. Log: {log}")
        return
    with tempfile.TemporaryDirectory(prefix="ppma-eventkit-check-") as scratch:
        report = Path(scratch) / "report.json"
        command = ["open", "-W", "-n", str(bundle), "--args", "--check", "--report", str(report)]
        subprocess.run(command, check=True)
        if not report.exists():
            sys.exit(f"The check did not finish; see {log}")
        print(report.read_text(encoding="utf-8"), end="", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(prog="ppma-eventkit", description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--poll", type=float, default=30.0, help="seconds between change checks")
    parser.add_argument("--fake", action="store_true", help="in-memory store, no calendar access")
    parser.add_argument(
        "--check",
        action="store_true",
        help="print what the connector can see (counts only), create nothing, and exit",
    )
    parser.add_argument(
        "--install-app",
        action="store_true",
        help=f"write {DEFAULT_APP} (needed for macOS's access prompt) and open it",
    )
    parser.add_argument("--report", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.install_app and args.fake:
        parser.error("--fake needs no app (no calendar access); run --check --fake instead")
    if args.install_app:
        install_app(args)
        return
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    store: Store
    if args.fake:
        store = FakeStore()
    else:
        from ppma_eventkit.macos import EventKitStore

        store = EventKitStore(create=not args.check)
    if args.check:
        text = json.dumps(check(store), indent=1) + "\n"
        if args.report is None:
            print(text, end="", flush=True)
        else:
            partial = args.report.with_suffix(".partial")
            partial.write_text(text, encoding="utf-8")
            partial.replace(args.report)
        return
    address = f"http://127.0.0.1:{args.port}"
    app = build(store, args.data_dir.expanduser(), address, args.poll)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
