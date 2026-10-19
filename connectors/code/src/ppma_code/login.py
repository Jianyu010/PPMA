"""Start the connector at login (PPMA#627, #851).

Unlike eventkit, ``code`` needs no macOS privacy grant (it reads reflog files and calls GitHub).
macOS launchd owns the process; Windows uses a per-user Scheduled Task. Both serve saved
repositories and refuse to start when none are configured.
"""

import sys
from collections.abc import Mapping
from pathlib import Path

from ppma_bridge.sdk import login
from ppma_bridge.sdk.login import LoginAgent, LoginError, Runner

from ppma_code import config

LABEL = "com.ppma.connector.code.login"
LOG = Path("~/Library/Logs/ppma-code.log")


def log_path(platform: str | None = None, home: Path | None = None) -> Path:
    """Per-user connector log location on the selected host platform."""
    selected_platform = platform or sys.platform
    if selected_platform == "win32":
        root = home or Path.home()
        return root / "AppData" / "Local" / "PPMA" / "ppma-code.log"
    return LOG.expanduser()


def agent(
    python: Path,
    *,
    port: int,
    data_dir: Path,
    poll: float,
    no_dialogs: bool,
    log: Path,
    env: Mapping[str, str] | None = None,
) -> LoginAgent:
    """The LaunchAgent that runs ``python -m ppma_code.main`` on the saved repositories."""
    arguments = [
        str(python),
        "-m",
        "ppma_code.main",
        "--port",
        str(port),
        "--data-dir",
        str(data_dir),
        "--poll",
        str(poll),
    ]
    if no_dialogs:
        arguments.append("--no-dialogs")
    return LoginAgent(
        label=LABEL,
        arguments=tuple(arguments),
        log=log,
        environment=login.proxy_environment(env),
    )


def turn_on(
    loginagent: LoginAgent,
    data_dir: Path,
    *,
    run: Runner | None = None,
    home: Path | None = None,
    uid: int | None = None,
    platform: str | None = None,
) -> Path:
    """Install the agent and (re)start the connector; refuse when no repository is saved."""
    if not config.load_repos(data_dir):
        raise LoginError(
            "no repositories saved; run `ppma-code --repo PATH --login on` (repeat --repo)"
        )
    selected_platform = platform or sys.platform
    if selected_platform == "win32":
        from ppma_code import windows_login

        return windows_login.turn_on(loginagent, run=run or windows_login.run_command)
    return login.install(
        loginagent, home=home, uid=uid, run=run or login.run_command, platform=selected_platform
    )


def turn_off(
    *,
    run: Runner | None = None,
    home: Path | None = None,
    uid: int | None = None,
    platform: str | None = None,
) -> bool:
    """Stop the connector and remove its agent; ``False`` when none was installed."""
    selected_platform = platform or sys.platform
    if selected_platform == "win32":
        from ppma_code import windows_login

        return windows_login.turn_off(run=run or windows_login.run_command)
    return login.remove(
        LABEL, home=home, uid=uid, run=run or login.run_command, platform=selected_platform
    )


def is_installed(*, platform: str | None = None, home: Path | None = None) -> bool:
    """Whether this connector is configured to start at login on the selected platform."""
    selected_platform = platform or sys.platform
    if selected_platform == "win32":
        from ppma_code import windows_login

        return windows_login.installed()
    return login.installed(LABEL, home=home)
