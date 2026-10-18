"""``ppma-code``: run the Git & GitHub connector, then link it from PPMA's *Link your apps*.

The connector serving loop and the CLI. It stores its repos and state under its own data directory,
keeps the GitHub token in the OS keyring (never a plaintext file, never logged), and runs
local-only when no token is set. ``--check`` prints a counts-only report and creates nothing.
"""

import argparse
import asyncio
import json
import logging
import platform
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI
from keyring.errors import KeyringError
from ppma_bridge.client import ContractClient
from ppma_bridge.local import DEFAULT_SPACE
from ppma_bridge.sdk import AppRuntime, SystemClock
from ppma_bridge.sdk.dialogs import Asker, NullAsker, mac_asker
from ppma_bridge.sdk.paths import app_data_dir

from ppma_code import config, credentials, reflog
from ppma_code.app import CodeApp
from ppma_code.github import GitHub
from ppma_code.manifest import APP, MANIFEST, VERSION
from ppma_code.pairing import Pairing
from ppma_code.repos import RepoList, folders_router
from ppma_code.sensor import HISTORY, Sensor
from ppma_code.tools import Tools

DEFAULT_PORT = 8791


async def check(repos: list[Path], github: GitHub | None) -> dict[str, Any]:
    """The ``--check`` report: counts only, reads only, creates nothing."""
    report: dict[str, Any] = {
        "repos": len(repos),
        "reflogs": sum(len(reflog.logs(root)) for root in repos),
        "token_set": github is not None,
    }
    if github is not None:
        now = datetime.now(UTC)
        hits = [
            *(await github.involved(now - HISTORY)),
            *(await github.involved(None, open_only=True)),
        ]
        keys = {
            f"{'/'.join(hit['repository_url'].split('/')[-2:])}#{hit['number']}" for hit in hits
        }
        report.update({"github_user": await github.me(), "items": len(keys)})
    return report


async def _check(repos: list[Path], github: GitHub | None) -> dict[str, Any]:
    """Run :func:`check` and release the GitHub client in the same event loop."""
    try:
        return await check(repos, github)
    finally:
        if github is not None:
            await github.aclose()


def choose_asker(no_dialogs: bool) -> Asker:
    """PPMA's desktop app, else macOS dialogs; silent off a Mac or with ``--no-dialogs``."""
    if no_dialogs or platform.system() != "Darwin":
        return NullAsker()
    return mac_asker()


def build(
    repos: list[Path],
    github: GitHub | None,
    asker: Asker,
    data_dir: Path,
    port: int,
    poll_seconds: float,
) -> FastAPI:
    """The connector's HTTP app: pairing and folder routes plus its poll and dialog loops."""
    manifest = MANIFEST
    placeholder = ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space=DEFAULT_SPACE,
        app=APP,
        app_version=VERSION,
        trust_env=False,
    )
    runtime = AppRuntime(manifest, placeholder, data_dir / "app.db")
    clock = SystemClock()
    sensor = Sensor(repos, github, clock.now)
    tools = Tools(github) if github is not None else None
    codeapp = CodeApp(runtime, sensor, tools, asker, clock, poll_seconds=poll_seconds)
    address = f"http://127.0.0.1:{port}"
    pairing = Pairing(runtime, manifest, data_dir / "app.db", address)
    repos_list = RepoList(data_dir, codeapp)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        advert = asyncio.create_task(pairing.run(), name=f"{APP}-pairing")
        try:
            await asyncio.wait_for(pairing.ready.wait(), timeout=10)
        except BaseException:
            advert.cancel()
            await asyncio.gather(advert, return_exceptions=True)
            runtime.close()
            await placeholder.aclose()
            raise
        workers = [
            asyncio.create_task(codeapp.poll_loop(pairing), name=f"{APP}-poll"),
            asyncio.create_task(codeapp.dialogs_loop(pairing), name=f"{APP}-dialogs"),
            asyncio.create_task(repos_list.watch(poll_seconds), name=f"{APP}-repos"),
        ]
        try:
            yield
        finally:
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            advert.cancel()
            await asyncio.gather(advert, return_exceptions=True)
            runtime.close()
            await placeholder.aclose()
            if github is not None:
                await github.aclose()

    app = FastAPI(title="PPMA connector: Git & GitHub", lifespan=lifespan)
    app.include_router(pairing.router())
    app.include_router(folders_router(repos_list, pairing.guard))
    return app


