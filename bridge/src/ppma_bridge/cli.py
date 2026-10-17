"""Run ppma-bridge as its own loopback process, including a parent-death shutdown seam."""

import argparse
import asyncio
import json
import os
import socket
import sys
import threading
from contextlib import suppress
from pathlib import Path

import uvicorn
from filelock import FileLock

from ppma_bridge.host import create_host
from ppma_bridge.local import LinkStore, discovery_root
from ppma_bridge.service import BridgeService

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
        listener = _listen(port)
        try:
            if announce:
                # Announced under the lock and before serving: the supervisor may connect the
                # moment it reads this, and the registry above must already belong to us.
                _announce(listener, announce)
            server = uvicorn.Server(
                uvicorn.Config(
                    create_host(service, key),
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
            try:
                await server.serve(sockets=[listener])
            finally:
                if watcher is not None:
                    watcher.cancel()
                    await asyncio.gather(watcher, return_exceptions=True)
        finally:
            listener.close()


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
    args = parser.parse_args()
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
