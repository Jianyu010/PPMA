"""``ppma-code``: run the Git & GitHub connector, then link it from PPMA's *Configure app*.

The connector serving loop and the CLI. It stores its repos and state under its own data directory,
keeps the GitHub token in the OS keyring (never a plaintext file, never logged), and runs
local-only when no token is set. An optional acting token of PPMA's own GitHub account makes its
claims assignments of that account (``acts_as: own_account``, ADR-0039). ``--check`` prints a
counts-only report and creates nothing.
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
from ppma_bridge.sdk.pairing import NativePairing
from ppma_bridge.sdk.paths import app_data_dir

from ppma_code import config, credentials, reflog
from ppma_code.app import CodeApp
from ppma_code.github import GitHub, GitHubError
from ppma_code.manifest import APP, VERSION, manifest
from ppma_code.repos import RepoList, folders_router
from ppma_code.sensor import HISTORY, Sensor
from ppma_code.settle import Settler
from ppma_code.tools import Tools
from ppma_contracts.manifest import ActsAs

DEFAULT_PORT = 8791


async def acting_login(github: GitHub, acting: GitHub | None) -> str | None:
    """The login of PPMA's own account, or ``None``: no acting token, the same login as the
    user's (then it is no account of PPMA's own), or GitHub not reachable to tell."""
    if acting is None:
        return None
    try:
        theirs, ours = await github.me(), await acting.me()
    except GitHubError as exc:
        logging.warning("Could not read the acting token's login (%s); acting as the user.", exc)
        return None
    if theirs == ours:
        logging.warning("The acting token is the user's own account (%s); ignoring it.", ours)
        return None
    return ours


async def check(
    repos: list[Path], github: GitHub | None, acting: GitHub | None = None
) -> dict[str, Any]:
    """The ``--check`` report: counts only, reads only, creates nothing."""
    report: dict[str, Any] = {
        "repos": len(repos),
        "reflogs": sum(len(reflog.logs(root)) for root in repos),
        "token_set": github is not None,
        "acts_as": ActsAs.USER.value,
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
        own = await acting_login(github, acting)
        if own is not None:
            report.update({"acts_as": ActsAs.OWN_ACCOUNT.value, "ppma_account": own})
    return report


async def _check(repos: list[Path], github: GitHub | None, acting: GitHub | None) -> dict[str, Any]:
    """Run :func:`check` and release the GitHub clients in the same event loop."""
    try:
        return await check(repos, github, acting)
    finally:
        for client in (github, acting):
            if client is not None:
                await client.aclose()


async def check_github_auth(github: GitHub) -> dict[str, str]:
    """Read only GitHub's /user endpoint; no issue/PR scan or OS credential mutation."""
    try:
        return {"github_auth": "ok", "github_user": await github.me()}
    finally:
        await github.aclose()


def github_auth_error(exc: GitHubError) -> str:
    """Safe, actionable failure classification without printing token or HTTP response body."""
    if exc.status == 401:
        return "GitHub token is invalid or expired. Run gh auth login and set it again."
    if exc.status == 403:
        return "GitHub denied access (403). Check the token, SSO and account authorization."
    if exc.status is None:
        return (
            "GitHub API is unreachable. Check https://api.github.com, system/HTTPS_PROXY "
            "settings and firewall, then retry."
        )
    return f"GitHub identity check failed (HTTP {exc.status})."


async def _acting_login(token: str, acting_token: str) -> str | None:
    """:func:`acting_login` on clients of its own event loop, closed after."""
    github, acting = GitHub(token), GitHub(acting_token)
    try:
        return await acting_login(github, acting)
    finally:
        await github.aclose()
        await acting.aclose()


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
    acting: GitHub | None = None,
    acting_as: str | None = None,
) -> FastAPI:
    """The connector's HTTP app: pairing and folder routes plus its poll and dialog loops.
    ``acting`` and ``acting_as`` are PPMA's own account's client and login, if it has one."""
    own = acting is not None and acting_as is not None
    declared = manifest(ActsAs.OWN_ACCOUNT if own else ActsAs.USER)
    placeholder = ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space=DEFAULT_SPACE,
        app=APP,
        app_version=VERSION,
        trust_env=False,
    )
    runtime = AppRuntime(declared, placeholder, data_dir / "app.db")
    clock = SystemClock()
    sensor = Sensor(repos, github, clock.now)
    tools = Tools(github, acting, acting_as) if github is not None else None
    codeapp = CodeApp(
        runtime, sensor, tools, asker, clock, poll_seconds=poll_seconds, settler=Settler()
    )
    address = f"http://127.0.0.1:{port}"
    pairing = NativePairing(runtime, declared, data_dir / "app.db", address)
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
            for client in (github, acting):
                if client is not None:
                    await client.aclose()

    app = FastAPI(title="PPMA connector: Git & GitHub", lifespan=lifespan)
    app.include_router(pairing.router())
    app.include_router(folders_router(repos_list, pairing.guard))
    return app


