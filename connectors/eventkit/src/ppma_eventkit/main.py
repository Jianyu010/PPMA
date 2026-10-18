"""``ppma-eventkit``: run the connector on this Mac, then link it from PPMA's *Link your apps*.

It serves the standard local pairing routes (the App SDK's ``NativePairing``) and senses Calendar
and Reminders on a poll. ``--fake`` runs on an in-memory store (for development and tests without
calendar access); ``--no-dialogs`` never asks the user.
"""

import argparse
import asyncio
import json
import logging
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI

from ppma_eventkit.connector import Connector
from ppma_eventkit.dialogs import Asker, NullAsker
from ppma_eventkit.store import FakeStore, Store

logger = logging.getLogger(__name__)

DEFAULT_PORT = 8790
DEFAULT_DATA = Path("~/.local/share/ppma-eventkit")
DEFAULT_APP = Path("~/Applications/PPMA Calendar Connector.app")


def _asker(no_dialogs: bool) -> Asker:
    """The native macOS dialogs, or ``NullAsker`` off macOS and with ``--no-dialogs``."""
    if no_dialogs or sys.platform != "darwin":
        return NullAsker()
    from ppma_eventkit.dialogs import MacAsker

    return MacAsker()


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
            tasks.append(_watched(pairing.run(), "eventkit-pairing"))
            await until_ready(pairing.ready, tasks[0])
            tasks.append(_watched(connector.run(), "eventkit-connector"))
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            connector.close()
            await connector.placeholder.aclose()

    app = FastAPI(title="PPMA connector: Calendar & Reminders (Mac)", lifespan=lifespan)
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
"""Seconds the pairing may take to advertise before startup fails: generous for a loaded machine
(macOS's Calendar prompt comes before startup, so it never counts here), still a clear failure
for a pairing that will never be ready."""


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


def check(store: Store) -> dict[str, object]:
    """The ``--check`` report over the import window; reads only."""
    from datetime import UTC, datetime

    from ppma_eventkit.connector import FUTURE, PAST

    now = datetime.now(UTC)
    return store.check(now - PAST, now + FUTURE)


def _forwarded(args: argparse.Namespace) -> list[str]:
    """The arguments the app bundle runs the connector with."""
    return [
        "--port",
        str(args.port),
        "--data-dir",
        str(args.data_dir.expanduser()),
        "--poll",
        str(args.poll),
    ]


def login_command(args: argparse.Namespace) -> None:
    """``--login on|off|refresh``: start the connector at login through its app bundle (#627).

    ``on`` writes the bundle and its LaunchAgent and (re)starts the connector; ``refresh`` does the
    same only when the agent is already installed (an upgrade uses it); ``off`` removes the agent
    and stops the connector. The data directory and the link are untouched either way.
    """
    from ppma_bridge.sdk.login import LoginError, installed

    from ppma_eventkit import login

    data_dir = args.data_dir.expanduser()
    log = login.LOG.expanduser()
    try:
        if args.login == "off":
            removed = login.turn_off(data_dir)
            print(
                "Stopped; it no longer starts at login."
                if removed
                else "It was not set to start at login."
            )
            return
        if args.login == "refresh" and not installed(login.LABEL):
            print("Not set to start at login; nothing to refresh.")
            return
        bundle = DEFAULT_APP.expanduser()
        login.turn_on(Path(sys.executable), _forwarded(args), data_dir, bundle=bundle, log=log)
    except LoginError as error:
        sys.exit(f"Could not set the connector to start at login: {error}")
    print(
        f"Started {bundle}; it starts at every login. "
        f"Allow Calendar and Reminders if macOS asks. Log: {log}"
    )


def install_app(args: argparse.Namespace) -> None:
    """Write the app bundle and open it: as the connector, or once with ``--check``.

    The bundle runs detached and writes to a log that a running connector shares, so with
    ``--check`` this opens a new instance with ``--args --check --report FILE``, waits for it to
    exit and prints that file. No file means the check failed: exit nonzero, pointing at the log.
    """
    from ppma_eventkit.bundle import make_bundle
    from ppma_eventkit.login import LOG

    log = LOG.expanduser()
    bundle = make_bundle(DEFAULT_APP.expanduser(), Path(sys.executable), _forwarded(args), log)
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
        "--no-dialogs",
        action="store_true",
        help="never show a dialog; asked commands stay pending until they expire",
    )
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
    parser.add_argument(
        "--login",
        choices=["on", "off", "refresh"],
        help="on: write the app and start it at every login (macOS LaunchAgent); "
        "off: stop it and no longer start it; refresh: restart it if it is on",
    )
    parser.add_argument("--report", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if (args.install_app or args.login) and args.fake:
        parser.error("--fake needs no app (no calendar access); run --check --fake instead")
    if args.login:
        if args.check or args.install_app:
            parser.error("--login runs on its own (it writes the app itself)")
        login_command(args)
        return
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
