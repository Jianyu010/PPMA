"""``ppma-outlook``: run the connector on this PC, then link it from PPMA's *Link your apps*.

It serves the standard local pairing routes (the App SDK's ``NativePairing``) and senses Outlook
Calendar and Microsoft To Do through Microsoft Graph on a poll. ``--login`` signs in to Microsoft
once (the device-code flow; the token lives in the OS keyring); ``--fake`` runs on an in-memory
store (development and tests without an account); ``--no-dialogs`` never asks the user.
"""

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI
from ppma_bridge.sdk.dialogs import Asker, DesktopAsker, NullAsker

from ppma_outlook.auth import AuthError, TokenSource, device_login
from ppma_outlook.connector import FUTURE, PAST, Connector
from ppma_outlook.graph import GraphStore
from ppma_outlook.store import FakeStore, Store

logger = logging.getLogger(__name__)

DEFAULT_PORT = 8792
DEFAULT_DATA = Path("~/.local/share/ppma-outlook")


def _asker(no_dialogs: bool) -> Asker:
    """The PPMA desktop app's dialogs, or ``NullAsker`` with ``--no-dialogs``.

    There is no native Windows dialog in the SDK yet, so without the desktop app nobody answers:
    an asked command stays pending until it expires, which is the safe answer.
    """
    if no_dialogs:
        return NullAsker()
    return DesktopAsker(NullAsker())


def build(
    store: Store,
    data_dir: Path,
    address: str,
    poll_seconds: float = 30.0,
    asker: Asker | None = None,
) -> FastAPI:
    """The connector's HTTP app: pairing routes plus the sensing and dialog loops."""
    connector = Connector(store, data_dir, address, poll_seconds=poll_seconds, asker=asker)
    pairing = connector.pairing

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        tasks: list[asyncio.Task[None]] = []
        try:
            tasks.append(_watched(pairing.run(), "outlook-pairing"))
            await until_ready(pairing.ready, tasks[0])
            tasks.append(_watched(connector.run(), "outlook-connector"))
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            connector.close()
            await connector.placeholder.aclose()
            await store.aclose()

    app = FastAPI(title="PPMA connector: Calendar & To Do (Outlook)", lifespan=lifespan)
    app.include_router(pairing.router())
    app.state.pairing = pairing
    app.state.connector = connector
    return app


def _watched(work: Coroutine[Any, Any, None], name: str) -> asyncio.Task[None]:
    """Start ``work`` as a task whose unexpected end is logged, not silently lost."""

    def done(task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.error("%s stopped unexpectedly", name, exc_info=error)
        else:
            logger.error("%s stopped", name)

    task = asyncio.create_task(work, name=name)
    task.add_done_callback(done)
    return task


READY_TIMEOUT = 60.0
"""Seconds the pairing may take to advertise before startup fails: generous for a loaded machine,
still a clear failure for a pairing that will never be ready."""


async def until_ready(
    ready: asyncio.Event, pairing: asyncio.Task[None], timeout: float = READY_TIMEOUT
) -> None:
    """Wait for the pairing to be ready; fail startup if it stops first or takes too long."""
    waiting = asyncio.create_task(ready.wait())
    try:
        done, _ = await asyncio.wait(
            {waiting, pairing}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
    if ready.is_set():
        return
    if pairing in done:
        error = None if pairing.cancelled() else pairing.exception()
        raise RuntimeError("the pairing stopped before it was ready") from error
    raise TimeoutError(f"the pairing was not ready within {timeout:.0f} s")


async def check(store: Store) -> dict[str, object]:
    """The ``--check`` report over the import window; reads only."""
    now = datetime.now(UTC)
    return await store.check(now - PAST, now + FUTURE)


async def _report(store: Store) -> dict[str, object]:
    """The ``--check`` report, releasing the store's HTTP client on the way out."""
    try:
        return await check(store)
    finally:
        await store.aclose()


def login_command(args: argparse.Namespace) -> None:
    """``--login``: run the device-code flow once; the connector refreshes on its own after."""
    try:
        asyncio.run(device_login(print))
    except AuthError as error:
        sys.exit(str(error))
    print("Signed in to Microsoft; the connector can now reach this account's calendar and tasks.")


def main() -> None:
    parser = argparse.ArgumentParser(prog="ppma-outlook", description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--poll", type=float, default=30.0, help="seconds between change checks")
    parser.add_argument(
        "--login",
        action="store_true",
        help="sign in to Microsoft once (a code you enter at the verification page) and exit",
    )
    parser.add_argument("--fake", action="store_true", help="in-memory store, no Microsoft account")
    parser.add_argument(
        "--no-dialogs",
        action="store_true",
        help="never show a dialog; asked commands stay pending until they expire",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="print what the connector can see (counts only), create nothing, and exit",
    )
    parser.add_argument("--report", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.login and (args.check or args.fake):
        parser.error("--login only signs in; run it on its own")
    if args.login:
        login_command(args)
        return
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    store: Store = FakeStore() if args.fake else GraphStore(TokenSource())
    if args.check:
        try:
            report = asyncio.run(_report(store))
        except AuthError as error:
            sys.exit(str(error))
        text = json.dumps(report, indent=1) + "\n"
        if args.report is None:
            print(text, end="", flush=True)
        else:
            partial = args.report.with_suffix(".partial")
            partial.write_text(text, encoding="utf-8")
            partial.replace(args.report)
        return
    address = f"http://127.0.0.1:{args.port}"
    app = build(
        store,
        args.data_dir.expanduser(),
        address,
        args.poll,
        asker=_asker(args.no_dialogs),
    )
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
