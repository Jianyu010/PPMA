"""A Bridge is a separate, minimally privileged child and ends when its parent pipe closes."""

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest

from ppma.api.bridge_proxy import BridgeProxy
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
        assert len(captured["env"]["PPMA_BRIDGE_TOKEN"]) >= 32
        assert (tmp_path / "ppma-bridge" / "links.json").is_file()
        assert legacy.read_text(encoding="utf-8") == "malformed old registry"
    finally:
        await host.close()
    assert child.returncode == 0


class _DeadChild:
    """A child that exited before it could bind, as a lost port race leaves it."""

    returncode = 1
    stdin = None

    async def wait(self, timeout: float | None = None) -> int:
        return 1


@pytest.mark.anyio
async def test_bridge_process_retries_a_child_that_died_before_it_bound(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PPMA_NATIVE_DIR", str(tmp_path / "native"))
    monkeypatch.delenv("PPMA_BRIDGE_URL", raising=False)
    spawn = asyncio.create_subprocess_exec
    ports: list[str] = []

    async def start(*args: Any, **kwargs: Any) -> Any:
        ports.append(args[args.index("--port") + 1])
        if len(ports) == 1:
            return _DeadChild()
        return await spawn(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    host = BridgeProcess(tmp_path / "ppma")
    try:
        proxy = BridgeProxy(host.endpoint)
        assert await proxy.list_links() == []
    finally:
        await host.close()
    assert len(ports) == 2, "a child that died at startup is started again"
    assert ports[0] != ports[1], "the retry reserves a fresh port, not the one it lost"
