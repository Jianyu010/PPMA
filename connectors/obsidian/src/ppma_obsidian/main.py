"""Run Obsidian sensing, with writes only after explicit vault and write selection."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import APIRouter, Depends, FastAPI
from ppma_bridge.client import ContractClient
from ppma_bridge.local import DEFAULT_SPACE
from ppma_bridge.sdk import AppRuntime, app_data_dir
from ppma_bridge.sdk.confirmations import Confirmer
from ppma_bridge.sdk.dialogs import Asker, default_asker
from ppma_bridge.sdk.pairing import NativePairing

from ppma_obsidian import __version__, config
from ppma_obsidian.confirm import Describer
from ppma_obsidian.connector import Connector
from ppma_obsidian.manifest import APP, manifest
from ppma_obsidian.scanner import DEFAULT_MAX_FILES, DEFAULT_MAX_NOTE_BYTES, ScanError, Scanner
from ppma_obsidian.tools import register as register_tools
from ppma_obsidian.vaults import VaultList, folders_router

DEFAULT_PORT = 8793
DEFAULT_POLL = 2.0
logger = logging.getLogger(__name__)


def _scanner_factory(args: argparse.Namespace) -> config.ScannerFactory:
    """One bounded scanner per vault, with this run's limits and flags."""

    def make(root: Path) -> Scanner:
        return Scanner(
            root,
            max_files=args.max_files,
            max_note_bytes=args.max_note_bytes,
            include_excerpts=args.include_excerpts,
            excludes=tuple(args.exclude),
        )

    return make


def _select(args: argparse.Namespace, *, save: bool) -> list[Scanner]:
    """The vaults this run scans: the saved list plus every ``--vault`` (#1702).

    With ``save`` each ``--vault`` joins the saved list, validated exactly as PPMA's *Vaults* adds
    one (it exists, is a directory, is not selected twice, holds at most ``--max-files`` notes);
    a refused one stops the start. A saved vault that cannot be opened now is logged and not
    scanned this run; it stays in the list, so the owner can remove it from PPMA.
    """
    make = _scanner_factory(args)
    data_dir = args.data_dir.expanduser()
    scanners: dict[str, Scanner] = {}
    for root in config.load_vaults(data_dir):
        try:
            scanner = make(root)
        except ScanError as exc:
            logger.warning("saved vault %s is not scanned this run: %s", root, exc)
            continue
        scanners.setdefault(scanner.vault_id, scanner)
    for root in args.vault:
        scanner = make(root)  # a missing or non-directory --vault is refused here, as always
        if scanner.vault_id in scanners:
            continue  # saved already: not walked again, so a grown vault still starts (F6)
        if save:
            try:
                scanner = config.add_vault(data_dir, root, make).scanner
            except config.VaultError as exc:
                raise ValueError(str(exc)) from exc
        scanners[scanner.vault_id] = scanner
    if not scanners:
        raise ValueError(
            "select at least one vault with --vault PATH; once linked, add or remove vaults "
            "from PPMA's Configure app"
        )
    return list(scanners.values())


def _vault_status(connector: Connector) -> list[dict[str, Any]]:
    """Expose only explicitly selected vault labels, never roots or note content."""
    return [
        {
            "vault_id": vault_id,
            "vault_label": scanner.root.name or "selected vault",
            **connector.last_counts.get(vault_id, {}),
            "error": connector.last_errors.get(vault_id),
        }
        for vault_id, scanner in sorted(connector.scanners.items())
    ]


def build(
    scanners: list[Scanner],
    data_dir: Path,
    address: str,
    *,
    poll_seconds: float = DEFAULT_POLL,
    allow_writes: bool = False,
    asker: Asker | None = None,
    make_scanner: config.ScannerFactory | None = None,
) -> FastAPI:
    """Build the loopback pairing app and its durable SDK runtime.

    With ``allow_writes`` a write PPMA was not sure enough to run on its own waits for the owner,
    so the app also needs ``asker``: the SDK's confirmation loop shows each one through it (#1607).
    ``make_scanner`` builds the scanner of a vault PPMA adds later (#1702), with the same limits
    as ``scanners``; by default one with the connector's defaults.
    """
    if allow_writes and asker is None:
        raise ValueError("writes need an asker: an asked write would otherwise wait unseen")
    data_dir.mkdir(parents=True, exist_ok=True)
    active_manifest = manifest(
        allow_writes=allow_writes,
        vaults=[(scanner.vault_id, scanner.root.name) for scanner in scanners],
    )
    placeholder = ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space=DEFAULT_SPACE,
        app=APP,
        app_version=__version__,
        trust_env=False,
    )
    runtime = AppRuntime(active_manifest, placeholder, data_dir / "app.db")
    connector = Connector(runtime, scanners, poll_seconds=poll_seconds)
    confirmer: Confirmer | None = None
    if allow_writes and asker is not None:  # writes without an asker were refused above
        # An interrupted write leaves a hidden temp in the owner's vault; clear this
        # connector's own leftovers before accepting new ones (#1521 F7).
        for scanner in scanners:
            removed = scanner.sweep_temporary_files()
            if removed:
                logger.info("removed %d leftover Obsidian write temp file(s)", removed)
        writer = register_tools(runtime, connector)
        describer = Describer(writer)
        confirmer = Confirmer(runtime, asker, describe=describer, presented=describer.presented)
    pairing = NativePairing(
        runtime, active_manifest, data_dir / "app.db", address, kind="connector"
    )
    if confirmer is not None:
        pairing.confirmer = confirmer  # the Feed lists what the window asks (#1650)
    vaults = VaultList(
        data_dir,
        connector,
        make_scanner or (lambda root: Scanner(root)),
        pairing=pairing,
        allow_writes=allow_writes,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        advert = asyncio.create_task(pairing.run(), name="obsidian-pairing")
        workers: list[asyncio.Task[None]] = []
        try:
            await asyncio.wait_for(pairing.ready.wait(), timeout=10)
            workers.append(asyncio.create_task(connector.run(), name="obsidian-scan"))
            if confirmer is not None:
                workers.append(asyncio.create_task(confirmer.run(), name="obsidian-confirm"))
            yield
        finally:
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            advert.cancel()
            await asyncio.gather(advert, return_exceptions=True)
            runtime.close()
            await placeholder.aclose()

    mode = "writes enabled" if allow_writes else "read-only"
    app = FastAPI(title=f"PPMA connector: Obsidian ({mode})", lifespan=lifespan)
    app.include_router(pairing.router())
    app.include_router(folders_router(vaults, pairing.guard))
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
            "vaults": _vault_status(connector),
        }

    app.include_router(status_router)
    app.state.pairing = pairing
    app.state.connector = connector
    app.state.confirmer = confirmer
    app.state.vaults = vaults
    return app


