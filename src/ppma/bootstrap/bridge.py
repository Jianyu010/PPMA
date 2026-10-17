"""Supervise a separate Bridge over authenticated loopback HTTP; never import its package."""

import asyncio
import os
import secrets
import socket
import subprocess
import sys
import tempfile
from contextlib import suppress
from pathlib import Path

import httpx

from ppma.api.bridge_proxy import BridgeError, local_url

START_ATTEMPTS = 3
"""Startup tries: the port this parent reserved can be taken before the child binds it."""

START_TIMEOUT = 10
"""Wall seconds one attempt may spend waiting for the child's health endpoint."""


def _reserve_port() -> int:
    """A free loopback port; the child re-binds it, which is why startup can be retried."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class BridgeProcess:
    """Lazy, one child per PPMA instance; the parent pipe ends it if PPMA crashes."""

    def __init__(self, data_dir: Path | None) -> None:
        self.data_dir = data_dir
        self._temporary: tempfile.TemporaryDirectory[str] | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._url = ""
        self._key = ""
        self._lock = asyncio.Lock()

    async def endpoint(self) -> tuple[str, str]:
        """Start only when the local Apps UI is used; ordinary API tests need no daemon."""
        async with self._lock:
            external = os.environ.get("PPMA_BRIDGE_URL")
            if external:
                url = local_url(external)
                key = os.environ.get("PPMA_BRIDGE_TOKEN", "")
                if len(key) < 32:
                    raise BridgeError("The external Bridge needs PPMA_BRIDGE_TOKEN.", 503)
                try:
                    async with httpx.AsyncClient(trust_env=False, timeout=2) as client:
                        check = await client.get(
                            url + "/health",
                            headers={
                                "Authorization": f"Bearer {key}",
                            },
                        )
                        if check.status_code == 200 and check.json() == {"protocol": 1}:
                            return url, key
                except (httpx.HTTPError, ValueError):
                    pass
                raise BridgeError("The configured external Bridge is unavailable.", 503)
            if self._process is not None and self._process.returncode is None:
                return self._url, self._key
            if self.data_dir is None:
                if self._temporary is None:
                    self._temporary = tempfile.TemporaryDirectory(prefix="ppma-fake-bridge-")
                directory = Path(self._temporary.name)
                legacy = None
            else:
                directory = self.data_dir.with_name(self.data_dir.name + "-bridge")
                legacy = self.data_dir / "bridge" / "links.json"
            allowed = {
                "PATH",
                "SYSTEMROOT",
                "WINDIR",
                "USERPROFILE",
                "APPDATA",
                "LOCALAPPDATA",
                "TEMP",
                "TMP",
                "HOME",
                "LANG",
                "LC_ALL",
                "PPMA_NATIVE_DIR",
                "HTTP_PROXY",
                "HTTPS_PROXY",
                "ALL_PROXY",
                "NO_PROXY",
                "SSL_CERT_FILE",
                "SSL_CERT_DIR",
            }
            env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
            env["PYTHONUTF8"] = "1"
            for attempt in range(START_ATTEMPTS):
                # A port reserved by binding it and closing the socket is free again immediately,
                # so another process can take it before the child binds. A child that already
                # exited therefore starts again on a fresh port; one that is alive but silent, or
                # the last attempt, is reported as the failure it looks like.
                port = _reserve_port()
                self._url = f"http://127.0.0.1:{port}"
                self._key = secrets.token_urlsafe(32)
                env["PPMA_BRIDGE_TOKEN"] = self._key
                args = [
                    sys.executable,
                    "-m",
                    "ppma_bridge.cli",
                    "serve",
                    "--port",
                    str(port),
                    "--data-dir",
                    str(directory),
                    "--parent-stdin",
                ]
                if legacy is not None:
                    args += ["--legacy-links", str(legacy)]
                started = False
                try:
                    self._process = await asyncio.create_subprocess_exec(
                        *args,
                        env=env,
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    started = await self._healthy(self._process)
                except (OSError, TimeoutError):
                    pass
                if started:
                    return self._url, self._key
                exited = self._process is not None and self._process.returncode is not None
                await self.close()
                if not exited or attempt == START_ATTEMPTS - 1:
                    break
            raise BridgeError("The separate Bridge process could not start.", 503)

    async def _healthy(self, child: asyncio.subprocess.Process) -> bool:
        """Whether the child answers its health endpoint before this attempt gives up."""
        async with httpx.AsyncClient(trust_env=False, timeout=0.5) as client:
            async with asyncio.timeout(START_TIMEOUT):
                while child.returncode is None:
                    try:
                        response = await client.get(
                            self._url + "/health",
                            headers={
                                "Authorization": f"Bearer {self._key}",
                            },
                        )
                        if response.status_code == 200 and response.json() == {"protocol": 1}:
                            return True
                    except (httpx.HTTPError, ValueError):
                        pass
                    await asyncio.sleep(0.05)
        return False

    async def close(self) -> None:
        """Release only this object's own process and disposable fake data."""
        child = self._process
        self._process = None
        if child is not None:
            if child.stdin is not None:
                child.stdin.close()
                with suppress(BrokenPipeError, ConnectionResetError):
                    await child.stdin.wait_closed()
            try:
                await asyncio.wait_for(child.wait(), timeout=5)
            except TimeoutError:
                if child.returncode is None:
                    child.kill()
                await child.wait()
        if self._temporary is not None:
            self._temporary.cleanup()
            self._temporary = None
