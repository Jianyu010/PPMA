"""Run ppma-bridge as its own loopback process, including a parent-death shutdown seam."""

import argparse
import asyncio
import json
import logging
import os
import socket
import sys
import threading
import webbrowser
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from ppma_bridge.host import create_host
from ppma_bridge.local import LinkStore, discovery_root
from ppma_bridge.sdk.dialogs import default_asker
from ppma_bridge.service import BridgeService

if TYPE_CHECKING:
    from ppma_bridge.connector_install import Installer

logger = logging.getLogger(__name__)

ANNOUNCE_ENV = "PPMA_BRIDGE_ANNOUNCE"
"""The per-start token the supervisor sets, and the announcement below echoes back."""


def _listen(port: int) -> socket.socket:
    """Bind the loopback socket here and keep holding it, so nobody else answers on this port.

    ``port`` 0 lets the kernel choose it; the port actually bound is what the supervisor is told.
    No ``SO_REUSEADDR``: on Windows it would also let another process bind the port this Bridge
    is already serving.
    """
    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", port))
        sock.listen(128)
    except OSError:
        sock.close()
        raise
    return sock


def _announce(sock: socket.socket, token: str) -> None:
    """Tell the supervisor which port this process holds, over the pipe only it can read."""
    said = {"protocol": 1, "port": int(sock.getsockname()[1]), "announce": token}
    os.write(sys.stdout.fileno(), (json.dumps(said) + "\n").encode("utf-8"))


async def serve(
    directory: Path,
    port: int,
    key: str,
    *,
    parent_stdin: bool,
    legacy: Path | None,
    announce: str = "",
) -> None:
    """Own one link registry per Bridge data directory; no third-party credentials enter PPMA."""
    import uvicorn
    from filelock import FileLock

    from ppma_bridge.accounts import Accounts
    from ppma_bridge.catalog import Catalog
    from ppma_bridge.connector_download import Downloads
    from ppma_bridge.connector_install import Installer

    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with FileLock(directory / "host.lock", timeout=0):
        path = directory / "links.json"
        service = BridgeService(path, discovery_root())
        # Before the catalog discovers anything: an upgrade brings added connectors to the wheels
        # the new version ships (#543). GitHub is asked only once the bridge is serving: the
        # supervisor waits a few seconds for the announcement, and a download may take longer.
        installer = Installer(directory, downloads=Downloads.for_install(directory))
        installer.reconcile(remote=False)
        if not path.exists() and legacy is not None and legacy.is_file():
            # Native metadata contains no bearer tokens. Copy only validated records and
            # leave the previous install's file intact so a rollback keeps working.
            old = LinkStore(legacy)
            service.store.save(old.links)
            service.store.links = old.links
        accounts = Accounts(directory)
        listener = _listen(port)
        try:
            if announce:
                # Announced under the lock and before serving: the supervisor may connect the
                # moment it reads this, and the registry above must already belong to us.
                _announce(listener, announce)
            server = uvicorn.Server(
                uvicorn.Config(
                    create_host(service, key, installer=installer, accounts=accounts),
                    log_level="warning",
                    access_log=False,
                )
            )

            async def parent_closed() -> None:
                # A daemon thread, not ``asyncio.to_thread``: cancelling a task does not cancel the
                # thread it waits on, and ``asyncio.run`` joins the default executor on the way out,
                # so a read left blocked on the pipe would hold this process open after ``serve``
                # returned. Nothing joins a daemon thread, so exit never waits for the parent.
                #
                # It reads the descriptor rather than ``sys.stdin.buffer``: interpreter shutdown
                # closes the buffered streams while this thread still holds that buffer's lock and
                # aborts the process (``_enter_buffered_busy``). ``os.read`` holds no such lock.
                loop = asyncio.get_running_loop()
                closed = asyncio.Event()

                def watch() -> None:
                    with suppress(Exception):
                        # Returns at EOF; a closed pipe raises instead.
                        os.read(sys.stdin.fileno(), 1)
                    with suppress(RuntimeError):
                        loop.call_soon_threadsafe(closed.set)

                threading.Thread(target=watch, name="parent-stdin", daemon=True).start()
                await closed.wait()
                server.should_exit = True

            watcher = asyncio.create_task(parent_closed()) if parent_stdin else None
            connectors = asyncio.create_task(Catalog(directory, asker=default_asker()).run())
            # Downloaded copies built for the previous version, from this version's release; the
            # catalog finds them on its next scan. A daemon thread, so a slow GitHub never holds
            # up shutdown (``asyncio.to_thread`` would be joined on the way out).
            threading.Thread(
                target=_reconcile, args=(installer,), name="downloads", daemon=True
            ).start()
            try:
                await server.serve(sockets=[listener])
            finally:
                connectors.cancel()
                await asyncio.gather(connectors, return_exceptions=True)
                await accounts.close()
                if watcher is not None:
                    watcher.cancel()
                    await asyncio.gather(watcher, return_exceptions=True)
        finally:
            listener.close()


