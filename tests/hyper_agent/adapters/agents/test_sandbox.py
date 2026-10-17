"""The agent process cannot read PPMA's config dir (the owner token; ADR-0030).

``sandboxed`` wraps a command in the platform's sandbox: macOS Seatbelt (``sandbox-exec``) denies
the hidden paths; Linux bubblewrap mounts an empty tmpfs over them and gives the child its own PID
namespace (no ``/proc/<ppma>/environ``). No sandbox tool means no agent process, unless
``PPMA_AGENT_SANDBOX=off``.
"""

import itertools
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from ppma.hyper_agent.adapters.agents._sandbox import (
    SANDBOX_ENV,
    SandboxUnavailable,
    sandboxed,
)

_CMD = ("claude", "-p")


def _which(*found: str):  # type: ignore[no-untyped-def]
    return lambda name: f"/usr/bin/{name}" if name in found else None


def test_nothing_to_hide_runs_the_command_as_is(tmp_path: Path) -> None:
    assert sandboxed(_CMD, (), environ={}) == _CMD


def test_macos_denies_the_hidden_paths(tmp_path: Path) -> None:
    argv = sandboxed(_CMD, (tmp_path,), platform="darwin", which=_which("sandbox-exec"), environ={})
    assert argv[:2] == ("/usr/bin/sandbox-exec", "-p")
    assert f'(deny file-read* file-write* (subpath "{os.path.realpath(tmp_path)}"))' in argv[2]
    assert argv[3:] == _CMD


def test_linux_hides_the_paths_and_other_processes(tmp_path: Path) -> None:
    argv = sandboxed(_CMD, (tmp_path,), platform="linux", which=_which("bwrap"), environ={})
    assert argv[0] == "/usr/bin/bwrap"
    assert ("--tmpfs", os.path.realpath(tmp_path)) in itertools.pairwise(argv)
    assert "--unshare-pid" in argv
    # No nested user namespace may rearrange the mounts and uncover the hidden path.
    assert "--unshare-user" in argv
    assert "--disable-userns" in argv
    assert argv[argv.index("--") + 1 :] == _CMD


def test_no_sandbox_tool_refuses_to_run(tmp_path: Path) -> None:
    with pytest.raises(SandboxUnavailable, match=SANDBOX_ENV):
        sandboxed(_CMD, (tmp_path,), platform="linux", which=_which(), environ={})
    with pytest.raises(SandboxUnavailable):
        sandboxed(_CMD, (tmp_path,), platform="win32", which=_which("bwrap"), environ={})


def test_macos_refuses_while_the_owner_token_is_in_the_environment(tmp_path: Path) -> None:
    # Any process of this user can read another's exec-time environment on macOS
    # (KERN_PROCARGS2), and Seatbelt cannot stop it: only the file can be hidden.
    with pytest.raises(SandboxUnavailable, match="PPMA_OWNER_TOKEN"):
        sandboxed(
            _CMD,
            (tmp_path,),
            platform="darwin",
            which=_which("sandbox-exec"),
            environ={"PPMA_OWNER_TOKEN": "secret"},
        )


def test_macos_does_not_refuse_the_bridge_credential(tmp_path: Path) -> None:
    # An external Bridge is configured through the environment and nothing else, and there is no
    # file to keep PPMA_BRIDGE_TOKEN in instead: refusing on it would make that configuration and
    # every sandboxed agent run on macOS mutually exclusive, leaving only PPMA_AGENT_SANDBOX=off,
    # which drops the wall around the owner token as well. The child is scrubbed of it either way.
    argv = sandboxed(
        _CMD,
        (tmp_path,),
        platform="darwin",
        which=_which("sandbox-exec"),
        environ={"PPMA_BRIDGE_TOKEN": "secret"},
    )
    assert argv[0] == "/usr/bin/sandbox-exec"


def test_the_owner_may_turn_the_sandbox_off(tmp_path: Path) -> None:
    argv = sandboxed(
        _CMD, (tmp_path,), platform="linux", which=_which(), environ={SANDBOX_ENV: "off"}
    )
    assert argv == _CMD


def _usable() -> bool:
    if sys.platform == "darwin":
        return shutil.which("sandbox-exec") is not None
    if sys.platform.startswith("linux") and shutil.which("bwrap"):
        probe = subprocess.run(
            ["bwrap", "--dev-bind", "/", "/", "--", "true"], capture_output=True, check=False
        )
        return probe.returncode == 0
    return False


@pytest.mark.skipif(not _usable(), reason="no working OS sandbox here")
def test_a_sandboxed_process_cannot_read_the_hidden_token(tmp_path: Path) -> None:
    hidden = tmp_path / "ppma"
    hidden.mkdir()
    (hidden / "setup-token").write_text("owner-secret")
    visible = tmp_path / "visible.txt"
    visible.write_text("fine")

    blocked = subprocess.run(
        sandboxed(("cat", str(hidden / "setup-token")), (hidden,), environ={}),
        capture_output=True,
        text=True,
        check=False,
    )
    allowed = subprocess.run(
        sandboxed(("cat", str(visible)), (hidden,), environ={}),
        capture_output=True,
        text=True,
        check=False,
    )

    assert "owner-secret" not in blocked.stdout
    assert blocked.returncode != 0
    assert allowed.stdout == "fine"