def _agent_for(args: argparse.Namespace) -> Any:
    """The LaunchAgent for this command's limits and flags; the vaults are the saved list."""
    from ppma_obsidian import login

    return login.agent(
        Path(sys.executable),
        port=args.port,
        data_dir=Path(os.path.abspath(args.data_dir.expanduser())),
        poll=args.poll,
        max_files=args.max_files,
        max_note_bytes=args.max_note_bytes,
        excludes=args.exclude,
        include_excerpts=args.include_excerpts,
        allow_writes=args.allow_writes,
        no_dialogs=args.no_dialogs,
        log=login.LOG.expanduser(),
    )


def _migrate_saved_agent(parser: argparse.ArgumentParser, arguments: list[str]) -> Any:
    """Move the vaults an agent from #1686 names into the saved list; run it on that list.

    Each named vault that still opens is added (and stays if it was); one that does not is logged
    and left out, so the connector still starts at login on the vaults that remain.
    """
    saved_args = parser.parse_args(arguments)
    make = _scanner_factory(saved_args)
    data_dir = saved_args.data_dir.expanduser()
    for root in saved_args.vault:
        try:
            config.add_vault(data_dir, root, make)
        except config.VaultError as exc:
            logger.warning("saved vault %s was not kept: %s", root, exc)
    if not config.load_vaults(data_dir):
        raise ValueError(
            "none of the saved command's vaults can be opened; select one with --vault"
        )
    return _agent_for(saved_args)


def login_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    """``--login on|off|refresh``: run the selected vaults at every login on macOS.

    ``on`` adds every ``--vault`` to the saved list, saves this command's limits and flags as a
    LaunchAgent and starts it; the agent names no vault, so the list PPMA edits is the one the
    connector runs on at every login (#1702). ``refresh`` restarts the saved command on new code
    (an agent from #1686 that names its vaults first moves them into the saved list), or this one
    when vaults are given again; ``off`` stops the connector and removes the agent. The data
    directory and the link stay.
    """
    from ppma_bridge.sdk.login import LoginError

    from ppma_obsidian import login

    try:
        if args.login == "off":
            removed = login.turn_off()
            print("Stopped; it no longer starts at login." if removed else "It was not on.")
            return
        if args.login == "refresh" and not args.vault:
            agent = login.saved()
            if agent is None:
                print("Not set to start at login; nothing to refresh.")
                return
            if "--vault" in agent.arguments:
                agent = _migrate_saved_agent(parser, list(agent.arguments[3:]))
        else:
            _select(args, save=True)  # every vault must open before anything is written
            if args.poll <= 0:
                raise ValueError("--poll must be positive")
            agent = _agent_for(args)
        login.turn_on(agent)
    except LoginError as error:
        sys.exit(f"Could not set the connector to start at login: {error}")
    writes = "writes enabled" if "--allow-writes" in agent.arguments else "read-only"
    print(
        f"Started; it watches the selected vaults ({writes}) at every login, and PPMA's "
        f"Configure app adds or removes vaults. Stop with --login off. Log: {agent.log}"
    )


def main() -> None:
    """Run a bounded local watcher; --check counts eligible files without starting the app."""
    parser = argparse.ArgumentParser(prog="ppma-obsidian", description=__doc__)
    parser.add_argument(
        "--vault",
        type=Path,
        action="append",
        default=[],
        metavar="PATH",
        help="explicitly approve a Markdown vault and add it to the saved list (repeatable; "
        "never auto-discovers vaults; a linked PPMA's Configure app adds and removes vaults too)",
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
        help="never show a question window; an asked write then waits until it expires",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="count eligible Markdown files only; do not start, emit events, or contact a network",
    )
    parser.add_argument(
        "--login",
        choices=["on", "off", "refresh"],
        help="on: run this exact command at every login (macOS LaunchAgent); off: stop; "
        "refresh: restart the saved command if on",
    )
    args = parser.parse_args()
    if args.login and args.check:
        parser.error("--login and --check do not go together")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        if args.login:
            login_command(args, parser)
            return
        scanners = _select(args, save=not args.check)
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
                asker=default_asker(no_dialogs=args.no_dialogs) if args.allow_writes else None,
                make_scanner=_scanner_factory(args),
            ),
            host="127.0.0.1",
            port=args.port,
            log_level="warning",
        )
    except (ValueError, OSError, ScanError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
