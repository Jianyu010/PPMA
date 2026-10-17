"""Run ppma-bridge as its own loopback process, including a parent-death shutdown seam."""

import argparse
import asyncio
import os
import sys
import webbrowser
from pathlib import Path

from ppma_bridge.host import create_host
from ppma_bridge.local import LinkStore, discovery_root
from ppma_bridge.service import BridgeService


async def serve(
    directory: Path, port: int, key: str, *, parent_stdin: bool, legacy: Path | None
) -> None:
    """Own one link registry per Bridge data directory; no third-party credentials enter PPMA."""
    import uvicorn
    from filelock import FileLock

    from ppma_bridge.catalog import Catalog

    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with FileLock(directory / "host.lock", timeout=0):
        path = directory / "links.json"
        service = BridgeService(path, discovery_root())
        if not path.exists() and legacy is not None and legacy.is_file():
            # Native metadata contains no bearer tokens. Copy only validated records and
            # leave the previous install's file intact so a rollback keeps working.
            old = LinkStore(legacy)
            service.store.save(old.links)
            service.store.links = old.links
        server = uvicorn.Server(
            uvicorn.Config(
                create_host(service, key),
                host="127.0.0.1",
                port=port,
                log_level="warning",
                access_log=False,
            )
        )

        async def parent_closed() -> None:
            await asyncio.to_thread(sys.stdin.buffer.read, 1)
            server.should_exit = True

        watcher = asyncio.create_task(parent_closed()) if parent_stdin else None
        connectors = asyncio.create_task(Catalog(directory).run())
        try:
            await server.serve()
        finally:
            connectors.cancel()
            await asyncio.gather(connectors, return_exceptions=True)
            if watcher is not None:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)


def main() -> int:
    """Standalone host; management uses a separate per-process credential, never an app token."""
    parser = argparse.ArgumentParser(prog="ppma-bridge")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("serve")
    command.add_argument("--port", type=int, default=8787)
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
        from ppma_bridge.connector_registry import definitions
        from ppma_bridge.connector_specs import ConnectorSpec, oauth_account
        from ppma_bridge.google.auth import AuthorizationError
        from ppma_bridge.google.oauth import authorize
        from ppma_bridge.vault import Vault, VaultError

        installed = definitions()
        if args.app not in installed:
            parser.error("This connector is not available in this build.")
        try:
            spec = ConnectorSpec(account=args.account, test_account=True)
            directory = args.data_dir.expanduser().resolve()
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
        except (AuthorizationError, VaultError) as exc:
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
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
