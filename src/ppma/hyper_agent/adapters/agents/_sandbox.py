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

``confined`` is the stricter wall for a mission's tool-using agent (#164, ADR-0029 decision 8):
besides hiding ``hidden`` it lets the child write only inside ``writable`` (its workspace and the
engine's own state) and, with ``network=False``, cuts the network. Where a hidden and a writable
path nest, the deeper one wins (a workspace may live inside the hidden data dir).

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

ENV_SECRETS = ("PPMA_OWNER_TOKEN",)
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
        _refuse_exposed_secrets(environ)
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
    raise _unavailable(platform)


DEVICE_WRITES = (
    '(literal "/dev/null")',
    '(literal "/dev/zero")',
    '(literal "/dev/tty")',
    '(literal "/dev/dtracehelper")',
    '(regex #"^/dev/fd/")',
)
"""Device files any process writes to (Seatbelt filters); everything else outside is read-only."""


def confined_profile(
    hidden: Sequence[str],
    writable: Sequence[str],
    *,
    network: bool,
    prefixes: Sequence[str] = (),
) -> str:
    """A Seatbelt profile: no writes but ``writable`` and ``prefixes``, no reads or writes of
    ``hidden``.

    Seatbelt applies the last matching rule (checked with ``sandbox-exec`` on macOS 26), so the
    path rules go shallowest first: the deeper of two nested paths decides. Prefix rules come
    before them, so a prefix never uncovers a hidden path.
    """
    rules = ["(version 1)(allow default)(deny file-write*)"]
    rules.append(f"(allow file-write* {' '.join(DEVICE_WRITES)})")
    rules += [f"(allow file-write* (prefix {_seatbelt_string(path)}))" for path in prefixes]
    for path, is_hidden in _by_depth(hidden, writable):
        verb = "deny" if is_hidden else "allow"
        rules.append(f"({verb} file-read* file-write* (subpath {_seatbelt_string(path)}))")
    if not network:
        rules.append("(deny network*)")
    return "".join(rules)


def confined(
    argv: Sequence[str],
    hidden: Sequence[Path],
    *,
    writable: Sequence[Path],
    writable_prefixes: Sequence[Path] = (),
    network: bool = True,
    platform: str = sys.platform,
    which: Callable[[str], str | None] = shutil.which,
    environ: Mapping[str, str],
) -> tuple[str, ...]:
    """``argv`` wrapped so the child cannot read ``hidden`` and writes only inside ``writable``.

    ``writable_prefixes`` are files an engine saves by writing a sibling and renaming it over the
    file (``~/.claude.json`` with its ``.lock`` and ``.tmp.*``): every path that starts with one
    is writable on macOS. bubblewrap has no prefix, so on Linux only the existing file is bound;
    such an engine may then fail to save its own state. Raises ``SandboxUnavailable`` like
    ``sandboxed``; ``PPMA_AGENT_SANDBOX=off`` returns ``argv``.
    """
    command = tuple(argv)
    if environ.get(SANDBOX_ENV) == "off":
        return command
    hide = [os.path.realpath(path) for path in hidden]
    write = [os.path.realpath(path) for path in writable]
    # The parent is resolved, not the file: a prefix need not exist yet.
    prefixes = [os.path.join(os.path.realpath(p.parent), p.name) for p in writable_prefixes]
    if platform == "darwin":
        _refuse_exposed_secrets(environ)
        tool = which("sandbox-exec")
        if tool is not None:
            profile = confined_profile(hide, write, network=network, prefixes=prefixes)
            return (tool, "-p", profile, *command)
    elif platform.startswith("linux"):
        tool = which("bwrap")
        if tool is not None:
            wrapper = [tool, "--unshare-user", "--disable-userns", "--ro-bind", "/", "/"]
            wrapper += ["--dev", "/dev", "--unshare-pid", "--proc", "/proc", "--tmpfs", "/tmp"]
            wrapper.append("--die-with-parent")
            if not network:
                wrapper.append("--unshare-net")
            # Mounts stack in order: shallowest first, so the deeper of two nested paths wins.
            for path, is_hidden in _by_depth(hide, [*prefixes, *write]):
                if os.path.exists(path):
                    wrapper += ["--tmpfs", path] if is_hidden else ["--bind", path, path]
            return (*wrapper, "--", *command)
    raise _unavailable(platform)


def _by_depth(hidden: Sequence[str], writable: Sequence[str]) -> list[tuple[str, bool]]:
    """Each path with whether it is hidden, shallowest first; on a tie hidden comes last (wins)."""
    paths = [(path, False) for path in writable] + [(path, True) for path in hidden]
    return sorted(paths, key=lambda item: (len(Path(item[0]).parts), item[1]))


def _refuse_exposed_secrets(environ: Mapping[str, str]) -> None:
    exposed = [name for name in ENV_SECRETS if name in environ]
    if exposed:
        raise SandboxUnavailable(
            f"on macOS any process of this user can read {', '.join(exposed)} from PPMA's "
            "environment; keep the owner token in ~/.config/ppma/setup-token instead, or set "
            f"{SANDBOX_ENV}=off"
        )


def _unavailable(platform: str) -> SandboxUnavailable:
    return SandboxUnavailable(
        f"no sandbox for the agent process on {platform} (macOS: sandbox-exec; Linux: install "
        f"bubblewrap); set {SANDBOX_ENV}=off to run it unsandboxed"
    )
