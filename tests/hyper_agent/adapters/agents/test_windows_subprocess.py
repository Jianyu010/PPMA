"""Offline Windows process-lifecycle regressions (no CLI login or model requests)."""

import asyncio
from pathlib import Path

import pytest

from ppma.hyper_agent.adapters.agents import _subprocess as process
from ppma.hyper_agent.adapters.agents._subprocess import Invocation, scrub_env


class _Child:
    pid = 41827

    def __init__(self, *, timeout: bool = False) -> None:
        self.returncode: int | None = 0
        self.timeout = timeout
        self.killed = False

    async def communicate(self, data: bytes) -> tuple[bytes, bytes]:
        if self.timeout:
            raise TimeoutError
        return b"answer", b""

    def kill(self) -> None:
        self.killed = True
        self.returncode = -1

    async def wait(self) -> int:
        return self.returncode or 0


class _TreeKiller:
    returncode: int | None = 0

    async def wait(self) -> int:
        return 0

    def kill(self) -> None:
        self.returncode = -1


@pytest.mark.anyio
@pytest.mark.parametrize("times_out", [False, True])
async def test_windows_cli_creation_and_descendant_cleanup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, times_out: bool
) -> None:
    """Windows cannot pass start_new_session or call os.killpg."""
    monkeypatch.setattr(process, "_windows", lambda: True)
    monkeypatch.setattr(process.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
    child = _Child(timeout=times_out)
    launches: list[tuple[tuple[object, ...], dict[str, object]]] = []

    async def launch(*argv: object, **options: object) -> _Child | _TreeKiller:
        launches.append((argv, options))
        if argv[0] == "taskkill":
            return _TreeKiller()
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    invocation = Invocation(
        argv=("codex", "exec", "-"),
        stdin=b"hello",
        timeout=2.0,
        env={},
        cwd=tmp_path,
    )
    if times_out:
        with pytest.raises(TimeoutError):
            await process.run_subprocess(invocation)
        assert child.killed
        assert launches[1][0] == ("taskkill", "/F", "/T", "/PID", str(child.pid))
        assert launches[1][1]["stdout"] == asyncio.subprocess.DEVNULL
    else:
        result = await process.run_subprocess(invocation)
        assert result.stdout == b"answer"
        assert len(launches) == 1
    assert launches[0][1]["creationflags"] == 0x200
    assert "start_new_session" not in launches[0][1]
    assert launches[0][1]["stdin"] == asyncio.subprocess.PIPE


def test_windows_casefold_environment_scrubs_owner_secrets() -> None:
    assert scrub_env(
        {
            "Path": "search",
            "ppma_owner_token": "secret",
            "claudecode": "nested",
            "CLAUDE_CODE_ENTRYPOINT": "nested",
        }
    ) == {"Path": "search"}


def test_windows_launcher_never_implicitly_disables_sandbox() -> None:
    # Review guard: the unsafe mode is opt-in and never silently used by PPMA.
    script = Path(__file__).resolve().parents[4] / "scripts" / "serve-windows-cli.ps1"
    content = script.read_text(encoding="utf-8")
    assert "if (-not $AllowUnsandboxedCli)" in content
    assert '$env:PPMA_AGENT_SANDBOX = "off"' in content
    assert "finally {" in content
    assert 'Run \'$binary login\'' in content
