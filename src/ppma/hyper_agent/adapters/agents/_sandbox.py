"""An OS sandbox around an agent's child process: it cannot read the paths PPMA hides.

PPMA's config dir holds the owner token (ADR-0030) and engine keys. An agent process runs as the
same OS user, so without a wall it could read them. ``sandboxed`` prefixes the command with the
platform's sandbox:

- macOS: ``sandbox-exec`` with a Seatbelt profile that allows everything except reading or
  writing the hidden paths. macOS lets any process of the same user read another's exec-time
  environment (``KERN_PROCARGS2``, ``ps eww``) and Seatbelt cannot block that, so while
  ``PPMA_OWNER_TOKEN`` — the one secret of ``ENV_SECRETS`` that has a file to be kept in instead —
  is in PPMA's environment (and so in its parents') the agent does not run: the owner keeps the
  token in the file instead.
- Linux: ``bwrap`` binds the whole filesystem, mounts an empty tmpfs over each hidden path that
  exists, and gives the child its own PID namespace and ``/proc`` (no ``/proc/<ppma>/environ``)
  and its own user namespace with nested ones disabled, so it cannot remount its way back to the
  hidden path.

``confined`` is the stricter wall for a mission's tool-using agent (#164, ADR-0029 decision 8):
besides hiding ``hidden`` it lets the child write only inside ``writable`` (its workspace and the
engine's own state) and, with ``network=False``, cuts the network. Where a hidden and a writable
path nest, the deeper one wins (a workspace may live inside the hidden data dir). On Linux the
child can also be given a home of its own (``home``), bound in place of the closed one, so an
engine that saves its config by a rename can (#450).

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

ENV_SECRETS = ("PPMA_OWNER_TOKEN", "PPMA_BRIDGE_TOKEN", "PPMA_GITHUB_TOKEN")
"""Environment variables that hold a PPMA secret (ADR-0030's owner token, ADR-0049's delivery
token): no agent child inherits one."""

REFUSED_SECRETS = ("PPMA_OWNER_TOKEN",)
"""The secrets whose exposure on macOS refuses the run: only the ones the owner can file away.

``PPMA_BRIDGE_TOKEN`` is a secret and stays in ``ENV_SECRETS``, which the agent child is scrubbed
of. It is not refused on: an external Bridge is configured through the environment and nothing
else (``bootstrap.bridge`` reads the credential from ``os.environ``), so refusing on it would put
that configuration and every sandboxed agent run on macOS out of reach of each other, with
``PPMA_AGENT_SANDBOX=off`` — which drops the wall around the owner token too — the only way
through. The exposure it leaves is the one this refusal cannot close by itself: a same-user
process on macOS can read PPMA's exec-time environment without the sandbox being absent.

