"""Run Anki sensing, with confirmed card writes only after explicit write selection (#1002).

AnkiConnect is a local add-on: the connector speaks to it on loopback only and never reaches an
Anki sync service. Starting it is an explicit act — the selected decks are named on the command
line and card writes exist only with ``--allow-writes``. ``--check`` proves the add-on answers, the
API version is usable and the selected decks exist before the connector is left running, and it
names the PPMA status port when that port is already taken instead of silently moving to another.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import APIRouter, Depends, FastAPI
from ppma_bridge.client import ContractClient
from ppma_bridge.local import DEFAULT_SPACE, BridgeError, local_url
from ppma_bridge.sdk import AppRuntime, app_data_dir
from ppma_bridge.sdk.confirmations import Confirmer
from ppma_bridge.sdk.dialogs import Asker, default_asker
from ppma_bridge.sdk.pairing import NativePairing

from ppma_anki import __version__
from ppma_anki.client import AnkiConnect, AnkiRefused, AnkiUnavailable
from ppma_anki.connector import Connector, check_options, summary
from ppma_anki.manifest import APP, manifest
from ppma_anki.tools import register as register_tools

DEFAULT_PORT = 8794
DEFAULT_POLL = 5.0
DEFAULT_WINDOW_DAYS = 14
DEFAULT_LAPSE_THRESHOLD = 2
DEFAULT_MAX_REVIEWS = 500
GUIDANCE = (
    "Start Anki with the AnkiConnect add-on enabled, then pass --anki-url with the port it "
    "listens on. PPMA never changes the AnkiConnect port for you."
)
PORT_GUIDANCE = "Pass --port with a free loopback port; PPMA never moves its own port silently."
logger = logging.getLogger(__name__)


def _port(value: str) -> int:
    """Refuse a port outside 1-65535 in the parser, not as an OverflowError from a socket."""
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("--port must be a whole number") from None
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("--port must be between 1 and 65535")
    return port


def _port_free(port: int) -> bool:
    """Return whether a loopback status port can be bound right now."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


async def _probe(anki_url: str, decks: list[str], port: int) -> dict[str, Any]:
    """Check the add-on, its version and the selected decks without reading any card."""
    report: dict[str, Any] = {
        "anki_url": anki_url,
        "status_port": port,
        "status_port_free": _port_free(port),
        "selected_decks": decks,
    }
    try:
        client = AnkiConnect(anki_url)
    except AnkiUnavailable as exc:
        report.update(connected=False, error=str(exc), guidance=GUIDANCE)
        return report
    try:
        try:
            report["api_version"] = await client.version()
        except (AnkiUnavailable, AnkiRefused) as exc:
            report["connected"] = False
            report["error"] = str(exc)
            report["guidance"] = GUIDANCE
            return report
        names = await client.call("deckNames")
        if not isinstance(names, list):
            raise AnkiUnavailable("AnkiConnect did not answer with a deck list.")
        available = {str(name) for name in names}
        report["connected"] = True
        report["decks_available"] = len(available)
        report["missing_decks"] = [deck for deck in decks if deck not in available]
        if report["missing_decks"]:
            report["guidance"] = (
                "Check the deck names in Anki and repeat --deck with the exact spelling."
            )
        return report
    except (AnkiUnavailable, AnkiRefused) as exc:
        report["connected"] = False
        report["error"] = str(exc)
        report["guidance"] = GUIDANCE
        return report
    finally:
        await client.aclose()


def _decks(args: argparse.Namespace) -> list[str]:
    """Return the explicitly selected decks, refusing an empty or repeated selection."""
    decks = [deck for deck in args.deck if deck.strip()]
    if not decks:
        raise ValueError("select at least one deck with --deck NAME")
    if len(set(decks)) != len(decks):
        raise ValueError("the same deck was selected more than once")
    return decks