def login_command(args: argparse.Namespace, data_dir: Path) -> None:
    """``--login on|off|refresh``: serve the saved repositories at every login (#627).

    ``on`` installs the platform login item and starts the connector; ``refresh`` does the same
    only when the login item is already installed (an upgrade uses it); ``off`` stops it and
    removes the login item. The data directory, the saved token and the link are untouched.
    """
    from ppma_bridge.sdk.login import LoginError

    from ppma_code import login

    try:
        if args.login == "off":
            removed = login.turn_off()
            print("Stopped; it no longer starts at login." if removed else "It was not on.")
            return
        if args.login == "refresh" and not login.is_installed():
            print("Not set to start at login; nothing to refresh.")
            return
        log = login.log_path()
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
    parser.add_argument("--login-fallback", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--set-token", action="store_true", help="read a token from stdin and save it"
    )
    parser.add_argument("--forget-token", action="store_true", help="delete the saved token")
    parser.add_argument(
        "--set-acting-token",
        action="store_true",
        help="read the token of PPMA's own GitHub account from stdin and save it",
    )
    parser.add_argument(
        "--forget-acting-token", action="store_true", help="delete the saved acting token"
    )
    parser.add_argument(
        "--check", action="store_true", help="print what can be seen (counts only), create nothing"
    )
    parser.add_argument(
        "--check-auth",
        action="store_true",
        help="verify only the saved GitHub token through GET /user (no repo or activity scan)",
    )
    parser.add_argument(
        "--login",
        choices=["on", "off", "refresh"],
        help="on: serve the saved repos at every login (macOS LaunchAgent or "
        "Windows Scheduled Task); off: stop; refresh: restart if on",
    )
    args = parser.parse_args()
    if args.login and (args.check or args.check_auth):
        parser.error("--login and --check/--check-auth do not go together")
    if args.check_auth and (
        args.check
        or args.set_token
        or args.set_acting_token
        or args.forget_token
        or args.forget_acting_token
        or args.add_repo
        or args.remove_repo
        or args.repo
    ):
        parser.error("--check-auth cannot change tokens or repositories or run --check")
    if args.login_fallback and (args.login or args.check or args.check_auth):
        parser.error("--login-fallback is reserved for the Windows startup entry")
    editing = bool(args.add_repo or args.remove_repo)
    if editing and (args.repo or args.check):
        parser.error("--add-repo/--remove-repo go with neither --repo nor --check")

    if args.set_token or args.set_acting_token:
        acting = bool(args.set_acting_token)
        flag = "--set-acting-token" if acting else "--set-token"
        token = sys.stdin.readline().strip()
        if not token:
            sys.exit(f"No token on stdin; try `gh auth token | ppma-code {flag}`.")
        try:
            credentials.set_token(token, acting=acting)
        except KeyringError as exc:
            sys.exit(f"Could not save the token: no usable keyring ({type(exc).__name__}).")
        print(f"Saved the {'acting ' if acting else ''}GitHub token in the keyring.")
        return
    if args.forget_token or args.forget_acting_token:
        acting = bool(args.forget_acting_token)
        credentials.forget_token(acting=acting)
        print(f"Forgot the saved {'acting ' if acting else ''}GitHub token.")
        return

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    data_dir = args.data_dir.expanduser()
    if args.check_auth:
        token = credentials.get_token()
        if not token:
            parser.error("No GitHub token saved. Use gh auth token | ppma-code --set-token.")
        try:
            print(json.dumps(asyncio.run(check_github_auth(GitHub(token)))))
        except GitHubError as exc:
            parser.error(github_auth_error(exc))
        return
    if args.login_fallback:
        if sys.platform != "win32":
            parser.error("--login-fallback is only available on Windows")
        from ppma_code.windows_login import record_current_process

        record_current_process()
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
    acting_token = credentials.get_token(acting=True) if token else None
    github = GitHub(token) if token else None

    if args.check:
        acting_client = GitHub(acting_token) if acting_token else None
        print(json.dumps(asyncio.run(_check(repos, github, acting_client)), indent=1))
        return

    if github is None:
        print("No GitHub token set; sensing local Git only. Use --set-token to add GitHub.")
    own: str | None = None
    if token and acting_token:
        own = asyncio.run(_acting_login(token, acting_token))
    app = build(
        repos,
        github,
        choose_asker(args.no_dialogs),
        data_dir,
        args.port,
        args.poll,
        GitHub(acting_token) if own and acting_token else None,
        own,
    )
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
