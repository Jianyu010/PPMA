"""An OS sandbox around an agent's child process: it cannot read the paths PPMA hides.

PPMA's config dir holds the owner token (ADR-0030) and engine keys. An agent process runs as the
same OS user, so without a wall it could read them. ``sandboxed`` prefixes the command with the
platform's sandbox:

- macOS: ``sandbox-exec`` with a Seatbelt profile that allows everything except reading or
  writing the hidden paths. macOS lets any process of the same user read another's exec-time
  environment (``KERN_PROCARGS2``, ``ps eww``) and Seatbelt cannot block that, so while a secret
  of ``ENV_SECRETS`` is in PPMA's environment (and so in its parents') the agent does not run:
  the owner keeps the token in the file instead.
- Linux: ``bwrap`` binds the whole filesystem, mounts an empty tmpfs over each hidden path that
  exists, and gives the child its own PID namespace and ``/proc`` (no ``/proc/<ppma>/environ``)
  and its own user namespace with nested ones disabled, so it cannot remount its way back to the
  hidden path.

With no sandbox tool the call raises ``SandboxUnavailable``: the agent does not run. The owner
may set ``PPMA_AGENT_SANDBOX=off`` to run unsandboxed on purpose. Stdlib only.
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Protocol

ENV_SECRETS = ("PPMA_OWNER_TOKEN", "PPMA_BRIDGE_TOKEN")
"""Environment variables that hold a PPMA secret (ADR-0030's owner token)."""

SANDBOX_ENV = "PPMA_AGENT_SANDBOX"
"""Set to ``off`` to run agent processes without the sandbox (the owner's explicit choice)."""


class Sandboxer(Protocol):
    """The shape of ``sandboxed`` (tests inject a stub)."""

    def __call__(
        self, argv: Sequence[str], hidden: Sequence[Path], *, environ: Mapping[str, str]
    ) -> tuple[str, ...]: ...


class SandboxUnavailable(Exception):
    """No sandbox tool on this machine; the agent process must not run."""


def _seatbelt_string(path: str) -> str:
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


def seatbelt_profile(paths: Sequence[str]) -> str:
    """A Seatbelt profile that allows everything but reading or writing ``paths``."""
    rules = "".join(
        f"(deny file-read* file-write* (subpath {_seatbelt_string(path)}))" for path in paths
    )
    return f"(version 1)(allow default){rules}"


def sandboxed(
    argv: Sequence[str],
    hidden: Sequence[Path],
    *,
    platform: str = sys.platform,
    which: Callable[[str], str | None] = shutil.which,
    environ: Mapping[str, str],
) -> tuple[str, ...]:
    """``argv`` wrapped so the child cannot read ``hidden``; raises ``SandboxUnavailable``."""
    command = tuple(argv)
    if not hidden or environ.get(SANDBOX_ENV) == "off":
        return command
    paths = [os.path.realpath(path) for path in hidden]
    if platform == "darwin":
        exposed = [name for name in ENV_SECRETS if name in environ]
        if exposed:
            raise SandboxUnavailable(
                f"on macOS any process of this user can read {', '.join(exposed)} from PPMA's "
                "environment; keep the owner token in ~/.config/ppma/setup-token instead, or set "
                f"{SANDBOX_ENV}=off"
            )
        tool = which("sandbox-exec")
        if tool is not None:
            return (tool, "-p", seatbelt_profile(paths), *command)
    elif platform.startswith("linux"):
        tool = which("bwrap")
        if tool is not None:
            wrapper = [tool, "--unshare-user", "--disable-userns", "--dev-bind", "/", "/"]
            wrapper += ["--unshare-pid", "--proc", "/proc", "--die-with-parent"]
            for path in paths:
                if os.path.exists(path):
                    wrapper += ["--tmpfs", path]
            return (*wrapper, "--", *command)
    raise SandboxUnavailable(
        f"no sandbox for the agent process on {platform} (macOS: sandbox-exec; Linux: install "
        f"bubblewrap); set {SANDBOX_ENV}=off to run it unsandboxed"
    )
