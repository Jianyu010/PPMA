"""``ppma-feishu``: run the Feishu/Lark connector, then link it from PPMA's *Configure app*.

The connector serves the standard local pairing routes (the App SDK's ``NativePairing``), senses
the chats its app belongs to on a poll, and shows each approved send as a plain question before
anything leaves (``effect: send`` is always asked). ``--set-app-id`` and ``--set-app-secret`` read
the app registration from stdin into the OS keyring; nothing sensitive is ever printed.

``--check`` prints a counts-only report and mints one token: it reads, and sends nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI
from keyring.errors import KeyringError
from ppma_bridge.client import ContractClient
from ppma_bridge.local import DEFAULT_SPACE
from ppma_bridge.sdk import AppRuntime, SystemClock, accept, reject
from ppma_bridge.sdk.dialogs import (
    ALLOW,
    DONT_ALLOW,
    LATER,
    Asker,
    DesktopAsker,
    NoAnswer,
    NullAsker,
    Snooze,
    confirm_question,
    mac_asker,
)
from ppma_bridge.sdk.pairing import NativePairing
from ppma_bridge.sdk.paths import app_data_dir

from ppma_feishu import credentials, store
from ppma_feishu.api import (
    BASE_FEISHU,
    BASE_LARK,
    AuthError,
    FeishuAPI,
    ProviderError,
    RateLimited,
)
from ppma_feishu.connector import FeishuConnector, TenantMismatch
from ppma_feishu.manifest import APP, VERSION, manifest

logger = logging.getLogger(__name__)

DEFAULT_PORT = 8792
DEFAULT_POLL = 30.0
CONFIRM_INTERVAL = 2.0
MAX_DIALOG = 3600.0
"""Longest a send's approval dialog waits: an hour, however far off its deadline."""
LOG_LABEL = "com.ppma.connector.feishu.login"

BASES = {"feishu": BASE_FEISHU, "lark": BASE_LARK}
"""The explicit region choice: a connector talks to exactly one open-platform root."""


def choose_asker(no_dialogs: bool) -> Asker:
    """PPMA's desktop app (which shows the question in the Inbox); macOS dialogs back it up.

    Off macOS the desktop app is still reachable, so a Windows or Linux connector asks there
    instead of falling silent. Only ``--no-dialogs`` disables every surface; a send then waits
    unanswered until its deadline and is never executed.
    """
    if no_dialogs:
        return NullAsker()
    if sys.platform == "darwin":
        return mac_asker()
    return DesktopAsker(NullAsker())


async def _status(runtime: AppRuntime, state: str, reason: str, last: dict[str, str]) -> None:
    """Report a changed upstream state as ``app.status``; an unchanged one is not repeated."""
    signature = f"{state}\u0000{reason}"
    if last.get("signature") == signature:
        return
    last["signature"] = signature
    await runtime.emit(
        "app.status",
        {"state": state, "reason": reason, "since": datetime.now(UTC).isoformat()},
    )


async def poll_loop(
    connector: FeishuConnector,
    runtime: AppRuntime,
    pairing: NativePairing,
    poll_seconds: float,
) -> None:
    """Sense until cancelled; each failure is reported and paced, never hidden."""
    last: dict[str, str] = {}
    delay = 1.0
    while True:
        client = pairing.client
        if client is None or not client.stream_connected:
            delay = 1.0
        else:
            try:
                await connector.sync()
            except TenantMismatch as exc:
                await _status(runtime, "degraded", str(exc), last)
                delay = max(60.0, poll_seconds)
            except AuthError as exc:
                await _status(runtime, "disconnected", str(exc), last)
                delay = max(60.0, poll_seconds)
            except RateLimited as exc:
                await _status(
                    runtime,
                    "degraded",
                    "Feishu is rate-limiting this app; PPMA slows down and tries again.",
                    last,
                )
                delay = max(exc.retry_after, 5.0)
            except ProviderError as exc:
                await _status(
                    runtime,
                    "degraded",
                    f"Chat sync is unavailable (HTTP {exc.status}).",
                    last,
                )
                delay = min(max(5.0, delay * 2), 300.0)
            except Exception:
                logger.exception("Chat sync failed; trying again shortly.")
                await _status(runtime, "degraded", "Chat sync failed; PPMA retries.", last)
                delay = max(30.0, poll_seconds)
            else:
                await _status(runtime, "ok", "Chat sync is current.", last)
                delay = poll_seconds
        await asyncio.sleep(delay)