``PPMA_GITHUB_TOKEN`` sits in the same position (#1883 review F4): delivery reads it from
``os.environ`` when it runs, so refusing on it would put every delivery-enabled install and every
sandboxed agent run out of reach of each other. No agent child inherits it, but a same-user
process on macOS can still read PPMA's environment, so ADR-0049's "the mission holds no
credential" is enforced by the scrubbed child and not yet by isolation.
"""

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


_HIDDEN, _PRIVATE, _READABLE, _WRITABLE = "hidden", "private", "readable", "writable"
_TIE = {_PRIVATE: 0, _READABLE: 1, _WRITABLE: 2, _HIDDEN: 3}
"""On a tie (the same depth) the stricter rule comes last, so it wins; hidden always wins."""

_SEATBELT = {
    _HIDDEN: "(deny file-read* file-write* (subpath {}))",
    _PRIVATE: "(deny file-read* (subpath {}))",
    _READABLE: "(allow file-read* (subpath {}))",
    _WRITABLE: "(allow file-read* file-write* (subpath {}))",
}


def confined_profile(
    hidden: Sequence[str],
    writable: Sequence[str],
    *,
    network: bool,
    prefixes: Sequence[str] = (),
    private: Sequence[str] = (),
    readable: Sequence[str] = (),
) -> str:
    """A Seatbelt profile: no writes but ``writable`` and ``prefixes``; no reads or writes of
    ``hidden``; no reads under ``private`` but ``readable``, ``writable`` and ``prefixes``.

    Seatbelt applies the last matching rule (checked with ``sandbox-exec`` on macOS 26), so the
    path rules go shallowest first: the deeper of two nested paths decides. Prefix rules come
    last; ``confined`` refuses a prefix that overlaps a hidden path, so one never uncovers it.
    """
    rules = ["(version 1)(allow default)(deny file-write*)"]
    rules.append(f"(allow file-write* {' '.join(DEVICE_WRITES)})")
    paths = {_HIDDEN: hidden, _PRIVATE: private, _READABLE: readable, _WRITABLE: writable}
    for path, kind in _by_depth(paths):
        rules.append(_SEATBELT[kind].format(_seatbelt_string(path)))
    rules += [
        f"(allow file-read* file-write* (prefix {_seatbelt_string(path)}))" for path in prefixes
    ]
    if not network:
        rules.append("(deny network*)")
    return "".join(rules)


def confined(
    argv: Sequence[str],
    hidden: Sequence[Path],
    *,
    writable: Sequence[Path],
    writable_prefixes: Sequence[Path] = (),
    private: Sequence[Path] = (),
    readable: Sequence[Path] = (),
    home: tuple[Path, Path] | None = None,
    network: bool = True,
    platform: str = sys.platform,
    which: Callable[[str], str | None] = shutil.which,
    environ: Mapping[str, str],
) -> tuple[str, ...]:
    """``argv`` wrapped so the child cannot read ``hidden`` and writes only inside ``writable``.

    ``private`` are trees (the user's home) whose contents the child may not read, except under
    ``readable`` (what the engine needs to start: its binary, its login), ``writable`` and
    ``writable_prefixes``. ``writable_prefixes`` are files an engine saves by writing a sibling
    and renaming it over the file (``~/.claude.json`` with its ``.lock`` and ``.tmp.*``): every
    path that starts with one is readable and writable on macOS. bubblewrap has no prefix, so on
    Linux only the existing file is bound — and no mount point can be renamed onto, so such an
    engine cannot save its own state there.

    ``home`` is the answer to that on Linux: ``(the child's home, a directory bound there)``
    takes the place of the empty tmpfs the private home would get, so the engine's config file is
    a plain file in a writable directory and its save-and-rename works (#450). Prefixes inside
    that directory are not bound on top (a bind there would restore the mount point). The home
    must be one of ``private``. macOS ignores ``home``: Seatbelt has no mounts, and its prefix
    rule already allows the write.

    Raises ``SandboxUnavailable`` like ``sandboxed``, and for a prefix that overlaps a hidden path,
    a ``home`` outside ``private``, or a writable path that is a private tree or above one;
    ``PPMA_AGENT_SANDBOX=off`` returns ``argv``.
    """
    command = tuple(argv)
    if environ.get(SANDBOX_ENV) == "off":
        return command
    hide = [os.path.realpath(path) for path in hidden]
    write = [os.path.realpath(path) for path in writable]
    closed = [os.path.realpath(path) for path in private]
    read = [os.path.realpath(path) for path in readable]
    # The parent is resolved, not the file: a prefix need not exist yet.
    prefixes = [os.path.join(os.path.realpath(p.parent), p.name) for p in writable_prefixes]
    seed = (os.path.realpath(home[0]), os.path.realpath(home[1])) if home is not None else None
    if seed is not None:
        if seed[0] not in closed:
            raise SandboxUnavailable(f"the seeded home {seed[0]} is not one of the private paths")
        if not os.path.isdir(seed[1]):
            raise SandboxUnavailable(f"the seeded home {seed[1]} is not a directory")
    for path in write:
        # A writable tree above a private one reopens it on either platform (last rule wins on
        # macOS, the deeper mount wins on Linux). A path from the environment (the engine's
        # config dir) is refused here rather than silently granting the whole home.
        if any(Path(closed_path).is_relative_to(path) for closed_path in closed):
            raise SandboxUnavailable(f"writable path {path} would reopen a private tree")
    for prefix in prefixes:
        # Prefix rules come last on macOS: one inside a hidden path, or one that a hidden path
        # starts with, would reopen it. Refused as an unusable sandbox, so the ask fails closed.
        if any(_overlaps(prefix, path) for path in hide):
            raise SandboxUnavailable(f"writable prefix {prefix} overlaps a hidden path")
        # Inside a private tree is what a prefix is for (``~/.claude.json``); above one, it
        # would reopen the whole tree.
        if any(path.startswith(prefix) for path in closed):
            raise SandboxUnavailable(f"writable prefix {prefix} would reopen a private tree")
    if platform == "darwin":
        _refuse_exposed_secrets(environ)
        tool = which("sandbox-exec")
        if tool is not None:
            profile = confined_profile(
                hide, write, network=network, prefixes=prefixes, private=closed, readable=read
            )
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
            # A private or hidden tree is an empty tmpfs; what is readable is bound back read-only.
            # Inside a seeded home the prefix files are already plain files: binding one back
            # would rebuild the mount point its engine cannot save over. Deeper writable paths
            # (the engine's own state, ``~/.claude``) are still bound, after the home.
            writable_paths = [
                path
                for path in [*prefixes, *write]
                if seed is None or path in write or not Path(path).is_relative_to(seed[0])
            ]
            paths = {
                _HIDDEN: hide,
                _PRIVATE: closed,
                _READABLE: read,
                _WRITABLE: writable_paths,
            }
            for path, kind in _by_depth(paths):
                if not os.path.exists(path):
                    continue
                if seed is not None and path == seed[0]:
                    wrapper += ["--bind", seed[1], path]
                elif kind in (_HIDDEN, _PRIVATE):
                    wrapper += ["--tmpfs", path]
                elif kind == _READABLE:
                    wrapper += ["--ro-bind", path, path]
                else:
                    wrapper += ["--bind", path, path]
            return (*wrapper, "--", *command)
    raise _unavailable(platform)


def _overlaps(prefix: str, hidden: str) -> bool:
    """Whether a path-prefix rule for ``prefix`` would match anything under ``hidden``."""
    return Path(prefix).is_relative_to(hidden) or hidden.startswith(prefix)


def _by_depth(paths: Mapping[str, Sequence[str]]) -> list[tuple[str, str]]:
    """Each path with its kind, shallowest first; on a tie the stricter kind comes last."""
    found = [(path, kind) for kind, listed in paths.items() for path in listed]
    return sorted(found, key=lambda item: (len(Path(item[0]).parts), _TIE[item[1]]))


def _refuse_exposed_secrets(environ: Mapping[str, str]) -> None:
    exposed = [name for name in REFUSED_SECRETS if name in environ]
    if exposed:
        raise SandboxUnavailable(
            f"on macOS any process of this user can read {', '.join(exposed)} from PPMA's "
            "environment; keep the owner token in ~/.config/ppma/setup-token instead, or set "
            f"{SANDBOX_ENV}=off"
        )


def _unavailable(platform: str) -> SandboxUnavailable:
    if platform.startswith("win"):
        return SandboxUnavailable(
            "native Windows has no approved PPMA CLI process sandbox. "
            "For trusted local testing, run scripts/serve-windows-cli.ps1 "
            "-AllowUnsandboxedCli; this explicitly starts an unisolated CLI. "
            "Without that opt-in PPMA refuses to run the subprocess."
        )
    return SandboxUnavailable(
        f"no sandbox for the agent process on {platform} (macOS: sandbox-exec; Linux: install "
        f"bubblewrap); set {SANDBOX_ENV}=off to run it unsandboxed"
    )
