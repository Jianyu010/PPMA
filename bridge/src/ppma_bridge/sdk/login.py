"""Keep a standalone app running at login: one per-user macOS LaunchAgent per app (PPMA#627).

A standalone connector (eventkit, code) is its own process, not hosted by the bridge, so nothing
starts it after a restart. This module writes ``~/Library/LaunchAgents/<label>.plist`` and loads
it into the user's GUI session (``launchctl bootstrap gui/<uid>``), so launchd starts the app at
login and again whenever it stops. It names no app: each connector builds its own ``LoginAgent``.

Everything that touches the system goes through a ``Runner`` (default: run the command), so the
plist and the commands are tested offline. macOS only; another system raises ``LoginError``.
"""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import time
import xml.parsers.expat
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

Runner = Callable[[Sequence[str]], int]
"""Runs one command and returns its exit status."""

LAUNCHCTL = "/bin/launchctl"

STILL_UNLOADING = 5
"""``bootstrap``'s exit (EIO) while launchd is still stopping a job ``bootout`` just removed."""

UNLOAD_WAIT_SECONDS = 30.0
"""How long a reload waits for the job ``bootout`` removed to be gone: past launchd's default
``ExitTimeOut`` (20 s), after which it SIGKILLs a job that does not stop."""

UNLOAD_POLL_SECONDS = 0.25

LOAD_ATTEMPTS = 4
LOAD_RETRY_SECONDS = 0.5
"""A last few tries when ``bootstrap`` still says 5; a 5 that stays is reported, not waited on."""

PROXY_VARIABLES = (
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "https_proxy",
    "http_proxy",
    "all_proxy",
    "no_proxy",
)
"""Kept from the installing shell: launchd's environment names no proxy (compare PPMA#581)."""


class LoginError(RuntimeError):
    """The login agent could not be installed or removed."""


@dataclass(frozen=True)
class LoginAgent:
    """One app's LaunchAgent: what launchd runs, where its output goes, how it restarts."""

    label: str
    arguments: tuple[str, ...]
    log: Path
    environment: Mapping[str, str] = field(default_factory=dict)
    throttle_seconds: int = 30
    """Least time between two starts, so an app that exits at once does not spin."""
    associated_bundle: str | None = None
    """The app bundle this agent belongs to (System Settings → Login Items shows its name)."""

    def plist(self) -> bytes:
        """The LaunchAgent property list: run at load, restart whenever it stops."""
        info: dict[str, object] = {
            "Label": self.label,
            "ProgramArguments": list(self.arguments),
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": self.throttle_seconds,
            "ProcessType": "Background",
            "StandardOutPath": str(self.log),
            "StandardErrorPath": str(self.log),
        }
        if self.environment:
            info["EnvironmentVariables"] = dict(self.environment)
        if self.associated_bundle:
            info["AssociatedBundleIdentifiers"] = [self.associated_bundle]
        return plistlib.dumps(info)


def agent_path(label: str, home: Path | None = None) -> Path:
    """Where ``label``'s plist lives: ``~/Library/LaunchAgents/<label>.plist``."""
    return (home or Path.home()) / "Library" / "LaunchAgents" / f"{label}.plist"


def installed(label: str, home: Path | None = None) -> bool:
    """Whether ``label`` has a LaunchAgent plist (it then starts at the next login)."""
    return agent_path(label, home).exists()


def load(label: str, home: Path | None = None) -> LoginAgent | None:
    """The agent ``label``'s plist describes, or ``None`` when there is none or it is not one.

    An app whose start needs the owner's explicit choices (Obsidian's vaults) cannot be rebuilt
    from defaults: a refresh after an upgrade reloads what the owner turned on instead.
    """
    try:
        info = plistlib.loads(agent_path(label, home).read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException, xml.parsers.expat.ExpatError):
        # A truncated XML plist is an ExpatError, not an InvalidFileException (#1700).
        return None
    if not isinstance(info, dict) or info.get("Label") != label:
        return None
    arguments = info.get("ProgramArguments")
    log = info.get("StandardOutPath")
    if not _strings(arguments) or not arguments or not isinstance(log, str):
        return None
    environment = info.get("EnvironmentVariables", {})
    if (
        not isinstance(environment, dict)
        or not _strings(list(environment))
        or not _strings(list(environment.values()))
    ):
        environment = {}
    throttle = info.get("ThrottleInterval", 30)
    bundles = info.get("AssociatedBundleIdentifiers")
    return LoginAgent(
        label=label,
        arguments=tuple(arguments),
        log=Path(log),
        environment=dict(environment),
        throttle_seconds=throttle if isinstance(throttle, int) else 30,
        associated_bundle=bundles[0] if _strings(bundles) and bundles else None,
    )