_BIDI = frozenset([0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)])
"""Bidi controls reorder what a reader sees without changing the bytes; the question drops them."""

_ESCAPES = str.maketrans(
    {
        **{chr(code): f"\\u{code:04x}" for code in _BIDI},
        "\u0085": "\\u0085",
        "\u2028": "\\u2028",
        "\u2029": "\\u2029",
    }
)


def _one_line(value: object) -> str:
    """A provider-supplied string as one line: a newline or bidi control could mislead the owner."""
    text = "".join(char for char in str(value) if ord(char) not in _BIDI)
    return " ".join(text.split())


def _quoted(text: str) -> str:
    """The message as one JSON line a person can read.

    ``json.dumps`` escapes ``\\n`` and quotes; ``ensure_ascii=False`` keeps Chinese readable. The
    Unicode line separators and bidi controls are not escaped by either, but a display breaks or
    reorders a line on them, so they are spelled out too: the text can never pose as a field of
    the question or read in a different order than the bytes that are sent.
    """
    return json.dumps(text, ensure_ascii=False).translate(_ESCAPES)


def approval_prompt(connector: FeishuConnector, args: dict[str, Any]) -> dict[str, Any]:
    """What the owner sees before allowing a send: chat, workspace, label and exact text.

    The command's own args should be exactly ``{chat_id, text}``. This adds the context the
    person needs to judge it, without changing what the app will execute: the chat's provider
    name and id as separate fields, the workspace that chat belongs to (with any difference from
    the connector's binding stated), and the ``personal`` label the manifest declares for
    everything this connector reads. Nothing in the command is echoed as
    a field: the text is one JSON string literal, and an unexpected argument is only reported.
    PPMA has already cleared the command for this target under its flow policy before the app
    sees it.
    """
    chat_id = args.get("chat_id")
    with connector.runtime.transaction() as conn:
        chat = store.chat(conn, chat_id) if isinstance(chat_id, str) else None
        stored_tenant = store.tenant(conn)
        bound = _one_line(stored_tenant) if stored_tenant else ""
    workspace = bound or "not observed yet"
    if chat is not None:
        name = _one_line(chat["name"]) if chat["name"] else ""
        chat_label = _one_line(chat["chat_id"])
        destination = name or "unnamed chat"
        chat_tenant = _one_line(chat["tenant_key"]) if chat["tenant_key"] else ""
        if chat_tenant and bound and chat_tenant != bound:
            # The chat itself says which workspace it is in; never hide a mismatch behind the
            # connector's own binding (the send is refused later, but the owner should see why).
            workspace = f"{chat_tenant} (chat differs from bound {bound})"
        elif chat_tenant or bound:
            workspace = chat_tenant or bound
    else:
        destination = "unknown chat"
        chat_label = _one_line(chat_id) if chat_id is not None else "unknown chat"
    declared = next(
        (event for event in manifest().emits if event.type == "feishu.message_received"), None
    )
    label = declared.sensitivity.value if declared and declared.sensitivity else "unlabelled"
    text = args.get("text", "")
    shown: dict[str, Any] = {
        "chat": destination,
        "chat_id": chat_label,
        "workspace": workspace,
        "sensitivity": f"{label} (declared)",
        # A JSON string literal keeps every character of the message — newlines included — on
        # one line, so the text itself cannot forge any of the fields above.
        "text": _quoted(text if isinstance(text, str) else str(text)),
    }
    if set(args) - {"chat_id", "text"}:
        # The send schema forbids extra fields; say so rather than echo or hide them.
        shown["arguments"] = "unexpected fields: this command will be refused, not sent"
    return shown


