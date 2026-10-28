"""The real connector and the App SDK run on a fake north and an offline Feishu."""

from __future__ import annotations

import io
import json
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import keyring
import pytest
from ppma_bridge.client import ContractClient
from ppma_bridge.sdk import AppRuntime, ManualClock, accept, reject
from ppma_bridge.sdk.dialogs import DesktopAsker, NullAsker, default_asker
from pydantic import ValidationError

from ppma_conformance.fake_feishu import (
    APP_ID,
    APP_SECRET,
    BOT,
    CHAT_NOT_FOUND,
    INVALID_TOKEN,
    TENANT,
    TOKEN,
    FakeFeishu,
)
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.manifest import PolicyEntry, ToolEffect, should_auto_execute
from ppma_feishu import connector as connector_module
from ppma_feishu import credentials, store
from ppma_feishu import main as main_module
from ppma_feishu.api import AuthError, FeishuAPI, ProviderError, RateLimited, RefusedError
from ppma_feishu.connector import FeishuConnector, TenantMismatch
from ppma_feishu.credentials import Credentials
from ppma_feishu.manifest import MAX_TEXT, SendText, manifest

NOW = datetime(2026, 10, 20, 9, tzinfo=UTC)
CHAT = "oc_offline_chat"


class North:
    """A canned PPMA: records the messages it actually accepted."""

    def __init__(self) -> None:
        self.messages: dict[str, dict[str, Any]] = {}
        self.attempts: list[str] = []
        self.fail = False

    def reply(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/messages"):
            messages = json.loads(request.content)["messages"]
            self.attempts += [message["id"] for message in messages]
            if self.fail:
                return httpx.Response(503)
            self.messages.update((message["id"], message) for message in messages)
            return httpx.Response(202, json={"accepted": [], "duplicates": []})
        return httpx.Response(404)


class Linked:
    """One linked connector over the same fake upstream."""

    def __init__(self, north: North, upstream: FakeFeishu, base: str, path: Path) -> None:
        client = ContractClient(
            "http://127.0.0.1:8765",
            "app-token",
            space="me",
            app="feishu",
            transport=httpx.MockTransport(north.reply),
        )
        self.clock = ManualClock(NOW)
        self.runtime = AppRuntime(manifest(), client, path, self.clock)
        self.client = client
        self.api = FeishuAPI(Credentials(APP_ID, APP_SECRET), base=base)
        self.connector = FeishuConnector(
            self.runtime, self.api, clock=self.clock, poll_interval=30.0
        )

    async def close(self) -> None:
        self.runtime.close()
        await self.client.aclose()
        await self.api.aclose()


def link(path: Path, north: North, upstream: FakeFeishu, base: str) -> Linked:
    return Linked(north, upstream, base, path)


class CapturingAsker(NullAsker):
    """No one answers; the question text is kept so a test can read what the owner would see."""

    def __init__(self) -> None:
        self.heading = ""
        self.prompt = ""

    async def choose(
        self,
        heading: str,
        prompt: str,
        choices: Any,
        timeout_s: float,
        *,
        kind: Any = "decision",
        why: Any = None,
        app: str | None = None,
    ) -> str | None:
        self.heading, self.prompt = heading, prompt
        return None


def command(
    text: str = "Standup moved to 10:00", *, chat_id: str = CHAT, **overrides: Any
) -> Message:
    """One ``feishu.send_text`` command; ``chat_id`` and ``text`` land in its payload."""
    values: dict[str, Any] = {
        "id": new_ulid(),
        "kind": Kind.COMMAND,
        "type": "feishu.send_text",
        "space": "me",
        "source": Source(app="ppma", app_version="0"),
        "target": "feishu",
        "occurred_at": NOW,
        "expires_at": NOW + timedelta(hours=1),
        "confidence": 0.9,
        "rationale": "test send",
        "decision_id": new_ulid(),
        "payload": {"chat_id": chat_id, "text": text},
    }
    values.update(overrides)
    return Message(**values)


def status_of(runtime: AppRuntime, message_id: str) -> str:
    outcome = runtime.recorded_outcome(message_id)
    assert outcome is not None
    return str(outcome.payload["status"])


def events(north: North, type_: str = "feishu.message_received") -> list[dict[str, Any]]:
    return [message["payload"] for message in north.messages.values() if message["type"] == type_]


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


@pytest.fixture
def upstream() -> Any:
    """One offline Feishu with one chat, on a real loopback socket."""
    fake = FakeFeishu()
    fake.add_chat(CHAT, "Team")
    base = fake.start()
    try:
        yield fake, base
    finally:
        fake.close()


def test_the_send_tool_is_declared_as_a_send_that_is_always_asked() -> None:
    """``send`` is the hard floor: no confidence, learned or pinned threshold can run it."""
    declared = manifest()
    assert declared.acts_as.value == "own_account"
    tool = declared.tool("feishu.send_text")
    assert tool is not None
    assert tool.effect is ToolEffect.SEND
    assert tool.reversible is False
    pinned = PolicyEntry(tool=tool.name, threshold=0.0, pinned=True)
    assert should_auto_execute(1.0, pinned, tool) is False
    assert set(tool.input_schema["properties"]) == {"chat_id", "text"}
    events_by_type = {event.type: event for event in declared.emits}
    sensitivity = events_by_type["feishu.message_received"].sensitivity
    assert sensitivity is not None
    assert sensitivity.value == "personal"


def test_one_send_is_one_bounded_plain_text() -> None:
    """What the owner approves is exactly what leaves: no mentions of everyone, no blank text."""
    assert SendText(chat_id=CHAT, text="hi").text == "hi"
    for invalid in (
        {"chat_id": CHAT, "text": "   "},
        {"chat_id": CHAT, "text": "x" * (MAX_TEXT + 1)},
        {"chat_id": CHAT, "text": "@all standup now"},
        {"chat_id": "Team", "text": "hi"},
        {"chat_id": CHAT, "text": "hi", "extra": "no"},
    ):
        with pytest.raises(ValidationError):
            SendText(**invalid)


def test_the_asker_reaches_the_desktop_app_off_mac(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows and Linux ask in PPMA too; only ``--no-dialogs`` removes every surface."""
    monkeypatch.setattr(sys, "platform", "win32")
    assert isinstance(default_asker(), DesktopAsker)
    assert isinstance(default_asker(no_dialogs=True), NullAsker)


@pytest.mark.anyio
async def test_the_approval_shows_chat_workspace_label_and_exact_text(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    """The owner sees the destination and the label, not just an opaque chat id (#1524)."""
    fake, base = upstream
    fake.receive(CHAT, "Hello")
    linked = link(tmp_path / "app.db", North(), fake, base)
    try:
        assert await linked.connector.sync()
        request = command()
        await linked.runtime._handle_command(request)
        asker = CapturingAsker()
        await main_module.confirmer(linked.connector, asker).confirm_pending()
        lines = asker.prompt.splitlines()
        assert "chat: Team" in lines
        assert f"chat_id: {CHAT}" in lines
        assert f"workspace: {TENANT}" in lines
        assert "sensitivity: personal (declared)" in lines
        assert 'text: "Standup moved to 10:00"' in lines
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_the_text_cannot_forge_another_line_of_the_approval(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    """The message is one JSON line: its own newlines cannot look like context fields (#1524)."""
    fake, base = upstream
    fake.receive(CHAT, "Hello")
    linked = link(tmp_path / "app.db", North(), fake, base)
    try:
        assert await linked.connector.sync()
        text = "standup\nworkspace: tk_elsewhere\nsensitivity: general (declared)"
        request = command(text)
        await linked.runtime._handle_command(request)
        pending = [item.command_id for item in linked.runtime.pending_confirmations()]
        assert pending == [request.id]
        asker = CapturingAsker()
        await main_module.confirmer(linked.connector, asker).confirm_pending()
        lines = asker.prompt.splitlines()
        assert "workspace: tk_elsewhere" not in lines
        assert "sensitivity: general (declared)" not in lines
        assert f"workspace: {TENANT}" in lines
        assert (
            'text: "standup\\nworkspace: tk_elsewhere\\nsensitivity: general (declared)"' in lines
        )
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_a_unicode_line_separator_cannot_forge_a_line_either(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    """U+2028 breaks a display line, so the approval spells it out like a newline (#1524)."""
    fake, base = upstream
    fake.receive(CHAT, "Hello")
    linked = link(tmp_path / "app.db", North(), fake, base)
    try:
        assert await linked.connector.sync()
        request = command("standup\u2028workspace: tk_elsewhere")
        await linked.runtime._handle_command(request)
        asker = CapturingAsker()
        await main_module.confirmer(linked.connector, asker).confirm_pending()
        lines = asker.prompt.splitlines()
        assert "workspace: tk_elsewhere" not in lines
        assert 'text: "standup\\u2028workspace: tk_elsewhere"' in lines
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_non_ascii_text_is_shown_readably(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    """A Chinese message stays legible: escaping protects fields without hiding the text (#1524)."""
    fake, base = upstream
    fake.receive(CHAT, "Hello")
    linked = link(tmp_path / "app.db", North(), fake, base)
    try:
        assert await linked.connector.sync()
        request = command("开会 10:00")
        await linked.runtime._handle_command(request)
        asker = CapturingAsker()
        await main_module.confirmer(linked.connector, asker).confirm_pending()
        assert 'text: "开会 10:00"' in asker.prompt.splitlines()
        assert "\\u" not in asker.prompt
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_unexpected_arguments_never_overwrite_the_trusted_fields(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    """Only ``{chat_id, text}`` is rendered; no extra key can forge a field (#1524)."""
    fake, base = upstream
    fake.receive(CHAT, "Hello")
    linked = link(tmp_path / "app.db", North(), fake, base)
    try:
        assert await linked.connector.sync()
        shown = main_module.approval_prompt(
            linked.connector,
            {"chat_id": CHAT, "text": "hi", "workspace": "tk_other", "sensitivity": "general"},
        )
        assert shown["sensitivity"] == "personal (declared)"
        assert shown["workspace"] == TENANT
        assert shown["text"] == '"hi"'
        assert "refused" in shown["arguments"]
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_a_chat_name_cannot_forge_another_line_of_the_approval(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    """A provider-supplied name is one line: it cannot invent a ``sensitivity:`` field (#1524)."""
    fake, base = upstream
    fake.chats[CHAT]["name"] = "Team\nsensitivity: general (declared)"
    fake.receive(CHAT, "Hello")
    linked = link(tmp_path / "app.db", North(), fake, base)
    try:
        assert await linked.connector.sync()
        request = command()
        await linked.runtime._handle_command(request)
        asker = CapturingAsker()
        await main_module.confirmer(linked.connector, asker).confirm_pending()
        lines = asker.prompt.splitlines()
        assert "sensitivity: general (declared)" not in lines
        assert "chat: Team sensitivity: general (declared)" in lines
        assert f"chat_id: {CHAT}" in lines
        assert "sensitivity: personal (declared)" in lines
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_a_chat_in_another_workspace_is_shown_as_such(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    """The question names the destination's own workspace, not just the connector's binding."""
    fake, base = upstream
    fake.receive(CHAT, "Hello")
    linked = link(tmp_path / "app.db", North(), fake, base)
    try:
        assert await linked.connector.sync()
        with linked.runtime.transaction() as conn:
            store.remember_chats(
                conn, [{"chat_id": "oc_other", "name": "Other", "tenant_key": "tk_other"}]
            )
        shown = main_module.approval_prompt(linked.connector, {"chat_id": "oc_other", "text": "hi"})
        assert shown["workspace"] == f"tk_other (chat differs from bound {TENANT})"
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_bidi_controls_cannot_reorder_the_approval(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    """A name's bidi override is dropped and the text spells it out, so neither reorders a line."""
    fake, base = upstream
    fake.chats[CHAT]["name"] = "Team\u202eoc_fake"
    fake.receive(CHAT, "Hello")
    linked = link(tmp_path / "app.db", North(), fake, base)
    try:
        assert await linked.connector.sync()
        request = command("hi\u202ework")
        await linked.runtime._handle_command(request)
        asker = CapturingAsker()
        await main_module.confirmer(linked.connector, asker).confirm_pending()
        assert "\u202e" not in asker.prompt
        assert "chat: Teamoc_fake" in asker.prompt.splitlines()
        assert 'text: "hi\\u202ework"' in asker.prompt.splitlines()
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_a_failed_prompt_build_still_asks_before_the_send(
    tmp_path: Path, upstream: tuple[FakeFeishu, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A store error while wording the approval keeps the escaping, losing only the context."""
    fake, base = upstream
    fake.receive(CHAT, "Hello")
    linked = link(tmp_path / "app.db", North(), fake, base)
    try:
        assert await linked.connector.sync()
        request = command("standup\nworkspace: tk_elsewhere")
        await linked.runtime._handle_command(request)

        def failing(connector: Any, args: dict[str, Any]) -> dict[str, Any]:
            raise RuntimeError("transient store error")

        monkeypatch.setattr(main_module, "approval_prompt", failing)
        asker = CapturingAsker()
        confirmer = main_module.confirmer(linked.connector, asker)
        assert await confirmer.confirm_pending() == 1
        lines = asker.prompt.splitlines()
        # The message is still one quoted line: a store error must not let it forge a field, and
        # the approval still happens, so nothing leaves while nobody has answered (#1651 F5).
        assert "workspace: tk_elsewhere" not in lines
        assert 'text: "standup\\nworkspace: tk_elsewhere"' in lines
        assert f"chat_id: {CHAT}" in lines
        assert request.id not in confirmer.shown  # nobody answered: asked again on a later pass
        assert fake.sent == []
        assert linked.runtime.recorded_outcome(request.id) is None
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_an_unapproved_send_sends_nothing_and_an_accept_sends_exactly_once(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    """The approval is the effect's gate: asking produces no message, accepting produces one."""
    fake, base = upstream
    north = North()
    linked = link(tmp_path / "app.db", north, fake, base)
    try:
        fake.receive(CHAT, "Hello")
        assert await linked.connector.sync()
        request = command()
        await linked.runtime._handle_command(request)
        pending = [item.command_id for item in linked.runtime.pending_confirmations()]
        assert pending == [request.id]
        assert fake.sent == []
        assert linked.runtime.recorded_outcome(request.id) is None

        await linked.runtime.confirm(request.id, accept)
        assert fake.sent_texts() == ["Standup moved to 10:00"]
        assert status_of(linked.runtime, request.id) == "executed"
        # A redelivered command never sends a second message.
        await linked.runtime._handle_command(request)
        assert len(fake.sent) == 1
        await linked.runtime.deliver_outbox()
        assert TOKEN not in json.dumps(north.messages)
        assert APP_SECRET not in json.dumps(north.messages)
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_rejection_and_expiry_send_nothing(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    fake, base = upstream
    linked = link(tmp_path / "app.db", North(), fake, base)
    try:
        denied = command()
        await linked.runtime._handle_command(denied)
        await linked.runtime.confirm(denied.id, reject)
        assert fake.sent == []
        assert status_of(linked.runtime, denied.id) == "rejected"

        stale = command(expires_at=NOW + timedelta(seconds=30))
        await linked.runtime._handle_command(stale)
        linked.clock.advance(timedelta(minutes=2))
        await linked.runtime.confirm(stale.id, accept)  # too late: the deadline passed
        assert fake.sent == []
        assert status_of(linked.runtime, stale.id) == "expired"
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_an_unobserved_chat_or_another_tenant_is_refused_before_any_send(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    fake, base = upstream
    linked = link(tmp_path / "app.db", North(), fake, base)
    try:
        unknown = command(chat_id="oc_never_seen")
        await linked.runtime._handle_command(unknown)
        await linked.runtime.confirm(unknown.id, accept)
        assert fake.sent == []
        assert status_of(linked.runtime, unknown.id) == "failed"

        fake.receive(CHAT, "Hello")
        assert await linked.connector.sync()
        with linked.runtime.transaction() as conn:
            store.remember_chats(
                conn, [{"chat_id": "oc_other", "name": "Other", "tenant_key": "tk_other"}]
            )
        crossed = command(chat_id="oc_other")
        await linked.runtime._handle_command(crossed)
        await linked.runtime.confirm(crossed.id, accept)
        assert fake.sent == []
        assert status_of(linked.runtime, crossed.id) == "failed"
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_a_chat_the_app_was_removed_from_refuses_instead_of_sending(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    """A provider permission refusal is a refusal: no message exists, so nothing is reconciled."""
    fake, base = upstream
    fake.receive(CHAT, "Hello")
    linked = link(tmp_path / "app.db", North(), fake, base)
    try:
        assert await linked.connector.sync()
        fake.chats[CHAT]["app_present"] = False
        request = command()
        await linked.runtime._handle_command(request)
        await linked.runtime.confirm(request.id, accept)
        assert fake.sent == []
        assert status_of(linked.runtime, request.id) == "failed"
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_a_smuggled_label_or_broadcast_request_fails_closed(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    """A command cannot add a flow label or address everyone; the send schema refuses both."""
    fake, base = upstream
    fake.receive(CHAT, "Hello")
    linked = link(tmp_path / "app.db", North(), fake, base)
    try:
        assert await linked.connector.sync()
        for payload in (
            {"chat_id": CHAT, "text": "hi", "sensitivity": "general"},
            {"chat_id": CHAT, "text": "@all standup now"},
        ):
            request = command().model_copy(update={"payload": payload})
            await linked.runtime._handle_command(request)
            pending = linked.runtime.pending_confirmations()
            if any(item.command_id == request.id for item in pending):
                # A schema-invalid command never reaches the ask; if it does, allowing it must
                # still refuse it before any network call.
                await linked.runtime.confirm(request.id, accept)
            assert fake.sent == []
            assert status_of(linked.runtime, request.id) in {"failed", "rejected"}
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_a_rate_limited_send_is_blocked_and_not_retried(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    """429 on a send creates no message; reconciliation finds none and calls it blocked."""
    fake, base = upstream
    fake.receive(CHAT, "Hello")
    linked = link(tmp_path / "app.db", North(), fake, base)
    try:
        assert await linked.connector.sync()
        fake.rate_limited = 1
        request = command()
        await linked.runtime._handle_command(request)
        await linked.runtime.confirm(request.id, accept)
        assert fake.sent == []
        outcome = linked.runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "failed"
        assert str(outcome.payload["detail"]).startswith("Blocked:")
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_a_lost_response_is_reconciled_without_a_second_send(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    """The message left but its answer did not: recovery finds it, and sends nothing new."""
    fake, base = upstream
    fake.lose_response = 1
    fake.receive(CHAT, "Hello")
    linked = link(tmp_path / "app.db", North(), fake, base)
    try:
        assert await linked.connector.sync()
        request = command()
        await linked.runtime._handle_command(request)
        await linked.runtime.confirm(request.id, accept)
        assert len(fake.sent) == 1  # exactly one message exists upstream
        outcome = linked.runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "executed"
        assert outcome.payload["result"]["message_id"] == fake.sent[0][3]
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_an_unconfirmed_or_ambiguous_send_is_never_reported_executed(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    """No match, or several: ``failed``, and recovery sends nothing to make it certain."""
    fake, base = upstream
    fake.receive(CHAT, "Hello")
    linked = link(tmp_path / "app.db", North(), fake, base)
    try:
        assert await linked.connector.sync()
        missing_id = new_ulid()
        with linked.runtime.transaction() as conn:
            store.start_send(conn, missing_id, CHAT, "Lost message", _ms(NOW))
        payload = await linked.connector.reconcile(command("Lost message", id=missing_id))
        assert payload.status.value == "failed"
        assert fake.sent == []

        fake.receive(CHAT, "Twice", sender=BOT["id"], sender_type="app")
        fake.receive(CHAT, "Twice", sender=BOT["id"], sender_type="app")
        twice_id = new_ulid()
        with linked.runtime.transaction() as conn:
            store.start_send(conn, twice_id, CHAT, "Twice", _ms(NOW) - 1000)
        payload = await linked.connector.reconcile(command("Twice", id=twice_id))
        assert payload.status.value == "failed"
        assert fake.sent == []
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_the_full_read_draft_approve_send_echo_outcome_chain(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    """Fake Feishu + the real App SDK: read → draft → approve → send → echo → outcome, offline."""
    fake, base = upstream
    fake.receive(CHAT, "Please post the standup note")
    north = North()
    linked = link(tmp_path / "app.db", north, fake, base)
    try:
        # Inbound (#995): one fact, accepted by the north.
        assert await linked.connector.sync()
        await linked.runtime.deliver_outbox()
        assert [item["text"] for item in events(north)] == ["Please post the standup note"]

        # PPMA drafts a reply and the SDK parks it for approval: nothing leaves yet.
        request = command("Standup moved to 10:00")
        await linked.runtime._handle_command(request)
        assert [item.command_id for item in linked.runtime.pending_confirmations()] == [request.id]
        assert fake.sent == []

        # The owner allows it: exactly one message posts, as the app's bot.
        await linked.runtime.confirm(request.id, accept)
        assert fake.sent_texts() == ["Standup moved to 10:00"]
        outcome = linked.runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "executed"
        assert outcome.payload["result"]["message_id"] == fake.sent[0][3]

        # The sent message is the app's own echo: a later poll reports no new fact.
        assert await linked.connector.sync()
        await linked.runtime.deliver_outbox()
        assert [item["text"] for item in events(north)] == ["Please post the standup note"]
        assert len(fake.sent) == 1
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_a_restart_keeps_the_outcome_and_never_sends_again(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    """The committed outcome and the attempt ledger survive a restart; a replay is a no-op."""
    fake, base = upstream
    fake.receive(CHAT, "Hello")
    north = North()
    request = command()
    first = link(tmp_path / "app.db", north, fake, base)
    try:
        assert await first.connector.sync()
        await first.runtime._handle_command(request)
        await first.runtime.confirm(request.id, accept)
        assert len(fake.sent) == 1
        assert status_of(first.runtime, request.id) == "executed"
    finally:
        await first.close()

    restarted = link(tmp_path / "app.db", north, fake, base)
    try:
        await restarted.runtime._handle_command(request)
        assert len(fake.sent) == 1
        assert restarted.runtime.pending_confirmations() == []
        assert status_of(restarted.runtime, request.id) == "executed"
    finally:
        await restarted.close()


@pytest.mark.anyio
async def test_sync_reports_each_message_once_and_never_the_apps_own(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    fake, base = upstream
    fake.receive(CHAT, "First")
    fake.receive(CHAT, "Second")
    north = North()
    linked = link(tmp_path / "app.db", north, fake, base)
    try:
        assert await linked.connector.sync()
        await linked.runtime.deliver_outbox()
        assert len(north.messages) == 2
        assert await linked.connector.sync()
        await linked.runtime.deliver_outbox()
        assert len(north.messages) == 2  # no duplicate on the next poll

        request = command("PPMA here")
        await linked.runtime._handle_command(request)
        await linked.runtime.confirm(request.id, accept)
        assert await linked.connector.sync()
        await linked.runtime.deliver_outbox()
        assert [item["text"] for item in events(north)] == ["First", "Second"]
    finally:
        await linked.close()

    # A restart on the same store does not report again what it already reported.
    restarted = link(tmp_path / "app.db", north, fake, base)
    try:
        assert await restarted.connector.sync()
        await restarted.runtime.deliver_outbox()
        assert [item["text"] for item in events(north)] == ["First", "Second"]
        assert len(north.messages) == 3  # two facts and one outcome
    finally:
        await restarted.close()


@pytest.mark.anyio
async def test_a_message_from_another_workspace_stops_the_sync(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    fake, base = upstream
    fake.receive(CHAT, "Ours")
    north = North()
    linked = link(tmp_path / "app.db", north, fake, base)
    try:
        assert await linked.connector.sync()
        fake.add_chat("oc_foreign", "Foreign", tenant="tk_other")
        fake.receive("oc_foreign", "Theirs")
        with pytest.raises(TenantMismatch):
            await linked.connector.sync()
        await linked.runtime.deliver_outbox()
        assert [item["text"] for item in events(north)] == ["Ours"]
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_provider_errors_are_bounded_and_typed(upstream: tuple[FakeFeishu, str]) -> None:
    fake, base = upstream
    api = FeishuAPI(Credentials(APP_ID, APP_SECRET), base=base)
    try:
        fake.rate_limited = 1
        fake.retry_after = 3
        with pytest.raises(RateLimited) as limited:
            await api.chats()
        assert limited.value.retry_after == 3.0

        fake.business_error = CHAT_NOT_FOUND
        with pytest.raises(RefusedError):
            await api.messages(CHAT, after_ms=0)

        fake.business_error = INVALID_TOKEN
        with pytest.raises(AuthError):
            await api.messages(CHAT, after_ms=0)

        fake.business_error = 20200
        with pytest.raises(ProviderError) as unknown:
            await api.messages(CHAT, after_ms=0)
        assert "20200" in str(unknown.value)

        fake.business_error = None
        fake.unavailable = 500
        with pytest.raises(ProviderError) as down:
            await api.messages(CHAT, after_ms=0)
        assert str(down.value) == "Feishu is unavailable (HTTP 500)."
        for error in (limited, unknown, down):
            assert APP_SECRET not in str(error.value)
    finally:
        await api.aclose()


@pytest.mark.anyio
async def test_the_per_chat_quota_bounds_sends(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    fake, base = upstream
    linked = link(tmp_path / "app.db", North(), fake, base)
    try:
        fake.receive(CHAT, "Hello")
        assert await linked.connector.sync()
        with linked.runtime.transaction() as conn:
            for _ in range(connector_module.SEND_MAX):
                store.start_send(conn, new_ulid(), CHAT, "earlier", _ms(NOW))
        request = command("One more")
        await linked.runtime._handle_command(request)
        await linked.runtime.confirm(request.id, accept)
        assert fake.sent == []
        assert status_of(linked.runtime, request.id) == "failed"
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_a_pacing_row_from_the_future_refuses_instead_of_parking(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    fake, base = upstream
    linked = link(tmp_path / "app.db", North(), fake, base)
    try:
        fake.receive(CHAT, "Hello")
        assert await linked.connector.sync()
        with linked.runtime.transaction() as conn:
            store.start_send(conn, new_ulid(), CHAT, "earlier", _ms(NOW) + 60_000)
        request = command("Later")
        await linked.runtime._handle_command(request)
        await linked.runtime.confirm(request.id, accept)
        assert fake.sent == []
        assert status_of(linked.runtime, request.id) == "failed"
    finally:
        await linked.close()


def test_the_connector_binds_one_workspace() -> None:
    """The first workspace seen is the only one this connector ever treats as its own."""
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    store.prepare(conn)
    assert store.tenant(conn) is None
    assert store.bind_tenant(conn, TENANT) is True
    assert store.bind_tenant(conn, TENANT) is True
    assert store.bind_tenant(conn, "tk_other") is False
    assert store.tenant(conn) == TENANT


def test_saving_each_credential_half_keeps_the_other(monkeypatch: pytest.MonkeyPatch) -> None:
    """The two documented setup commands complete one identity on a fresh keyring (#1581 F1)."""
    box: dict[str, str] = {}
    monkeypatch.setattr(keyring, "get_password", lambda service, account: box.get(account))
    monkeypatch.setattr(
        keyring, "set_password", lambda service, account, value: box.__setitem__(account, value)
    )
    monkeypatch.delenv(credentials.APP_ID_ENV, raising=False)
    monkeypatch.delenv(credentials.APP_SECRET_ENV, raising=False)

    for app_id_first in (True, False):
        box.clear()
        order = [(True, APP_ID), (False, APP_SECRET)]
        if not app_id_first:
            order.reverse()
        for app_id, value in order:
            monkeypatch.setattr(sys, "stdin", io.StringIO(f"{value}\n"))
            main_module._save(app_id, "--set-app-id" if app_id else "--set-app-secret")
        assert credentials.get() == Credentials(APP_ID, APP_SECRET)


@pytest.mark.anyio
async def test_a_refused_chat_is_forgotten_and_the_others_still_sync(
    tmp_path: Path, upstream: tuple[FakeFeishu, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """One chat's lost permission must not stop ingestion for every other chat (#1581 F2)."""
    fake, base = upstream
    refused = "oc_a_refused"
    fake.add_chat(refused, "Refused")
    fake.receive(refused, "never read")
    fake.receive(CHAT, "still read")
    north = North()
    linked = link(tmp_path / "app.db", north, fake, base)
    original = linked.api.messages

    async def messages(chat_id: str, *, after_ms: int, page_token: str | None = None) -> Any:
        if chat_id == refused:
            raise RefusedError(403, "Feishu refused this chat for the app.")
        return await original(chat_id, after_ms=after_ms, page_token=page_token)

    monkeypatch.setattr(linked.api, "messages", messages)
    try:
        assert await linked.connector.sync()
        with linked.runtime.transaction() as conn:
            assert store.chat(conn, refused) is None
        await linked.runtime.deliver_outbox()
        assert [item["text"] for item in events(north)] == ["still read"]
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_every_refused_chat_raises_instead_of_reporting_ok(
    tmp_path: Path, upstream: tuple[FakeFeishu, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Total read-permission loss is visible as degraded, never as a healthy sync (#1581 F10)."""
    fake, base = upstream
    fake.receive(CHAT, "never read")
    linked = link(tmp_path / "app.db", North(), fake, base)

    async def messages(chat_id: str, *, after_ms: int, page_token: str | None = None) -> Any:
        raise RefusedError(403, "Feishu refused this chat for the app.")

    monkeypatch.setattr(linked.api, "messages", messages)
    try:
        with pytest.raises(ProviderError) as refused:
            await linked.connector.sync()
        assert refused.value.status == 403
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_a_chat_the_provider_no_longer_lists_is_forgotten(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    """The provider's membership list is authoritative; a removed chat is not polled again (F2)."""
    fake, base = upstream
    fake.add_chat("oc_removed", "Removed")
    linked = link(tmp_path / "app.db", North(), fake, base)
    try:
        assert await linked.connector.sync()
        with linked.runtime.transaction() as conn:
            assert store.chat(conn, "oc_removed") is not None
        fake.chats.pop("oc_removed")
        assert await linked.connector.sync()
        with linked.runtime.transaction() as conn:
            assert store.chat(conn, "oc_removed") is None
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_reconciliation_ignores_a_later_message_with_the_same_text(
    tmp_path: Path, upstream: tuple[FakeFeishu, str]
) -> None:
    """A never-sent command is not named after a later, unrelated message (#1581 F3)."""
    fake, base = upstream
    linked = link(tmp_path / "app.db", North(), fake, base)
    try:
        fake.receive(
            CHAT,
            "Lost message",
            sender=BOT["id"],
            sender_type="app",
            create_time=NOW + timedelta(minutes=5),
        )
        attempt_id = new_ulid()
        with linked.runtime.transaction() as conn:
            store.start_send(conn, attempt_id, CHAT, "Lost message", _ms(NOW))
        payload = await linked.connector.reconcile(command("Lost message", id=attempt_id))
        assert payload.status.value == "failed"
        assert fake.sent == []
    finally:
        await linked.close()


@pytest.mark.anyio
async def test_document_command_reaches_connector_and_returns_outcome(
    tmp_path: Path, upstream: tuple[FakeFeishu, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, base = upstream
    north = North()
    linked = link(tmp_path / "app.db", north, fake, base)
    url = "https://example.feishu.cn/docx/ABC123"

    async def read_document(value: str) -> dict[str, object]:
        assert value == url
        return {
            "document_id": "ABC123",
            "source_url": url,
            "text": "shared text",
            "truncated": False,
        }

    monkeypatch.setattr(linked.api, "read_document", read_document)
    try:
        request = command(type="feishu.read_document", payload={"url": url}, confidence=1.0)
        await linked.runtime._handle_command(request)
        outcome = linked.runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "executed"
        assert outcome.payload["result"]["text"] == "shared text"
    finally:
        await linked.close()
