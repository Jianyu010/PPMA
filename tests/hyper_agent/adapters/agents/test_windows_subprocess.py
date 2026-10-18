"""Offline Windows process-lifecycle regressions (no CLI login or model requests)."""

import asyncio
import shutil
import subprocess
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
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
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
    assert "CLI auth status failed" in content
    assert 'Join-Path $HOME ".local\\bin\\claude.exe"' in content
    assert "npm uninstall -g @anthropic-ai/claude-code" in content
    assert content.index("$oldPath = $env:Path") < content.index("try {")
    assert "$env:Path = $oldPath" in content
    assert "Get-Command $binaryName -All" in content
    assert '$resolved.CommandType -notin @("Application", "ExternalScript")' in content
    # The unsandboxed opt-in must precede both preflight and server invocation.
    assert content.index("if (-not $AllowUnsandboxedCli)") < content.index("try {")
    assert content.index('$env:PPMA_AGENT_SANDBOX = "off"') > content.index("auth status failed")


@pytest.mark.parametrize(
    ("name", "entry"),
    [
        ("claude", ("@anthropic-ai", "claude-code", "cli.js")),
        ("codex", ("@openai", "codex", "bin", "codex.js")),
    ],
)
def test_windows_npm_cli_uses_node_not_cmd_shell(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str, entry: tuple[str, ...]
) -> None:
    monkeypatch.setattr(process, "_windows", lambda: True)
    shim = tmp_path / f"{name}.cmd"
    shim.write_text("@echo off")
    script = tmp_path.joinpath("node_modules", *entry)
    script.parent.mkdir(parents=True)
    script.write_text("/* stub */")
    node = str(tmp_path / "node.exe")

    def which(command: str) -> str | None:
        return {name: str(shim), "node": node}.get(command)

    monkeypatch.setattr(shutil, "which", which)
    # The schema contains CMD metacharacters, but is never parsed by cmd.exe.
    argv = (name, "exec", "--json-schema", '{"a":"x&y|z"}')
    assert process.windows_cli_argv(argv) == (node, str(script), *argv[1:])


def test_unknown_windows_cli_batch_shim_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(process, "_windows", lambda: True)
    shim = tmp_path / "claude.cmd"
    shim.write_text("@echo off")
    monkeypatch.setattr(shutil, "which", lambda cmd: str(shim))
    with pytest.raises(OSError, match="cannot be invoked safely"):
        process.windows_cli_argv(("claude", "-p"))


def test_windows_native_executable_is_not_rewritten(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(process, "_windows", lambda: True)
    executable = str(tmp_path / "codex.exe")
    monkeypatch.setattr(shutil, "which", lambda _: executable)
    assert process.windows_cli_argv(("codex", "exec", "-")) == (executable, "exec", "-")


@pytest.mark.anyio
async def test_windows_cancellation_reaps_cli_descendants(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(process, "_windows", lambda: True)
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)

    class _PendingChild(_Child):
        async def communicate(self, data: bytes) -> tuple[bytes, bytes]:
            await asyncio.sleep(3600)
            return b"", b""

    child = _PendingChild()
    tree_killed = False

    async def launch(*argv: object, **options: object) -> _Child | _TreeKiller:
        nonlocal tree_killed
        if argv[0] == "taskkill":
            tree_killed = True
            return _TreeKiller()
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    call = Invocation(argv=("claude", "-p"), stdin=b"test", timeout=1000, env={}, cwd=tmp_path)
    task = asyncio.create_task(process.run_subprocess(call))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert tree_killed
    assert child.killed


def test_windows_default_still_fails_closed(tmp_path: Path) -> None:
    from ppma.hyper_agent.adapters.agents._sandbox import SandboxUnavailable, sandboxed

    with pytest.raises(SandboxUnavailable, match="no approved PPMA CLI process sandbox"):
        sandboxed(
            ("claude", "-p"),
            (tmp_path,),
            platform="win32",
            environ={},
            which=lambda _: None,
        )


def test_modern_claude_npm_shim_prefers_bundled_native_executable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Recent Claude npm shims target bin/claude.exe, not legacy cli.js."""
    monkeypatch.setattr(process, "_windows", lambda: True)
    shim = tmp_path / "claude.cmd"
    shim.write_text("@echo off")
    native = tmp_path / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
    native.parent.mkdir(parents=True)
    native.write_bytes(b"stub binary")

    def which(command: str) -> str | None:
        return {"claude": str(shim), "node": str(tmp_path / "node.exe")}.get(command)

    monkeypatch.setattr(shutil, "which", which)
    argv = ("claude", "-p", "--json-schema", '{"x":"a&b|c"}')
    assert process.windows_cli_argv(argv) == (str(native), *argv[1:])


def test_missing_modern_claude_binary_and_legacy_entry_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(process, "_windows", lambda: True)
    shim = tmp_path / "claude.cmd"
    shim.write_text("@echo off")
    monkeypatch.setattr(shutil, "which", lambda command: str(shim))
    with pytest.raises(OSError, match="cannot be invoked safely"):
        process.windows_cli_argv(("claude", "-p"))
