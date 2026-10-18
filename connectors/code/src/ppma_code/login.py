"""Start the connector at login: a plain LaunchAgent (PPMA#627).

Unlike eventkit, ``code`` needs no macOS privacy grant (it reads reflog files and calls GitHub),
so launchd runs its Python directly and owns the process: unloading the agent stops it. The agent
runs without ``--repo``, so it serves the saved repositories; with none saved it would exit at
once, so ``turn_on`` refuses instead. The installing shell's proxy variables are handed on, since
launchd's environment names none.
"""

from collections.abc import Mapping
from pathlib import Path

from ppma_bridge.sdk import login
from ppma_bridge.sdk.login import LoginAgent, LoginError, Runner

from ppma_code import config

LABEL = "com.ppma.connector.code.login"
LOG = Path("~/Library/Logs/ppma-code.log")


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
    run: Runner = login.run_command,
    home: Path | None = None,
    uid: int | None = None,
    platform: str | None = None,
) -> Path:
    """Install the agent and (re)start the connector; refuse when no repository is saved."""
    if not config.load_repos(data_dir):
        raise LoginError(
            "no repositories saved; run `ppma-code --repo PATH --login on` (repeat --repo)"
        )
    return login.install(loginagent, home=home, uid=uid, run=run, platform=platform)


def turn_off(
    *,
    run: Runner = login.run_command,
    home: Path | None = None,
    uid: int | None = None,
    platform: str | None = None,
) -> bool:
    """Stop the connector and remove its agent; ``False`` when none was installed."""
    return login.remove(LABEL, home=home, uid=uid, run=run, platform=platform)
