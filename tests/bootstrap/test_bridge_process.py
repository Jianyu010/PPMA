"""A Bridge is a separate, minimally privileged child and ends when its parent pipe closes."""

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest

from ppma.api.bridge_proxy import BridgeError, BridgeProxy
from ppma.bootstrap import bridge
from ppma.bootstrap.bridge import BridgeProcess


@pytest.mark.anyio
async def test_bridge_process_migrates_safe_metadata_and_closes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    legacy = tmp_path / "ppma" / "bridge" / "links.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("malformed old registry", encoding="utf-8")
    monkeypatch.setenv("PPMA_OWNER_TOKEN", "owner-must-not-be-inherited")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "model-key-must-not-be-inherited")
    monkeypatch.setenv("PPMA_GOOGLE_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("PPMA_NATIVE_DIR", str(tmp_path / "native"))
    monkeypatch.delenv("PPMA_BRIDGE_URL", raising=False)
    spawn = asyncio.create_subprocess_exec
    captured: dict[str, Any] = {}

    async def start(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        captured.update(kwargs)
        return await spawn(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    host = BridgeProcess(tmp_path / "ppma")
    try:
        proxy = BridgeProxy(host.endpoint)
        assert await proxy.list_links() == []
        child = host._process
        assert child is not None
        assert child.pid != os.getpid()
        assert "PPMA_OWNER_TOKEN" not in captured["env"]
        assert "ANTHROPIC_API_KEY" not in captured["env"]
        assert captured["env"]["PPMA_GOOGLE_PROXY"] == "http://127.0.0.1:9"
        assert len(captured["env"]["PPMA_BRIDGE_TOKEN"]) >= 32
        assert len(captured["env"]["PPMA_BRIDGE_ANNOUNCE"]) >= 16
        assert (tmp_path / "ppma-bridge" / "links.json").is_file()
        assert legacy.read_text(encoding="utf-8") == "malformed old registry"
    finally:
        await host.close()
    assert child.returncode == 0


class _DeadChild:
    """A child that exited before it announced a port, as a failed start leaves it."""

    returncode = 1
    stdin = None
    stdout = None

    async def wait(self, timeout: float | None = None) -> int:
        return 1


@pytest.mark.anyio
async def test_bridge_process_retries_a_child_that_died_before_it_announced(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PPMA_NATIVE_DIR", str(tmp_path / "native"))
    monkeypatch.delenv("PPMA_BRIDGE_URL", raising=False)
    spawn = asyncio.create_subprocess_exec
    tokens: list[str] = []

    async def start(*args: Any, **kwargs: Any) -> Any:
        tokens.append(kwargs["env"]["PPMA_BRIDGE_ANNOUNCE"])
        if len(tokens) == 1:
            return _DeadChild()
        return await spawn(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    host = BridgeProcess(tmp_path / "ppma")
    try:
        proxy = BridgeProxy(host.endpoint)
        assert await proxy.list_links() == []
    finally:
        await host.close()
    assert len(tokens) == 2, "a child that died at startup is started again"
    assert tokens[0] != tokens[1], "the retry announces a fresh token, not the lost one"


@pytest.mark.anyio
async def test_bridge_process_retries_a_spawn_that_never_happened(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A spawn that failed — EAGAIN under pressure, say — is the blip a retry is for."""
    monkeypatch.setenv("PPMA_NATIVE_DIR", str(tmp_path / "native"))
    monkeypatch.delenv("PPMA_BRIDGE_URL", raising=False)
    spawn = asyncio.create_subprocess_exec
    attempts: list[int] = []

    async def start(*args: Any, **kwargs: Any) -> Any:
        attempts.append(len(attempts) + 1)
        if len(attempts) == 1:
            raise OSError("Resource temporarily unavailable")
        return await spawn(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    host = BridgeProcess(tmp_path / "ppma")
    try:
        proxy = BridgeProxy(host.endpoint)
        assert await proxy.list_links() == [], "the start retried past the failed spawn"
    finally:
        await host.close()
    assert len(attempts) == 2


@pytest.mark.anyio
async def test_a_retried_start_keeps_its_fake_directory_managed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The directory a retry hands its child is still one this host can remove."""
    monkeypatch.setenv("PPMA_NATIVE_DIR", str(tmp_path / "native"))
    monkeypatch.delenv("PPMA_BRIDGE_URL", raising=False)
    spawn = asyncio.create_subprocess_exec
    directories: list[Path] = []

    async def start(*args: Any, **kwargs: Any) -> Any:
        directories.append(Path(args[args.index("--data-dir") + 1]))
        if len(directories) == 1:
            return _DeadChild()
        return await spawn(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    host = BridgeProcess(None)  # No data directory: the fake profile, whose directory is temporary.
    try:
        proxy = BridgeProxy(host.endpoint)
        assert await proxy.list_links() == []
        assert directories[0] != directories[1], "each attempt gets a directory of its own"
        used = directories[-1]
        assert used.is_dir(), "the child that started created its directory"
    finally:
        await host.close()
    assert not used.exists(), "the directory the retry used goes with the rest"


class _Pipe:
    """The read end of an announcement pipe: the line it was given, then EOF."""

    def __init__(self, line: bytes) -> None:
        self._line = line

    async def readline(self) -> bytes:
        line, self._line = self._line, b""
        return line

    async def read(self, size: int) -> bytes:
        return b""


class _PipedChild:
    """A live child whose only output is the announcement line handed to it."""

    returncode: int | None = None
    stdin = None

    def __init__(self, line: bytes) -> None:
        self.stdout = _Pipe(line)

    async def wait(self, timeout: float | None = None) -> int:
        return 1


async def _health_responder(port: int, seen: list[str]) -> asyncio.Server:
    """Answer /health the way the Bridge does, recording every request sent to it."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        request = b""
        while b"\r\n\r\n" not in request:
            chunk = await reader.read(512)
            if not chunk:
                break
            request += chunk
        seen.append(request.decode("latin-1"))
        body = b'{"protocol": 1}'
        writer.write(
            b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: "
            + str(len(body)).encode()
            + b"\r\nconnection: close\r\n\r\n"
            + body
        )
        await writer.drain()
        writer.close()

    return await asyncio.start_server(handle, "127.0.0.1", port)


@pytest.mark.anyio
async def test_bridge_process_reaches_the_child_where_it_announced(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The address this parent trusts is the one its own child announced, token and all."""
    monkeypatch.setenv("PPMA_NATIVE_DIR", str(tmp_path / "native"))
    monkeypatch.delenv("PPMA_BRIDGE_URL", raising=False)
    seen: list[str] = []
    server = await _health_responder(0, seen)
    sockets = server.sockets
    assert sockets is not None
    port = int(sockets[0].getsockname()[1])

    async def start(*args: Any, **kwargs: Any) -> Any:
        said = {"protocol": 1, "port": port, "announce": kwargs["env"]["PPMA_BRIDGE_ANNOUNCE"]}
        return _PipedChild((json.dumps(said) + "\n").encode())

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    host = BridgeProcess(tmp_path / "ppma")
    try:
        url, _ = await host.endpoint()
        assert url == f"http://127.0.0.1:{port}", "the announced port is the one used"
        assert seen, "the announced port is the one the parent polls"
        assert seen[0].startswith("GET /health")
    finally:
        await host.close()
        server.close()
        await server.wait_closed()


class _SquattingChild:
    """A live child that never announces, while something answers where the parent looked."""

    returncode: int | None = None
    stdin = None
    stdout = None

    async def wait(self, timeout: float | None = None) -> int:
        return 1


@pytest.mark.anyio
async def test_bridge_process_never_adopts_a_process_that_is_not_its_child(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whatever answers on the port this parent named is left alone, key and token included."""
    monkeypatch.setenv("PPMA_NATIVE_DIR", str(tmp_path / "native"))
    monkeypatch.delenv("PPMA_BRIDGE_URL", raising=False)
    seen: list[str] = []
    squatting: list[asyncio.Server] = []

    async def start(*args: Any, **kwargs: Any) -> Any:
        # A same-user process holding and answering on the very port this parent named, as one
        # that won the window between the parent's probe and its child's bind would.
        server = await _health_responder(int(args[args.index("--port") + 1]), seen)
        squatting.append(server)
        return _SquattingChild()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    host = BridgeProcess(tmp_path / "ppma")
    try:
        with pytest.raises(BridgeError):
            await host.endpoint()
        assert seen == [], "a port the child did not announce is never contacted"
    finally:
        await host.close()
        for server in squatting:
            server.close()
            await server.wait_closed()


class _ChildThatOutlivesTheKill:
    """A child that is still there after kill(), as one wedged in uninterruptible I/O is."""

    returncode: int | None = None
    stdin = None
    stdout = None

    def __init__(self) -> None:
        self.killed = False

    def kill(self) -> None:
        self.killed = True  # Sent, and still not reaped.

    async def wait(self, timeout: float | None = None) -> int:
        await asyncio.Event().wait()  # Whoever waits on it waits forever.
        raise AssertionError("unreachable")


@pytest.mark.anyio
async def test_a_child_that_outlives_the_kill_does_not_hang_the_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A close() that cannot reap its child returns anyway, rather than stranding its caller."""
    monkeypatch.setattr(bridge, "STOP_TIMEOUT", 0.05)
    host = BridgeProcess(None)
    child = _ChildThatOutlivesTheKill()
    monkeypatch.setattr(host, "_process", child)
    async with asyncio.timeout(5):
        await host.close()
    assert child.killed is True
    assert host._process is None


@pytest.mark.anyio
async def test_a_restart_releases_the_child_that_had_ended(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A child that died while PPMA stayed up is let go before its replacement is started."""
    monkeypatch.setenv("PPMA_NATIVE_DIR", str(tmp_path / "native"))
    monkeypatch.delenv("PPMA_BRIDGE_URL", raising=False)
    seen: list[str] = []
    server = await _health_responder(0, seen)
    sockets = server.sockets
    assert sockets is not None
    port = int(sockets[0].getsockname()[1])
    children: list[_ChildThatAnnounced] = []

    async def start(*args: Any, **kwargs: Any) -> Any:
        said = {"protocol": 1, "port": port, "announce": kwargs["env"]["PPMA_BRIDGE_ANNOUNCE"]}
        child = _ChildThatAnnounced((json.dumps(said) + "\n").encode())
        children.append(child)
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    host = BridgeProcess(tmp_path / "ppma")
    try:
        url, _ = await host.endpoint()
        assert url == f"http://127.0.0.1:{port}"
        ended = children[0]
        ended.returncode = 1  # The child died while this parent stayed up.
        url, _ = await host.endpoint()  # The next management call starts one again.
        assert url == f"http://127.0.0.1:{port}"
        assert len(children) == 2, "the child that ended is replaced"
        assert ended.stdin.closed is True, "and released, rather than dropped where it stood"
    finally:
        await host.close()
        server.close()
        await server.wait_closed()


class _PipeThatSaysNothing:
    """The announcement pipe of a child that has neither announced nor gone away."""

    async def readline(self) -> bytes:
        await asyncio.Event().wait()  # No line and no EOF: whoever waits on it waits forever.
        raise AssertionError("unreachable")


class _Stdin:
    """The child's stdin, which the parent closes to end it."""

    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        return None


class _ChildThatAnnounced:
    """A child that announced a port, and records whether this parent released it."""

    returncode: int | None = None

    def __init__(self, line: bytes) -> None:
        self.stdout = _Pipe(line)
        self.stdin = _Stdin()

    async def wait(self, timeout: float | None = None) -> int:
        return self.returncode or 0


class _ChildThatSaysNothing:
    """A live child that never announces, as one wedged in its own startup is."""

    returncode: int | None = None

    def __init__(self) -> None:
        self.stdout = _PipeThatSaysNothing()
        self.stdin = _Stdin()

    async def wait(self, timeout: float | None = None) -> int:
        self.returncode = 0
        return 0


@pytest.mark.anyio
async def test_a_cancelled_start_releases_the_child_it_spawned(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A start cut off from outside leaves no child holding this data directory's lock."""
    monkeypatch.setenv("PPMA_NATIVE_DIR", str(tmp_path / "native"))
    monkeypatch.delenv("PPMA_BRIDGE_URL", raising=False)
    child = _ChildThatSaysNothing()

    async def start(*args: Any, **kwargs: Any) -> Any:
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    host = BridgeProcess(tmp_path / "ppma")
    starting = asyncio.create_task(host.endpoint())
    await asyncio.sleep(0.05)  # Long enough for the start to be waiting on the announcement.
    starting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await starting
    assert host._process is None, "the cancelled start gave the child back"
    assert child.stdin.closed is True, "and ended it, so it does not keep the lock for good"
