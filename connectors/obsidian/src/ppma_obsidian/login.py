"""Start the Obsidian connector at login on macOS (the #627 login item, for explicit vaults).

The connector never discovers vaults, so nothing can start it for the owner: the LaunchAgent
holds exactly the command the owner ran with ``--login on`` (limits, ``--allow-writes``,
``--no-dialogs``) and runs it now, at every login and again whenever it stops. The vaults are not
in the command: they are the saved list in the data directory, which ``--vault`` and PPMA's
*Vaults* edit (#1702), so a vault removed from PPMA stays removed at the next login. ``--login
refresh`` reloads that saved command on new code (an upgrade uses it), so no vault is typed twice,
and ``--login off`` stops the connector and removes the agent. Nothing here implies a flag: writes
are in the saved command only because the owner put them there. macOS only (launchd), like the other
standalone connectors' login items; Windows starts the connector by hand (README).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from ppma_bridge.sdk import login
from ppma_bridge.sdk.login import LoginAgent, Runner

LABEL = "com.ppma.connector.obsidian.login"
LOG = Path("~/Library/Logs/ppma-obsidian.log")


def agent(
    python: Path,
    *,
    port: int,
    data_dir: Path,
    poll: float,
    max_files: int,
    max_note_bytes: int,
    excludes: Sequence[str] = (),
    include_excerpts: bool = False,
    allow_writes: bool = False,
    no_dialogs: bool = False,
    log: Path,
    env: Mapping[str, str] | None = None,
) -> LoginAgent:
    """The LaunchAgent that runs ``python -m ppma_obsidian.main`` on exactly these choices."""
    arguments = [
        str(python),
        "-m",
        "ppma_obsidian.main",
        "--port",
        str(port),
        "--data-dir",
        str(data_dir),
        "--poll",
        str(poll),
        "--max-files",
        str(max_files),
        "--max-note-bytes",
        str(max_note_bytes),
    ]
    for pattern in excludes:
        arguments += ["--exclude", pattern]
    if include_excerpts:
        arguments.append("--include-excerpts")
    if allow_writes:
        arguments.append("--allow-writes")
    if no_dialogs:
        arguments.append("--no-dialogs")
    return LoginAgent(
        label=LABEL,
        arguments=tuple(arguments),
        log=log,
        environment=login.proxy_environment(env),
    )


def saved(*, home: Path | None = None) -> LoginAgent | None:
    """The command the owner turned on, as its LaunchAgent holds it; ``None`` when it is off."""
    return login.load(LABEL, home=home)


def turn_on(
    loginagent: LoginAgent,
    *,
    run: Runner | None = None,
    home: Path | None = None,
    uid: int | None = None,
    platform: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Path:
    """Install the agent and (re)start the connector on it (``sleep`` paces the reload)."""
    return login.install(
        loginagent,
        home=home,
        uid=uid,
        run=run or login.run_command,
        platform=platform,
        sleep=sleep,
    )


def turn_off(
    *,
    run: Runner | None = None,
    home: Path | None = None,
    uid: int | None = None,
    platform: str | None = None,
) -> bool:
    """Stop the connector and remove its agent; ``False`` when none was installed."""
    return login.remove(LABEL, home=home, uid=uid, run=run or login.run_command, platform=platform)


def is_installed(*, home: Path | None = None) -> bool:
    """Whether the connector is set to start at login."""
    return login.installed(LABEL, home=home)
