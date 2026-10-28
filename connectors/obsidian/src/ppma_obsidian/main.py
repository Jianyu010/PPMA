"""Run Obsidian sensing, with writes only after explicit vault and write selection."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import APIRouter, Depends, FastAPI
from ppma_bridge.client import ContractClient
from ppma_bridge.local import DEFAULT_SPACE
from ppma_bridge.sdk import AppRuntime, app_data_dir
from ppma_bridge.sdk.dialogs import Asker, DesktopAsker, NullAsker
from ppma_bridge.sdk.pairing import NativePairing

from ppma_obsidian import __version__
from ppma_obsidian.connector import Connector
from ppma_obsidian.manifest import APP, manifest
from ppma_obsidian.scanner import DEFAULT_MAX_FILES, DEFAULT_MAX_NOTE_BYTES, ScanError, Scanner
from ppma_obsidian.tools import register as register_tools

DEFAULT_PORT = 8793
DEFAULT_POLL = 2.0
logger = logging.getLogger(__name__)


def _scanners(args: argparse.Namespace) -> list[Scanner]:
    """Validate explicit roots and build one bounded scanner per canonical vault."""
    if not args.vault:
        raise ValueError("select at least one vault with --vault PATH")
    scanners = [
        Scanner(
            root,
            max_files=args.max_files,
            max_note_bytes=args.max_note_bytes,
            include_excerpts=args.include_excerpts,
            excludes=tuple(args.exclude),
        )
        for root in args.vault
    ]
    if len({scanner.vault_id for scanner in scanners}) != len(scanners):
        raise ValueError("the same canonical vault was selected more than once")
    return scanners


def _asker(no_dialogs: bool) -> Asker:
    """The PPMA desktop app's dialogs, or ``NullAsker`` with ``--no-dialogs``.

    There is no native Windows dialog in the SDK, so a missing desktop app falls through to
    ``NullAsker`` rather than ``mac_asker()`` (``osascript`` does not exist here). Without an
    answerer the runtime refuses asked writes instead of parking them until their deadline
    (ADR-0045: an irreversible update is seeded above the cold-start ceiling, so it asks).
    """
    if no_dialogs:
        return NullAsker()
    return DesktopAsker(NullAsker())


def build(
    scanners: list[Scanner],
    data_dir: Path,
    address: str,
    *,
    poll_seconds: float = DEFAULT_POLL,
    allow_writes: bool = False,
    asker: Asker | None = None,
) -> FastAPI:
    """Build the loopback pairing app and its durable SDK runtime."""
    data_dir.mkdir(parents=True, exist_ok=True)
    active_manifest = manifest(allow_writes=allow_writes)
    active_asker: Asker = asker or NullAsker()
    # A runtime that cannot ask must know it: otherwise policy routes a below-threshold write to
    # ASKING and no surface can ever answer it, so the command waits out its deadline in silence.
    can_ask = not isinstance(active_asker, NullAsker)
    placeholder = ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space=DEFAULT_SPACE,
        app=APP,
        app_version=__version__,
        trust_env=False,
    )
    runtime = AppRuntime(active_manifest, placeholder, data_dir / "app.db", can_ask=can_ask)
    connector = Connector(runtime, scanners, poll_seconds=poll_seconds, asker=active_asker)
    if allow_writes:
        # An interrupted write leaves a hidden temp in the owner's vault; clear this
        # connector's own leftovers before accepting new ones (#1521 F7).
        for scanner in scanners:
            removed = scanner.sweep_temporary_files()
            if removed:
                logger.info("removed %d leftover Obsidian write temp file(s)", removed)
        register_tools(runtime, connector)
    pairing = NativePairing(
        runtime, active_manifest, data_dir / "app.db", address, kind="connector"
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        advert = asyncio.create_task(pairing.run(), name="obsidian-pairing")
        worker: asyncio.Task[None] | None = None
        dialogs: asyncio.Task[None] | None = None
        try:
            await asyncio.wait_for(pairing.ready.wait(), timeout=10)
            worker = asyncio.create_task(connector.run(), name="obsidian-scan")
            if can_ask:
                dialogs = asyncio.create_task(connector.confirm_loop(), name="obsidian-confirm")
            yield
        finally:
            running = [task for task in (worker, dialogs) if task is not None]
            for task in running:
                task.cancel()
            await asyncio.gather(*running, return_exceptions=True)
            advert.cancel()
            await asyncio.gather(advert, return_exceptions=True)
            runtime.close()
            await placeholder.aclose()

    mode = "writes enabled" if allow_writes else "read-only"
    app = FastAPI(title=f"PPMA connector: Obsidian ({mode})", lifespan=lifespan)
    app.include_router(pairing.router())
    status_router = APIRouter(dependencies=[Depends(pairing.guard)])

    @status_router.get("/_obsidian/status")
    async def status() -> dict[str, Any]:
        """Local, pairing-key-protected liveness and freshness; never returns note content."""
        return {
            "app": APP,
            "version": __version__,
            "writes_enabled": allow_writes,
            "linked": pairing.connection is not None,
            "connected": pairing.client is not None and pairing.client.stream_connected,
            "last_attempt_at": connector.last_attempt_at,
            "last_success_at": connector.last_success_at,
            "last_error": connector.last_error,
            "vaults": [
                {
                    "vault_id": vault_id,
                    **connector.last_counts.get(vault_id, {}),
                    "error": connector.last_errors.get(vault_id),
                }
                for vault_id in sorted(set(connector.last_counts) | set(connector.last_errors))
            ],
        }

    app.include_router(status_router)
    app.state.pairing = pairing
    app.state.connector = connector
    return app


def main() -> None:
    """Run a bounded local watcher; --check counts eligible files without starting the app."""
    parser = argparse.ArgumentParser(prog="ppma-obsidian", description=__doc__)
    parser.add_argument(
        "--vault",
        type=Path,
        action="append",
        default=[],
        metavar="PATH",
        help="explicitly approve a Markdown vault (repeatable; never auto-discovers vaults)",
    )
    parser.add_argument("--data-dir", type=Path, default=app_data_dir(APP))
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--poll", type=float, default=DEFAULT_POLL, help="seconds between scans")
    parser.add_argument("--max-files", type=int, default=DEFAULT_MAX_FILES)
    parser.add_argument("--max-note-bytes", type=int, default=DEFAULT_MAX_NOTE_BYTES)
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="additional exclusion-only path pattern (repeatable)",
    )
    parser.add_argument(
        "--include-excerpts",
        action="store_true",
        help="explicitly allow redacted excerpts up to 800 characters in note events",
    )
    parser.add_argument(
        "--allow-writes",
        action="store_true",
        help="explicitly expose bounded create/update tools; default is read-only",
    )
    parser.add_argument(
        "--no-dialogs",
        action="store_true",
        help="never ask; a write that needs approval is refused instead of waiting for an answer",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="count eligible Markdown files only; do not start, emit events, or contact a network",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        scanners = _scanners(args)
        if args.check:
            print(
                json.dumps(
                    {
                        "vaults": len(scanners),
                        "markdown_files": sum(scanner.count_markdown() for scanner in scanners),
                        "max_files_per_vault": args.max_files,
                        "max_note_bytes": args.max_note_bytes,
                        "include_excerpts": args.include_excerpts,
                    },
                    indent=2,
                )
            )
            return
        if args.poll <= 0:
            parser.error("--poll must be positive")
        address = f"http://127.0.0.1:{args.port}"
        uvicorn.run(
            build(
                scanners,
                args.data_dir.expanduser(),
                address,
                poll_seconds=args.poll,
                allow_writes=args.allow_writes,
                asker=_asker(args.no_dialogs),
            ),
            host="127.0.0.1",
            port=args.port,
            log_level="warning",
        )
    except (ValueError, OSError, ScanError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
