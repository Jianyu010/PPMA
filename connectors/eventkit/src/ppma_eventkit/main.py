"""``ppma-eventkit``: run the connector on this Mac, then link it from PPMA's *Link your apps*.

It serves only the local pairing routes. ``--fake`` runs on an in-memory store (for development
and tests without calendar access).
"""

import argparse
import json
import logging
import subprocess
import sys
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


def main() -> None:
    parser = argparse.ArgumentParser(prog="ppma-eventkit", description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--poll", type=float, default=30.0, help="seconds between change checks")
    parser.add_argument("--fake", action="store_true", help="in-memory store, no calendar access")
    parser.add_argument(
        "--check",
        action="store_true",
        help="print what the connector can see (counts only) and exit",
    )
    parser.add_argument(
        "--install-app",
        action="store_true",
        help=f"write {DEFAULT_APP} (needed for macOS's access prompt) and open it",
    )
    args = parser.parse_args()
    if args.check and args.fake:
        parser.error("--check reports what macOS lets this app see; it cannot run with --fake")
    if args.install_app:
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
        subprocess.run(["open", str(bundle)], check=True)
        print(f"Opened {bundle}; allow Calendar and Reminders when macOS asks. Log: {log}")
        return
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    store: Store
    if args.fake:
        store = FakeStore()
    else:
        from ppma_eventkit.macos import EventKitStore

        store = EventKitStore()
        if args.check:
            from datetime import UTC, datetime

            from ppma_eventkit.connector import FUTURE, PAST

            now = datetime.now(UTC)
            print(json.dumps(store.check(now - PAST, now + FUTURE), indent=1), flush=True)
            return
    address = f"http://127.0.0.1:{args.port}"
    app = build(store, args.data_dir.expanduser(), address, args.poll)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