def _reconcile(installer: "Installer") -> None:
    try:
        installer.reconcile()
    except Exception:  # a background pass: the bridge keeps serving with what it has
        logger.exception("Updating downloaded connectors failed.")


def main() -> int:
    """Standalone host; management uses a separate per-process credential, never an app token."""
    parser = argparse.ArgumentParser(prog="ppma-bridge")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("serve")
    command.add_argument(
        "--port", type=int, default=8787, help="0 binds an ephemeral port and announces it"
    )
    command.add_argument("--data-dir", type=Path, default=Path("~/.local/share/ppma-bridge"))
    command.add_argument("--parent-stdin", action="store_true", help=argparse.SUPPRESS)
    command.add_argument("--legacy-links", type=Path, help=argparse.SUPPRESS)
    connect = commands.add_parser("connect", help="Authorize and enable one test-account connector")
    connect.add_argument("app", choices=("gcal", "gmail"))
    connect.add_argument("--account", required=True, help="Local name for this test account")
    connect.add_argument(
        "--client-json", required=True, type=Path, help="Google Desktop OAuth client file"
    )
    connect.add_argument("--test-account", action="store_true", required=True)
    connect.add_argument("--data-dir", type=Path, default=Path("~/.local/share/ppma-bridge"))
    connect.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if args.command == "connect":
        from ppma_bridge.catalog import configure
        from ppma_bridge.connector_install import Installer
        from ppma_bridge.connector_registry import definitions
        from ppma_bridge.connector_specs import ConnectorSpec, oauth_account
        from ppma_bridge.google.auth import AuthorizationError
        from ppma_bridge.google.oauth import authorize
        from ppma_bridge.google.transport import ProxyConfigError
        from ppma_bridge.vault import Vault, VaultError

        directory = args.data_dir.expanduser().resolve()
        Installer(directory).activate()
        installed = definitions()
        if args.app not in installed:
            parser.error("This connector is not available in this build.")
        try:
            spec = ConnectorSpec(account=args.account, test_account=True)
            vault = Vault(directory / "vault")
            browser = print if args.no_browser else webbrowser.open
            asyncio.run(
                authorize(
                    args.client_json,
                    vault,
                    oauth_account(spec.account, args.app),
                    installed[args.app].scope,
                    test_account=args.test_account,
                    browser=browser,
                )
            )
            configure(directory, args.app, spec)
        except (AuthorizationError, VaultError, ProxyConfigError) as exc:
            parser.error(str(exc))
        except ValueError:
            parser.error("Invalid connector configuration; check the account name and options.")
        print("Test account authorized. Link the connector in PPMA's Apps settings.")
        return 0
    key = os.environ.get("PPMA_BRIDGE_TOKEN", "")
    if len(key) < 32:
        parser.error("set PPMA_BRIDGE_TOKEN to a management credential of at least 32 characters")
    asyncio.run(
        serve(
            args.data_dir.expanduser().resolve(),
            args.port,
            key,
            parent_stdin=args.parent_stdin,
            legacy=args.legacy_links,
            # Absent for a standalone host: nobody is there to read the announcement.
            announce=os.environ.get(ANNOUNCE_ENV, ""),
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