async def confirm_pending(
    connector: FeishuConnector, asker: Asker, seen: set[str], snoozed: Snooze
) -> None:
    """Show each asked send; Allow/Don't allow answers it, anything else asks again later."""
    runtime = connector.runtime
    pending = runtime.pending_confirmations()
    ids = {confirmation.command_id for confirmation in pending}
    seen &= ids  # forget answered ones
    snoozed.keep(ids)
    for confirmation in pending:
        now = datetime.now(UTC).timestamp()
        if confirmation.command_id in seen or not snoozed.due(confirmation.command_id, now):
            continue
        tool = manifest().tool(confirmation.tool)
        # Build the question before marking it seen: a transient store error must not skip this
        # send's approval for the rest of the process's life.
        question = confirm_question(
            tool.description if tool is not None else confirmation.tool,
            approval_prompt(connector, confirmation.args),
            rationale=confirmation.rationale,
            decision_id=confirmation.decision_id,
            space=confirmation.space,
        )
        left = (
            MAX_DIALOG
            if confirmation.expires_at is None
            else (confirmation.expires_at - datetime.now(UTC)).total_seconds()
        )
        seen.add(confirmation.command_id)
        try:
            answer = await asker.choose(
                question.heading,
                question.prompt,
                question.choices,
                min(max(left, 0.0), MAX_DIALOG),
                kind="decision",
                why=question.why,
                app=APP,
            )
        except NoAnswer:
            # Nobody answered: show it again on a later pass; the SDK expires it at its deadline.
            seen.discard(confirmation.command_id)
            continue
        try:
            if answer == ALLOW:
                await runtime.confirm(confirmation.command_id, accept)
            elif answer == DONT_ALLOW:
                await runtime.confirm(confirmation.command_id, reject)
            else:
                # Closed without a choice, or put off: silence is not a refusal; ask again.
                seen.discard(confirmation.command_id)
                if answer == LATER:
                    snoozed.later(confirmation.command_id, now)
        except KeyError:
            logger.info("Confirmation %s was no longer pending.", confirmation.command_id)


async def confirm_loop(connector: FeishuConnector, asker: Asker) -> None:
    """Show pending approvals until cancelled."""
    seen: set[str] = set()
    snoozed = Snooze()
    while True:
        try:
            await confirm_pending(connector, asker, seen, snoozed)
        except Exception:
            logger.exception("Showing a confirmation failed; trying again shortly.")
        await asyncio.sleep(CONFIRM_INTERVAL)


def build(
    api: FeishuAPI,
    data_dir: Path,
    port: int,
    poll_seconds: float,
    asker: Asker,
) -> FastAPI:
    """The connector's HTTP app: pairing routes plus its poll and approval loops."""
    declared = manifest()
    placeholder = ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space=DEFAULT_SPACE,
        app=APP,
        app_version=VERSION,
        trust_env=False,
    )
    runtime = AppRuntime(declared, placeholder, data_dir / "app.db")
    connector = FeishuConnector(runtime, api, clock=SystemClock(), poll_interval=poll_seconds)
    address = f"http://127.0.0.1:{port}"
    pairing = NativePairing(runtime, declared, data_dir / "app.db", address)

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
            asyncio.create_task(
                poll_loop(connector, runtime, pairing, poll_seconds), name=f"{APP}-poll"
            ),
            asyncio.create_task(confirm_loop(connector, asker), name=f"{APP}-confirm"),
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
            await api.aclose()

    app = FastAPI(title="PPMA connector: Feishu / Lark", lifespan=lifespan)
    app.include_router(pairing.router())
    return app


async def _check(data_dir: Path) -> dict[str, Any]:
    """The ``--check`` report: counts only, one token, and nothing sent."""
    report: dict[str, Any] = {"linked_store": False, "credentials": False}
    identity = credentials.get()
    report["credentials"] = identity is not None
    path = data_dir / "app.db"
    if path.exists():
        import sqlite3

        with suppress(sqlite3.Error):
            conn = sqlite3.connect(path)
            try:
                with conn:
                    store.prepare(conn)
                    report.update(store.counts(conn))
            finally:
                conn.close()
            report["linked_store"] = True
    if identity is not None:
        api = FeishuAPI(identity)
        try:
            await api.ping()
            report["token"] = True
        except (AuthError, ProviderError) as exc:
            report["token"] = False
            report["token_error"] = str(exc)
        finally:
            await api.aclose()
    return report


