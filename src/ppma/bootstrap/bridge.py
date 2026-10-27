"""Supervise a separate Bridge over authenticated loopback HTTP; never import its package."""

import asyncio
import json
import os
import secrets
import subprocess
import sys
import tempfile
from contextlib import suppress
from pathlib import Path

import httpx

from ppma.api.bridge_proxy import BridgeError, local_url

START_ATTEMPTS = 3
"""Startup tries: a child can still fail before it announces, e.g. on a contended data lock."""

START_TIMEOUT = 10
"""Wall seconds one attempt may spend waiting for the child's port and health endpoint."""

STOP_TIMEOUT = 5
"""Wall seconds ``close`` gives the child to end — before the kill, and after it."""

ANNOUNCE_ENV = "PPMA_BRIDGE_ANNOUNCE"
"""Carries this parent's per-start token; the child echoes it with the port it bound."""


def _announcement(line: bytes, token: str) -> int | None:
    """The port in one announcement line, or None unless it is this start's own child saying it."""
    try:
        said = json.loads(line)
    except ValueError:
        return None
    if not isinstance(said, dict) or said.get("announce") != token or said.get("protocol") != 1:
        return None
    port = said.get("port")
    return port if isinstance(port, int) and 0 < port < 65536 else None


def _ended(child: asyncio.subprocess.Process) -> bool:
    """Whether this child is gone: it has been reaped, or the pipe it announces on has closed.

    The pipe is checked as well because a child that exited is not always reaped yet when its
    last write has already been read, and starting the next attempt is the point of noticing.
    """
    if child.returncode is not None:
        return True
    return child.stdout is not None and child.stdout.at_eof()


async def _discard(stream: asyncio.StreamReader) -> None:
    """Read the child's announcement pipe to its end, so a write on it can never block."""
    with suppress(Exception):
        while await stream.read(4096):
            pass


class BridgeProcess:
    """Lazy, one child per PPMA instance; the parent pipe ends it if PPMA crashes."""

    def __init__(self, data_dir: Path | None) -> None:
        self.data_dir = data_dir
        self._temporary: tempfile.TemporaryDirectory[str] | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._drainer: asyncio.Task[None] | None = None
        self._url = ""
        self._key = ""
        self._lock = asyncio.Lock()

    async def running(self) -> tuple[str, str] | None:
        """The Bridge's address and key if it is already up; never starts it (#1650).

        The Feed reads apps' confirmations on every refresh: that alone must not start a daemon
        the owner never asked for. ``None`` means there is no Bridge to ask right now.
        """
        if os.environ.get("PPMA_BRIDGE_URL"):
            try:
                return await self.endpoint()
            except BridgeError:
                return None
        async with self._lock:
            if self._process is None or self._process.returncode is not None:
                return None
            return self._url, self._key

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
            if self._process is not None:
                if self._process.returncode is None:
                    return self._url, self._key
                # A child that ended on its own — crashed, or killed — is released here, before a
                # new one takes its place: its pipes and, for the fake profile, the temporary
                # directory it used would otherwise be left to the garbage collector, once per
                # restart, on a PPMA that stays up across them.
                await self.close()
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
                "PPMA_GOOGLE_PROXY",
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
                if self.data_dir is None:
                    # A directory per attempt: the failed attempt's close() removes the one it
                    # used, so handing the next child that same path would leave the data it
                    # creates there unmanaged, with nothing left to clean it up at exit.
                    self._temporary = tempfile.TemporaryDirectory(prefix="ppma-fake-bridge-")
                    directory = Path(self._temporary.name)
                    legacy = None
                else:
                    directory = self.data_dir.with_name(self.data_dir.name + "-bridge")
                    legacy = self.data_dir / "bridge" / "links.json"
                # The child binds its own loopback port and announces it, together with a token
                # minted here, over a pipe only this parent holds the read end of. The address
                # this parent then trusts is one the child already holds, so a local process that
                # answers /health on a port picked here is never adopted as the Bridge and never
                # receives the management key or the forwarded owner token.
                self._key = secrets.token_urlsafe(32)
                env["PPMA_BRIDGE_TOKEN"] = self._key
                announce = secrets.token_urlsafe(16)
                env[ANNOUNCE_ENV] = announce
                args = [
                    sys.executable,
                    "-m",
                    "ppma_bridge.cli",
                    "serve",
                    "--port",
                    "0",  # The child chooses, and says which port it chose.
                    "--data-dir",
                    str(directory),
                    "--parent-stdin",
                ]
                if legacy is not None:
                    args += ["--legacy-links", str(legacy)]
                started = False
                child: asyncio.subprocess.Process | None = None
                try:
                    child = await asyncio.create_subprocess_exec(
                        *args,
                        env=env,
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.DEVNULL,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    self._process = child
                    port = await self._announced(child, announce)
                    if port is not None:
                        self._url = f"http://127.0.0.1:{port}"
                        started = await self._healthy(child)
                except (OSError, TimeoutError):
                    pass
                except BaseException:
                    # A start cut off from outside — a request cancelled while the server shuts
                    # down, say — must not leave this child running with the data directory's
                    # lock held, which would keep every later start in it from getting one.
                    await self.close()
                    raise
                if started:
                    return self._url, self._key
                # What became of this child decides whether the next attempt is worth starting.
                # One that was never spawned, and one that has ended — it exited, or it closed
                # the pipe it announces on, which it does on its way out — is started again:
                # whatever ended it (a lock another instance holds, a transient spawn failure)
                # may not end the next one. A child that is still running and silent is the
                # failure it looks like, and a second child would only contend for the same lock.
                silent = child is not None and not _ended(child)
                await self.close()
                if silent or attempt == START_ATTEMPTS - 1:
                    break
            raise BridgeError("The separate Bridge process could not start.", 503)

    async def _announced(self, child: asyncio.subprocess.Process, token: str) -> int | None:
        """The loopback port this child announced, or None if it never announced one.

        Only this child can write to the pipe read here, so a port that arrives on it is a port
        the child holds.
        """
        stream = child.stdout
        if stream is None:
            return None
        try:
            async with asyncio.timeout(START_TIMEOUT):
                while True:
                    line = await stream.readline()
                    if not line:
                        return None
                    port = _announcement(line, token)
                    if port is not None:
                        # Keep reading for the rest of the child's life: a child that fills this
                        # pipe blocks on its next write.
                        self._drainer = asyncio.create_task(_discard(stream))
                        return port
        except TimeoutError:
            return None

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
        drainer = self._drainer
        self._drainer = None
        if drainer is not None:
            drainer.cancel()
            await asyncio.gather(drainer, return_exceptions=True)
        if child is not None:
            if child.stdin is not None:
                child.stdin.close()
                with suppress(BrokenPipeError, ConnectionResetError):
                    await child.stdin.wait_closed()
            try:
                await asyncio.wait_for(child.wait(), timeout=STOP_TIMEOUT)
            except TimeoutError:
                if child.returncode is None:
                    child.kill()
                # Bounded as well, and forgiven: a process stuck in uninterruptible I/O can
                # outlive SIGKILL — this repository's own conformance runner bounds its post-kill
                # wait for that reason — and a close() that never returns strands the Runtime
                # behind it exactly as one that raises does.
                with suppress(TimeoutError):
                    await asyncio.wait_for(child.wait(), timeout=STOP_TIMEOUT)
        if self._temporary is not None:
            self._temporary.cleanup()
            self._temporary = None
