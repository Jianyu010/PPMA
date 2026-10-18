"""``ppma-notify``: PPMA's voice on this Mac, then link it from PPMA's *Link your apps* (#548).

The connector serves only the SDK's local pairing routes on loopback. Link it in PPMA's GUI like a
native app; the runtime starts when PPMA hands it a token. ``--no-dialogs`` never shows a dialog
(notifications are logged, questions are left unanswered) — useful for development.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from ppma_bridge.client import ContractClient
from ppma_bridge.local import DEFAULT_SPACE
from ppma_bridge.sdk import AppRuntime, SystemClock, app_data_dir
from ppma_bridge.sdk.dialogs import Asker, NullAsker, mac_asker

from ppma_notify.app import NotifyApp
from ppma_notify.manifest import APP, MANIFEST
from ppma_notify.pairing import NotifyPairing

DEFAULT_PORT = 8792
"""eventkit uses 8790 and code 8791, so all three can run on one Mac."""
PLACEHOLDER_URL = "http://127.0.0.1:8765"
LOOPBACK = "127.0.0.1"


def build(data_dir: Path, address: str, *, dialogs: bool = True) -> FastAPI:
    """The connector's HTTP app: pairing routes, the ask loop and the runtime, on one process."""
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    placeholder = ContractClient(
        PLACEHOLDER_URL,
        "unpaired",
        space=DEFAULT_SPACE,
        app=APP,
        app_version=MANIFEST.version,
        trust_env=False,
    )
    runtime = AppRuntime(MANIFEST, placeholder, data_dir / "app.db")
    asker: Asker = mac_asker() if dialogs and sys.platform == "darwin" else NullAsker()
    notify = NotifyApp(runtime, asker, data_dir, SystemClock())
    pairing = NotifyPairing(runtime, MANIFEST, data_dir / "app.db", address, kind="connector")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        pairing_task = asyncio.create_task(pairing.run(), name="notify-pairing")
        try:
            await pairing.ready.wait()
            loop = asyncio.create_task(notify.run(), name="notify-ask-loop")
            try:
                yield
            finally:
                loop.cancel()
                await asyncio.gather(loop, return_exceptions=True)
        finally:
            pairing_task.cancel()
            await asyncio.gather(pairing_task, return_exceptions=True)
            runtime.close()
            await placeholder.aclose()

    app = FastAPI(title="PPMA connector: Notifications (Mac)", lifespan=lifespan)
    app.include_router(pairing.router())
    app.state.pairing = pairing
    return app


def main() -> None:
    """Parse arguments and serve the pairing routes on loopback until stopped."""
    parser = argparse.ArgumentParser(prog="ppma-notify", description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument(
        "--no-dialogs", action="store_true", help="never show a dialog; log notifications only"
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    data_dir = (args.data_dir or app_data_dir(APP)).expanduser()
    address = f"http://{LOOPBACK}:{args.port}"
    app = build(data_dir, address, dialogs=not args.no_dialogs)
    uvicorn.run(app, host=LOOPBACK, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