def login_command(args: argparse.Namespace, data_dir: Path) -> None:
    """``--login on|off|refresh``: serve the saved repositories at every login (#627).

    ``on`` installs the LaunchAgent and (re)starts the connector; ``refresh`` does the same only
    when the agent is already installed (an upgrade uses it); ``off`` stops it and removes the
    agent. The data directory, the saved token and the link are untouched either way.
    """
    from ppma_bridge.sdk.login import LoginError, installed

    from ppma_code import login

    try:
        if args.login == "off":
            removed = login.turn_off()
            print("Stopped; it no longer starts at login." if removed else "It was not on.")
            return
        if args.login == "refresh" and not installed(login.LABEL):
            print("Not set to start at login; nothing to refresh.")
            return
        log = login.LOG.expanduser()
        agent = login.agent(
            Path(sys.executable),
            port=args.port,
            data_dir=data_dir,
            poll=args.poll,
            no_dialogs=args.no_dialogs,
            log=log,
        )
        login.turn_on(agent, data_dir)
    except LoginError as error:
        sys.exit(f"Could not set the connector to start at login: {error}")
    print(f"Started; it serves the saved repositories at every login. Log: {log}")


def edit_repos(add: list[Path], remove: list[Path], data_dir: Path) -> None:
    """``--add-repo`` / ``--remove-repo``: edit the saved list in place and print it (#663)."""
    repos: list[Path] = config.load_repos(data_dir)
    refused: config.RepoError | None = None
    try:
        for path in add:
            repos = config.add_repo(data_dir, path)
        for path in remove:
            repos = config.remove_repo(data_dir, path)
    except config.RepoError as error:
        refused = error  # the edits before it are saved: show them, then say what was refused
    print("Watching (a running connector picks this up at its next poll):")
    for root in repos:
        print(f"  {root}")
    if refused is not None:
        sys.exit(str(refused))


def main() -> None:
    parser = argparse.ArgumentParser(prog="ppma-code", description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--data-dir", type=Path, default=app_data_dir(APP))
    parser.add_argument(
        "--repo",
        type=Path,
        action="append",
        default=[],
        metavar="PATH",
        help="watch these repositories (repeatable); replaces the saved list",
    )
    parser.add_argument(
        "--add-repo",
        type=Path,
        action="append",
        default=[],
        metavar="PATH",
        help="add a repository to the saved list (repeatable); a running connector picks it up",
    )
    parser.add_argument(
        "--remove-repo",
        type=Path,
        action="append",
        default=[],
        metavar="PATH",
        help="remove a repository from the saved list (repeatable)",
    )
    parser.add_argument("--poll", type=float, default=60.0, help="seconds between polls")
    parser.add_argument("--no-dialogs", action="store_true", help="log notifications, never ask")
    parser.add_argument(
        "--set-token", action="store_true", help="read a token from stdin and save it"
    )
    parser.add_argument("--forget-token", action="store_true", help="delete the saved token")
    parser.add_argument(
        "--check", action="store_true", help="print what can be seen (counts only), create nothing"
    )
    parser.add_argument(
        "--login",
        choices=["on", "off", "refresh"],
        help="on: serve the saved repos at every login (macOS LaunchAgent); "
        "off: stop and no longer start; refresh: restart it if it is on",
    )
    args = parser.parse_args()
    if args.login and args.check:
        parser.error("--login and --check do not go together")
    editing = bool(args.add_repo or args.remove_repo)
    if editing and (args.repo or args.check):
        parser.error("--add-repo/--remove-repo go with neither --repo nor --check")

    if args.set_token:
        token = sys.stdin.readline().strip()
        if not token:
            sys.exit("No token on stdin; try `gh auth token | ppma-code --set-token`.")
        try:
            credentials.set_token(token)
        except KeyringError as exc:
            sys.exit(f"Could not save the token: no usable keyring ({type(exc).__name__}).")
        print("Saved the GitHub token in the keyring.")
        return
    if args.forget_token:
        credentials.forget_token()
        print("Forgot the saved GitHub token.")
        return

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    data_dir = args.data_dir.expanduser()
    if editing:
        edit_repos(args.add_repo, args.remove_repo, data_dir)
        if not args.login:
            return
    if args.repo:
        repos = [path.expanduser() for path in args.repo]
        if not args.check:
            config.save_repos(data_dir, repos)
    else:
        repos = config.load_repos(data_dir)
    if args.login:
        login_command(args, data_dir)
        return
    if not repos and not args.check:
        sys.exit("No repositories configured: pass --repo PATH (repeatable).")

    token = credentials.get_token()
    github = GitHub(token) if token else None

    if args.check:
        print(json.dumps(asyncio.run(_check(repos, github)), indent=1))
        return

    if github is None:
        print("No GitHub token set; sensing local Git only. Use --set-token to add GitHub.")
    app = build(repos, github, choose_asker(args.no_dialogs), data_dir, args.port, args.poll)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