def login_command(args: argparse.Namespace, data_dir: Path) -> None:
    """``--login on|off|refresh``: keep the connector running at every login (macOS, ADR-0037)."""
    from ppma_bridge.sdk import login
    from ppma_bridge.sdk.login import LoginAgent, LoginError

    if sys.platform != "darwin":
        sys.exit("Starting at login is macOS-only for now; run `ppma-feishu` yourself.")
    label = LOG_LABEL
    log = Path("~/Library/Logs/ppma-feishu.log").expanduser()
    try:
        if args.login == "off":
            login.remove(label=label)
            print("Stopped; it no longer starts at login.")
            return
        if args.login == "refresh" and not login.installed(label):
            print("Not set to start at login; nothing to refresh.")
            return
        arguments = [
            sys.executable,
            "-m",
            "ppma_feishu.main",
            "--port",
            str(args.port),
            "--data-dir",
            str(data_dir),
            "--poll",
            str(args.poll),
            "--base",
            args.base,
        ]
        if args.no_dialogs:
            arguments.append("--no-dialogs")
        login.install(
            LoginAgent(
                label=label,
                arguments=tuple(arguments),
                log=log,
                environment=login.proxy_environment(),
            )
        )
    except LoginError as error:
        sys.exit(f"Could not set the connector to start at login: {error}")
    print(f"Started; it serves the linked PPMA at every login. Log: {log}")


def _save(app_id: bool, flag: str) -> None:
    """Read one credential from stdin and save it, keeping the other half already in the keyring."""
    value = sys.stdin.readline().strip()
    if not value:
        sys.exit(f"Nothing on stdin; echo the value into `ppma-feishu {flag}`.")
    stored_id, stored_secret = credentials.stored()
    try:
        if app_id:
            credentials.save(value, stored_secret or "")
        else:
            credentials.save(stored_id or "", value)
    except KeyringError as exc:
        sys.exit(f"Could not save it: no usable keyring ({type(exc).__name__}).")
    stored_id, stored_secret = credentials.stored()
    if not stored_id or not stored_secret:
        other = "--set-app-secret" if app_id else "--set-app-id"
        print(f"Saved. Set the other half too: ppma-feishu {other}.")
    else:
        print(f"Saved the app credentials for {stored_id}.")


def main() -> None:
    """Parse the command line, then serve, check, or edit the saved credentials."""
    parser = argparse.ArgumentParser(prog="ppma-feishu", description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--data-dir", type=Path, default=app_data_dir(APP))
    parser.add_argument("--poll", type=float, default=DEFAULT_POLL, help="seconds between polls")
    parser.add_argument(
        "--base",
        choices=sorted(BASES),
        default="feishu",
        help="which open platform to call: feishu (China) or lark (international)",
    )
    parser.add_argument("--no-dialogs", action="store_true", help="log notifications, never ask")
    parser.add_argument("--set-app-id", action="store_true", help="read the app id from stdin")
    parser.add_argument(
        "--set-app-secret", action="store_true", help="read the app secret from stdin"
    )
    parser.add_argument("--forget-credentials", action="store_true", help="delete both halves")
    parser.add_argument(
        "--check", action="store_true", help="print a counts-only report, send nothing"
    )
    parser.add_argument(
        "--login", choices=["on", "off", "refresh"], help="keep it running at login (macOS)"
    )
    args = parser.parse_args()
    if args.login and (args.check or args.set_app_id or args.set_app_secret):
        parser.error("--login goes with neither --check nor the credential options")
    if args.set_app_id and args.set_app_secret:
        parser.error("pass one of --set-app-id or --set-app-secret at a time")

    if args.set_app_id or args.set_app_secret:
        _save(args.set_app_id, "--set-app-id" if args.set_app_id else "--set-app-secret")
        return
    if args.forget_credentials:
        credentials.forget()
        print("Forgot the saved app credentials.")
        return

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    data_dir = args.data_dir.expanduser()
    if args.login:
        login_command(args, data_dir)
        return
    if args.check:
        print(json.dumps(asyncio.run(_check(data_dir)), indent=1))
        return

    identity = credentials.get()
    if identity is None:
        sys.exit(
            "No Feishu app configured: register one in the provider's console, then run "
            "`ppma-feishu --set-app-id` and `ppma-feishu --set-app-secret`."
        )
    app = build(
        FeishuAPI(identity, base=BASES[args.base]),
        data_dir,
        args.port,
        args.poll,
        choose_asker(args.no_dialogs),
    )
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