def _strings(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def unload_command(label: str, uid: int) -> list[str]:
    """Stop the agent and forget it for this session (exits nonzero when it was not loaded)."""
    return [LAUNCHCTL, "bootout", f"gui/{uid}/{label}"]


def loaded_command(label: str, uid: int) -> list[str]:
    """Exit 0 while ``label`` is still loaded in the user's GUI session."""
    return [LAUNCHCTL, "print", f"gui/{uid}/{label}"]


def load_command(path: Path, uid: int) -> list[str]:
    """Load the agent into the user's GUI session; with ``RunAtLoad`` it starts at once."""
    return [LAUNCHCTL, "bootstrap", f"gui/{uid}", str(path)]


def proxy_environment(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """The proxy variables of ``env`` (default: this process), to hand to the agent."""
    values = os.environ if env is None else env
    return {name: values[name] for name in PROXY_VARIABLES if values.get(name)}


def run_command(argv: Sequence[str]) -> int:
    """The default ``Runner``: run ``argv``, keep its output off ours, return its status."""
    return subprocess.run(list(argv), check=False, capture_output=True).returncode


def install(
    agent: LoginAgent,
    *,
    home: Path | None = None,
    uid: int | None = None,
    run: Runner = run_command,
    platform: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Path:
    """Write ``agent``'s plist and (re)load it, which (re)starts the app now and at each login.

    An agent already loaded is unloaded first, so this also restarts the app on new code.
    ``bootout`` returns while launchd is still stopping a running job, and a ``bootstrap`` of the
    same label in that window fails with 5, which left no agent at all (PPMA#672). So after a
    ``bootout`` that removed a job, the load waits until ``launchctl print`` no longer finds the
    label (at most ``UNLOAD_WAIT_SECONDS``), and a 5 is still tried a few more times. A
    ``bootout`` that removed nothing waits for nothing, so a 5 that cannot clear fails quickly.
    """
    _require_macos(platform or sys.platform)
    user = os.getuid() if uid is None else uid
    path = agent_path(agent.label, home)
    path.parent.mkdir(parents=True, exist_ok=True)
    agent.log.parent.mkdir(parents=True, exist_ok=True)
    if run(unload_command(agent.label, user)) == 0:
        _wait_until_unloaded(agent.label, user, run, sleep)
    partial = path.with_suffix(".plist.partial")
    partial.write_bytes(agent.plist())
    partial.chmod(0o644)
    partial.replace(path)
    status = run(load_command(path, user))
    for _ in range(LOAD_ATTEMPTS - 1):
        if status != STILL_UNLOADING:
            break
        sleep(LOAD_RETRY_SECONDS)
        status = run(load_command(path, user))
    if status != 0:
        raise LoginError(f"launchctl could not load {path} (exit {status})")
    return path


def _wait_until_unloaded(label: str, uid: int, run: Runner, sleep: Callable[[float], None]) -> None:
    """Poll until launchd has finished removing ``label`` (bounded; the load decides then)."""
    waited = 0.0
    while waited < UNLOAD_WAIT_SECONDS and run(loaded_command(label, uid)) == 0:
        sleep(UNLOAD_POLL_SECONDS)
        waited += UNLOAD_POLL_SECONDS


def remove(
    label: str,
    *,
    home: Path | None = None,
    uid: int | None = None,
    run: Runner = run_command,
    platform: str | None = None,
) -> bool:
    """Stop ``label``'s agent and delete its plist; ``False`` when there was none."""
    _require_macos(platform or sys.platform)
    user = os.getuid() if uid is None else uid
    path = agent_path(label, home)
    run(unload_command(label, user))
    if not path.exists():
        return False
    path.unlink()
    return True


def _require_macos(platform: str) -> None:
    if platform != "darwin":
        raise LoginError("starting at login is built for macOS only (launchd)")
