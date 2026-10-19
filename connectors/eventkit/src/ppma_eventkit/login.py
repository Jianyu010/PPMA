"""Start the connector at login: a LaunchAgent that opens the app bundle (PPMA#627).

macOS grants Calendar and Reminders access to the app responsible for a process, so launchd must
not run Python directly (it would be refused without a prompt, like Terminal). The agent runs
``open -W <bundle>``: LaunchServices starts the bundle as its own responsible app, and ``-W``
keeps ``open`` alive while it runs, so launchd starts it again when it stops.

The bundle's connector is LaunchServices' process, not the agent's, so unloading the agent does
not stop it. Turning the agent on, refreshing it or turning it off therefore also stops a running
connector (``pkill`` on its own command line) before anything new starts.
"""

import re
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from ppma_bridge.sdk import login
from ppma_bridge.sdk.login import LoginAgent, Runner

from ppma_eventkit.bundle import BUNDLE_ID, make_bundle

LABEL = f"{BUNDLE_ID}.login"
LOG = Path("~/Library/Logs/ppma-eventkit.log")
STOP_WAIT_SECONDS = 5.0


def agent(bundle: Path, log: Path) -> LoginAgent:
    """The LaunchAgent that keeps ``bundle`` open."""
    return LoginAgent(
        label=LABEL,
        arguments=("/usr/bin/open", "-W", str(bundle)),
        log=log,
        associated_bundle=BUNDLE_ID,
    )


def connector_pattern(data_dir: Path) -> str:
    """A ``pkill -f`` pattern for the connector serving ``data_dir`` (its bundle's command line)."""
    prefix = _literal("-m ppma_eventkit.main --port ")
    return prefix + "[0-9]+ " + _literal(f"--data-dir {data_dir}") + "( |$)"


def stop_command(data_dir: Path) -> list[str]:
    """Stop a running connector for ``data_dir`` (exit 1 when none ran).

    ``--`` ends the options: the pattern starts with ``-m``, which ``pkill`` would read as one.
    """
    return ["/usr/bin/pkill", "-TERM", "-f", "--", connector_pattern(data_dir)]


def running_command(data_dir: Path) -> list[str]:
    """Exit 0 while a connector for ``data_dir`` still runs."""
    return ["/usr/bin/pgrep", "-f", "--", connector_pattern(data_dir)]


def stop_connector(
    data_dir: Path,
    run: Runner,
    sleep: Callable[[float], None] = time.sleep,
    wait: float = STOP_WAIT_SECONDS,
) -> None:
    """Stop the connector serving ``data_dir`` and wait, briefly, until it is gone."""
    if run(stop_command(data_dir)) != 0:
        return
    waited = 0.0
    while waited < wait and run(running_command(data_dir)) == 0:
        sleep(0.25)
        waited += 0.25


def turn_on(
    python: Path,
    forwarded: Sequence[str],
    data_dir: Path,
    *,
    bundle: Path,
    log: Path,
    run: Runner = login.run_command,
    sign: bool = True,
    home: Path | None = None,
    uid: int | None = None,
    platform: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Path:
    """(Re)write the bundle and its agent, stopping a running connector first; it then starts.

    The bundle's content depends only on Python's path and the arguments, so a re-run with the
    same ones writes the same signed bundle and keeps macOS's access grant.
    """
    login.remove(LABEL, home=home, uid=uid, run=run, platform=platform)
    stop_connector(data_dir, run, sleep)
    make_bundle(bundle, python, forwarded, log, sign=sign)
    return login.install(agent(bundle, log), home=home, uid=uid, run=run, platform=platform)


def turn_off(
    data_dir: Path,
    *,
    run: Runner = login.run_command,
    home: Path | None = None,
    uid: int | None = None,
    platform: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Remove the agent and stop the running connector; ``False`` when no agent was installed."""
    removed = login.remove(LABEL, home=home, uid=uid, run=run, platform=platform)
    stop_connector(data_dir, run, sleep)
    return removed


def _literal(text: str) -> str:
    """``text`` as a POSIX extended regular expression that matches only itself."""
    return re.sub(r"([.^$*+?()\[\]{}|\\])", r"\\\1", text)
