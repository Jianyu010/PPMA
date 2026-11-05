"""Run Strava sensing, read-only, with OAuth through the bridge vault (#2322).

Strava is a pure sensor: the connector reads activities, never writes them. Starting it is
an explicit act — the owner passes ``--token`` or lets the bridge vault supply one.
``--check`` proves the token works and names the athlete before the connector is left running.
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
from ppma_bridge.local import DEFAULT_SPACE
from ppma_bridge.sdk import AppRuntime, app_data_dir
from ppma_bridge.sdk.pairing import NativePairing

from ppma_strava import __version__
from ppma_strava.client import StravaClient, StravaError, StravaTokenExpired, StravaUnavailable
from ppma_strava.connector import Connector, check_options, summary
from ppma_strava.manifest import APP, manifest
from ppma_strava.tools import register as register_tools

DEFAULT_PORT = 8795
DEFAULT_POLL = 60.0
DEFAULT_BACKFILL_DAYS = 30
DEFAULT_MAX_ACTIVITIES = 50
GUIDANCE = (
    "Connect your Strava account through the PPMA bridge; the vault holds the token. "
    "Pass --token to override for one run."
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


class _StaticToken:
    """A trivial token provider for --token; the bridge vault supplies a real one otherwise."""

    def __init__(self, token: str) -> None:
        self._token = token

    def __call__(self) -> str:
        return self._token


async def _probe(token: str, base_url: str, port: int) -> dict[str, Any]:
    """Check the token and name the athlete without reading any activity."""
    report: dict[str, Any] = {
        "strava_url": base_url,
        "status_port": port,
        "status_port_free": _port_free(port),
    }
    client = StravaClient(base_url=base_url)
    try:
        athlete = await client.get_athlete(token)
    except StravaTokenExpired:
        report.update(connected=False, error="token expired", guidance=GUIDANCE)
        return report
    except StravaUnavailable as exc:
        report.update(connected=False, error=str(exc), guidance=GUIDANCE)
        return report
    report["connected"] = True
    report["athlete_id"] = athlete.get("athlete_id")
    report["athlete_name"] = athlete.get("name")
    return report


def build(
    token: str,
    data_dir: Path,
    address: str,
    *,
    base_url: str = "https://www.strava.com/api/v3",
    poll_seconds: float = DEFAULT_POLL,
    backfill_days: int = DEFAULT_BACKFILL_DAYS,
    max_activities: int = DEFAULT_MAX_ACTIVITIES,
) -> FastAPI:
    """Build the loopback pairing app and its durable SDK runtime."""
    data_dir.mkdir(parents=True, exist_ok=True)
    active_manifest = manifest()
    placeholder = ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space=DEFAULT_SPACE,
        app=APP,
        app_version=__version__,
        trust_env=False,
    )
    runtime = AppRuntime(active_manifest, placeholder, data_dir / "app.db")
    client = StravaClient(base_url=base_url)
    connector = Connector(
        runtime,
        client,
        _StaticToken(token),
        poll_seconds=poll_seconds,
        backfill_days=backfill_days,
        max_activities=max_activities,
    )
    register_tools(runtime, connector)
    pairing = NativePairing(
        runtime, active_manifest, data_dir / "app.db", address, kind="connector"
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        advert = asyncio.create_task(pairing.run(), name="strava-pairing")
        worker: asyncio.Task[None] | None = None
        try:
            await asyncio.wait_for(pairing.ready.wait(), timeout=10)
            worker = asyncio.create_task(connector.run(), name="strava-poll")
            yield
        finally:
            if worker is not None:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
            advert.cancel()
            await asyncio.gather(advert, return_exceptions=True)
            runtime.close()
            await placeholder.aclose()

    app = FastAPI(title="PPMA connector: Strava (read-only)", lifespan=lifespan)
    app.include_router(pairing.router())
    status_router = APIRouter(dependencies=[Depends(pairing.guard)])

    @status_router.get("/_strava/status")
    async def status() -> dict[str, Any]:
        """Local, pairing-key-protected liveness; never returns tokens or athlete names."""
        return {
            "app": APP,
            "version": __version__,
            "linked": pairing.connection is not None,
            "connected": pairing.client is not None and pairing.client.stream_connected,
            **summary(connector),
        }

    app.include_router(status_router)
    app.state.pairing = pairing
    app.state.connector = connector
    return app


def main() -> None:
    """Run the connector; --check proves the token before anything is sensed."""
    parser = argparse.ArgumentParser(prog="ppma-strava", description=__doc__)
    parser.add_argument(
        "--token",
        required=True,
        metavar="TOKEN",
        help="Strava OAuth token; the bridge vault supplies one in production",
    )
    parser.add_argument(
        "--strava-url",
        default="https://www.strava.com/api/v3",
        help="Strava API base URL; override for a fake upstream in tests",
    )
    parser.add_argument("--data-dir", type=Path, default=app_data_dir(APP))
    parser.add_argument("--port", type=_port, default=DEFAULT_PORT)
    parser.add_argument("--poll", type=float, default=DEFAULT_POLL, help="seconds between reads")
    parser.add_argument("--backfill-days", type=int, default=DEFAULT_BACKFILL_DAYS)
    parser.add_argument("--max-activities", type=int, default=DEFAULT_MAX_ACTIVITIES)
    parser.add_argument(
        "--check",
        action="store_true",
        help="check the token and name the athlete only",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        if args.check:
            print(
                json.dumps(
                    asyncio.run(_probe(args.token, args.strava_url, args.port)),
                    indent=2,
                )
            )
            return
        if args.poll <= 0:
            parser.error("--poll must be positive")
        check_options(
            poll_seconds=args.poll,
            backfill_days=args.backfill_days,
            max_activities=args.max_activities,
        )
        app = build(
            args.token,
            args.data_dir.expanduser(),
            f"http://127.0.0.1:{args.port}",
            base_url=args.strava_url,
            poll_seconds=args.poll,
            backfill_days=args.backfill_days,
            max_activities=args.max_activities,
        )
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    except OSError as exc:
        parser.error(f"{exc}. {PORT_GUIDANCE}")
    except (ValueError, StravaError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