def build(
    decks: list[str],
    anki_url: str,
    data_dir: Path,
    address: str,
    *,
    poll_seconds: float = DEFAULT_POLL,
    window_days: int = DEFAULT_WINDOW_DAYS,
    lapse_threshold: int = DEFAULT_LAPSE_THRESHOLD,
    max_reviews: int = DEFAULT_MAX_REVIEWS,
    allow_writes: bool = False,
    asker: Asker | None = None,
) -> FastAPI:
    """Build the loopback pairing app and its durable SDK runtime.

    A card write always waits for the owner (``requires_confirmation``), so with
    ``allow_writes`` the app also needs ``asker``: the SDK's confirmation loop shows each one
    through it (#1607).
    """
    if allow_writes and asker is None:
        raise ValueError("writes need an asker: an asked write would otherwise wait unseen")
    data_dir.mkdir(parents=True, exist_ok=True)
    active_manifest = manifest(allow_writes=allow_writes)
    placeholder = ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space=DEFAULT_SPACE,
        app=APP,
        app_version=__version__,
        trust_env=False,
    )
    runtime = AppRuntime(active_manifest, placeholder, data_dir / "app.db")
    client = AnkiConnect(anki_url)
    connector = Connector(
        runtime,
        client,
        decks,
        poll_seconds=poll_seconds,
        window_days=window_days,
        lapse_threshold=lapse_threshold,
        max_reviews=max_reviews,
    )
    register_tools(runtime, connector, allow_writes=allow_writes)
    confirmer = Confirmer(runtime, asker) if allow_writes and asker is not None else None
    pairing = NativePairing(
        runtime, active_manifest, data_dir / "app.db", address, kind="connector"
    )
    if confirmer is not None:
        pairing.confirmer = confirmer  # the Feed lists what the window asks (#1650)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        advert = asyncio.create_task(pairing.run(), name="anki-pairing")
        workers: list[asyncio.Task[None]] = []
        try:
            await asyncio.wait_for(pairing.ready.wait(), timeout=10)
            workers.append(asyncio.create_task(connector.run(), name="anki-poll"))
            if confirmer is not None:
                workers.append(asyncio.create_task(confirmer.run(), name="anki-confirm"))
            yield
        finally:
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            advert.cancel()
            await asyncio.gather(advert, return_exceptions=True)
            runtime.close()
            await client.aclose()
            await placeholder.aclose()

    mode = "writes enabled" if allow_writes else "read-only"
    app = FastAPI(title=f"PPMA connector: Anki ({mode})", lifespan=lifespan)
    app.include_router(pairing.router())
    status_router = APIRouter(dependencies=[Depends(pairing.guard)])

    @status_router.get("/_anki/status")
    async def status() -> dict[str, Any]:
        """Local, pairing-key-protected liveness; never returns card text or note fields."""
        return {
            "app": APP,
            "version": __version__,
            "writes_enabled": allow_writes,
            "linked": pairing.connection is not None,
            "connected": pairing.client is not None and pairing.client.stream_connected,
            **summary(connector),
        }

    app.include_router(status_router)
    app.state.pairing = pairing
    app.state.connector = connector
    app.state.confirmer = confirmer
    return app


def main() -> None:
    """Run the connector; --check proves the add-on and the decks before anything is sensed."""
    parser = argparse.ArgumentParser(prog="ppma-anki", description=__doc__)
    parser.add_argument(
        "--deck",
        action="append",
        default=[],
        metavar="NAME",
        help="explicitly select a deck by its exact Anki name (repeatable; never all decks)",
    )
    parser.add_argument(
        "--anki-url",
        default="http://127.0.0.1:8765",
        help="loopback URL of the AnkiConnect add-on; PPMA never changes Anki's port",
    )
    parser.add_argument("--data-dir", type=Path, default=app_data_dir(APP))
    parser.add_argument("--port", type=_port, default=DEFAULT_PORT)
    parser.add_argument("--poll", type=float, default=DEFAULT_POLL, help="seconds between reads")
    parser.add_argument("--window-days", type=int, default=DEFAULT_WINDOW_DAYS)
    parser.add_argument("--lapse-threshold", type=int, default=DEFAULT_LAPSE_THRESHOLD)
    parser.add_argument("--max-reviews", type=int, default=DEFAULT_MAX_REVIEWS)
    parser.add_argument(
        "--allow-writes",
        action="store_true",
        help="explicitly expose the confirmed card-write tool; default is read-only",
    )
    parser.add_argument(
        "--no-dialogs",
        action="store_true",
        help="never show a question window; a card write then waits until it expires",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="check AnkiConnect, its API version, the selected decks and the status port only",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        decks = _decks(args)
        if args.check:
            print(
                json.dumps(
                    asyncio.run(_probe(args.anki_url, decks, args.port)),
                    indent=2,
                )
            )
            return
        if args.poll <= 0:
            parser.error("--poll must be positive")
        check_options(
            poll_seconds=args.poll,
            window_days=args.window_days,
            lapse_threshold=args.lapse_threshold,
            max_reviews=args.max_reviews,
        )
        try:
            local_url(args.anki_url)
        except BridgeError as exc:
            parser.error(f"{exc} {GUIDANCE}")
        # The connector checks its bounds; a bad value is a usage error, not a traceback.
        app = build(
            decks,
            args.anki_url,
            args.data_dir.expanduser(),
            f"http://127.0.0.1:{args.port}",
            poll_seconds=args.poll,
            window_days=args.window_days,
            lapse_threshold=args.lapse_threshold,
            max_reviews=args.max_reviews,
            allow_writes=args.allow_writes,
            asker=default_asker(no_dialogs=args.no_dialogs) if args.allow_writes else None,
        )
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    except OSError as exc:
        parser.error(f"{exc}. {PORT_GUIDANCE}")
    except (ValueError, AnkiUnavailable) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
