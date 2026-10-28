"""Read-only Gmail sync is tested with fake upstream/north HTTP, including recovery."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from ppma_bridge.client import ContractClient
from ppma_bridge.connector_specs import IncompleteSync
from ppma_bridge.google.auth import AuthorizationError
from ppma_bridge.google.http import GoogleHTTP, ProviderError
from ppma_bridge.sdk import AppRuntime
from ppma_bridge.sync import read_value
from ppma_gmail import definition, reconcile, state
from ppma_gmail.api import GmailAPI
from ppma_gmail.connector import GmailConnector
from ppma_gmail.models import Mail, manifest

from ppma_conformance.fake_gmail import TOKEN, FakeGmail
from ppma_contracts.flow import Sensitivity


class Tokens:
    async def token(self, *, force: bool = False) -> str:
        return TOKEN


def build(
    path: Path,
    upstream: FakeGmail,
    messages: dict[str, Any],
    holders: list[dict[str, Any]] | None = None,
) -> tuple[AppRuntime, ContractClient, GmailConnector]:
    def north(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/messages"):
            values = json.loads(request.content)["messages"]
            for message in values:
                if message["type"] == "app.holder" and holders is not None:
                    holders.append(message)
                elif message["type"] != "app.holder":
                    messages[message["id"]] = message
            return httpx.Response(202, json={"accepted": [], "duplicates": []})
        return httpx.Response(404)

    client = ContractClient(
        "http://127.0.0.1:8765",
        "test-app-token",
        space="me",
        app="gmail",
        transport=httpx.MockTransport(north),
    )
    runtime = AppRuntime(manifest(), client, path)
    http = GoogleHTTP(
        "https://gmail.googleapis.com/gmail/v1",
        Tokens(),
        api_path="/gmail/v1",
        transport=httpx.MockTransport(upstream.respond),
    )
    return runtime, client, GmailConnector(runtime, GmailAPI(http))


@pytest.mark.anyio
async def test_full_history_pagination_restart_expiry_and_read_only(tmp_path: Path) -> None:
    upstream = FakeGmail(page_size=1)
    messages: dict[str, Any] = {}
    upstream.receive("a", "Test a")
    upstream.receive("b", "Test b")
    upstream.receive("sent", "Not incoming", labels=["SENT"])
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages)
    try:
        assert await connector.sync()
        # Events and the saved cursor survive before the north outbox is delivered.
        with runtime.transaction() as conn:
            assert read_value(conn, "gmail/cursor") == str(upstream.sequence)
    finally:
        runtime.close()
        await client.aclose()
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages)
    try:
        await runtime.deliver_outbox()
        original_ids = set(messages)
        assert len(original_ids) == 2
        assert not any(path.endswith("/messages/sent") for _, path in upstream.requests)
        assert all(value["occurred_at"] == "2026-10-17T00:00:00Z" for value in messages.values())
        upstream.receive("c", "Test c")
        upstream.receive("d", "Test d")
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert len(messages) == 4
        upstream.minimum = upstream.sequence
        upstream.receive("e", "Test e")
        upstream.minimum = upstream.sequence  # Expire the last saved cursor.
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert len(messages) == 5
        assert original_ids <= messages.keys()
        result = await connector.resource("gmail://message/a")
        assert json.loads(result["text"])["text"] == "Test mail body."
        assert upstream.records["a"]["labelIds"] == ["INBOX", "UNREAD"]
        assert all(method == "GET" for method, _ in upstream.requests)
        assert not manifest().tools
        assert TOKEN not in json.dumps(messages)
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_failed_page_keeps_cursor_and_mail_arriving_during_snapshot_is_not_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    upstream = FakeGmail(page_size=1)
    messages: dict[str, Any] = {}
    upstream.receive("a", "Test a")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages)
    original = connector.api.messages

    async def listing(page: str | None) -> dict[str, Any]:
        result = await original(page)
        if page is None:
            upstream.receive("arrived", "Arrived during snapshot")
        return result

    monkeypatch.setattr(connector.api, "messages", listing)
    try:
        assert await connector.sync()
        monkeypatch.setattr(connector.api, "messages", original)
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert {message["payload"]["upstream_id"] for message in messages.values()} == {
            "a",
            "arrived",
        }
        with runtime.transaction() as conn:
            checkpoint = read_value(conn, "gmail/cursor")
        upstream.unavailable = 429
        with pytest.raises(ProviderError, match="HTTP 429"):
            await connector.sync()
        with runtime.transaction() as conn:
            assert read_value(conn, "gmail/cursor") == checkpoint
    finally:
        runtime.close()
        await client.aclose()


def test_mail_resource_ignores_html_attachments_and_unselected_headers() -> None:
    mail = Mail(
        id="a",
        threadId="t",
        internalDate=str(int(datetime.now(UTC).timestamp() * 1000)),
        payload={
            "headers": [{"name": "Authorization", "value": "not-a-user-fact"}],
            "mimeType": "text/html",
            "body": {"data": "aHRtbA=="},
        },
    )
    assert mail.fact()["headers"] == {}
    assert mail.text() == ""


@pytest.mark.anyio
async def test_unreadable_mail_does_not_block_later_mail_and_retries_after_restart(
    tmp_path: Path,
) -> None:
    upstream = FakeGmail(page_size=1)
    messages: dict[str, Any] = {}
    upstream.receive("bad", "Temporarily unreadable")
    upstream.message_failures["bad"] = 503
    upstream.receive("good", "Healthy mail")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages)
    try:
        with pytest.raises(ProviderError, match="queued for retry"):
            await connector.sync()
        await runtime.deliver_outbox()
        assert [message["payload"]["upstream_id"] for message in messages.values()] == ["good"]
        with runtime.transaction() as conn:
            assert read_value(conn, "gmail/cursor") == str(upstream.sequence)
    finally:
        runtime.close()
        await client.aclose()
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages)
    try:
        upstream.receive("new", "New mail after the failure")
        with pytest.raises(ProviderError, match="queued for retry"):
            await connector.sync()
        await runtime.deliver_outbox()
        assert len(messages) == 2
        upstream.message_failures.clear()
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert {message["payload"]["upstream_id"] for message in messages.values()} == {
            "bad",
            "good",
            "new",
        }
        with runtime.transaction() as conn:
            assert conn.execute("SELECT COUNT(*) FROM gmail_pending").fetchone()[0] == 0
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_page_reads_are_bounded_concurrent_and_committed_in_provider_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    upstream = FakeGmail(page_size=100)
    messages: dict[str, Any] = {}
    for number in range(20):
        upstream.receive(f"mail{number}", "Synthetic concurrency test")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages)
    original = connector.api.get
    active = peak = 0
    order: list[str] = []

    async def delayed(identifier: str) -> dict[str, Any]:
        nonlocal active, peak
        order.append(identifier)
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.01)
            return await original(identifier)
        finally:
            active -= 1

    monkeypatch.setattr(connector.api, "get", delayed)
    try:
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert 1 < peak <= 8
        assert active == 0
        assert [message["payload"]["upstream_id"] for message in messages.values()] == order
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_throttled_page_stops_queued_reads_and_commits_nothing_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    upstream = FakeGmail(page_size=100)
    messages: dict[str, Any] = {}
    for number in range(20):
        upstream.receive(f"mail{number}", "Synthetic throttling test")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages)
    active = calls = 0

    async def throttled(identifier: str) -> dict[str, Any]:
        nonlocal active, calls
        calls += 1
        active += 1
        try:
            await asyncio.sleep(0.01)
            raise ProviderError(429, "Synthetic rate limit")
        finally:
            active -= 1

    monkeypatch.setattr(connector.api, "get", throttled)
    try:
        with pytest.raises(ProviderError) as exc:
            await connector.sync()
        assert exc.value.status == 429
        assert active == 0
        assert calls <= 8
        with runtime.transaction() as conn:
            assert read_value(conn, "gmail/cursor") is None
            assert conn.execute("SELECT count(*) FROM gmail_seen").fetchone()[0] == 0
        await runtime.deliver_outbox()
        assert messages == {}
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_throttled_page_keeps_the_mail_read_before_it_and_then_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#747: a rate limit mid-page keeps the in-order prefix it read, so each poll advances."""
    upstream = FakeGmail(page_size=100)
    messages: dict[str, Any] = {}
    for number in range(20):
        upstream.receive(f"mail{number}", "Synthetic throttling test")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages)
    original = connector.api.get
    order: list[str] = []
    throttle = True

    async def limited(identifier: str) -> dict[str, Any]:
        order.append(identifier)
        if throttle and len(order) > 5:
            raise ProviderError(429, "Synthetic rate limit")
        return await original(identifier)

    monkeypatch.setattr(connector.api, "get", limited)
    try:
        with pytest.raises(ProviderError):
            await connector.sync()
        with runtime.transaction() as conn:
            assert read_value(conn, "gmail/cursor") is None
            assert conn.execute("SELECT count(*) FROM gmail_seen").fetchone()[0] == 5
        first = order[:5]
        throttle = False
        assert await connector.sync()
        await runtime.deliver_outbox()
        received = [message["payload"]["upstream_id"] for message in messages.values()]
        assert received[:5] == first
        assert len(received) == len(set(received)) == 20
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize("status", [401, 403])
async def test_message_authorization_failure_is_mailbox_wide_not_pending(
    tmp_path: Path,
    status: int,
) -> None:
    upstream = FakeGmail()
    upstream.receive("blocked", "Synthetic authorization case")
    upstream.receive("healthy", "Synthetic healthy mail")
    upstream.message_failures["blocked"] = status
    messages: dict[str, Any] = {}
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages)
    try:
        with pytest.raises(AuthorizationError):
            await connector.sync()
        with runtime.transaction() as conn:
            assert read_value(conn, "gmail/cursor") is None
            assert conn.execute("SELECT count(*) FROM gmail_pending").fetchone()[0] == 0
        upstream.message_failures.clear()
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert {mail["payload"]["upstream_id"] for mail in messages.values()} == {
            "blocked",
            "healthy",
        }
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_first_snapshot_reads_only_recent_mail_and_history_still_brings_all_new_mail(
    tmp_path: Path,
) -> None:
    upstream = FakeGmail(page_size=1)
    messages: dict[str, Any] = {}
    upstream.receive("recent", "Recent mail", received_at=upstream.now - timedelta(days=3))
    upstream.receive("old", "Old mail", received_at=upstream.now - timedelta(days=400))
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages)
    try:
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert {mail["payload"]["upstream_id"] for mail in messages.values()} == {"recent"}
        assert not any(path.endswith("/messages/old") for _, path in upstream.requests)
        # The cursor is unchanged: mail added after the snapshot arrives whatever its date.
        upstream.receive("late", "Late old mail", received_at=upstream.now - timedelta(days=90))
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert {mail["payload"]["upstream_id"] for mail in messages.values()} == {
            "recent",
            "late",
        }
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_snapshot_window_is_an_option(tmp_path: Path) -> None:
    upstream = FakeGmail()
    upstream.receive("week", "Within a week", received_at=upstream.now - timedelta(days=6))
    upstream.receive("month", "Within a month", received_at=upstream.now - timedelta(days=20))
    messages: dict[str, Any] = {}
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages)
    connector.api = GmailAPI(connector.api.http, window_days=7)
    try:
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert {mail["payload"]["upstream_id"] for mail in messages.values()} == {"week"}
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.parametrize(
    "options", [{"window_days": 0}, {"window_days": "30"}, {"window_days": True}, {"other": 1}]
)
def test_invalid_snapshot_options_are_refused(options: dict[str, Any]) -> None:
    http = GoogleHTTP("https://gmail.googleapis.com/gmail/v1", Tokens(), api_path="/gmail/v1")
    with pytest.raises(ValueError, match=r"options|window_days"):
        definition().build(None, http, options)  # type: ignore[arg-type]  # refused before use


@pytest.mark.parametrize("days", [0, -5, 3651, True, "30"])
def test_api_refuses_an_invalid_window(days: Any) -> None:
    http = GoogleHTTP("https://gmail.googleapis.com/gmail/v1", Tokens(), api_path="/gmail/v1")
    with pytest.raises(ValueError, match="window_days"):
        GmailAPI(http, window_days=days)


def test_fake_window_includes_its_boundary() -> None:
    upstream = FakeGmail()
    upstream.receive("edge", "At the cutoff", received_at=upstream.now - timedelta(days=1))
    matches = upstream._query("newer_than:1d")
    assert matches is not None
    assert matches(upstream.records["edge"])


def test_every_emitted_event_is_labelled_so_it_is_not_unknown_to_the_flow_policy() -> None:
    emits = {declared.type: declared.sensitivity for declared in manifest().emits}
    assert emits == {
        "gmail.message_received": Sensitivity.PERSONAL,
        "gmail.assignment_notice": Sensitivity.PERSONAL,
    }


def test_snapshot_window_defaults_to_thirty_days() -> None:
    http = GoogleHTTP("https://gmail.googleapis.com/gmail/v1", Tokens(), api_path="/gmail/v1")
    assert GmailAPI(http).query == "-in:sent -in:draft -in:spam -in:trash newer_than:30d"
    assert GmailAPI(http, window_days=7).query.endswith(" newer_than:7d")


def payloads(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [event["payload"] for event in events]


def received(messages: dict[str, Any], upstream_id: str) -> dict[str, Any]:
    for message in messages.values():
        if isinstance(message, dict) and message["payload"].get("upstream_id") == upstream_id:
            return message
    raise AssertionError(f"no gmail.message_received for {upstream_id}")


@pytest.mark.anyio
async def test_an_open_thread_is_reported_once_and_archiving_it_closes_it(
    tmp_path: Path,
) -> None:
    """ADR-0041 point 8: archive (INBOX gone) closes the thread's holder exactly once."""
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    upstream.receive("a", "A question")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert payloads(holders) == [
            {"work": "gmail://thread/thread-a", "holder": "none", "title": "A question"}
        ]
        assert received(messages, "a")["payload"]["work"] == "gmail://thread/thread-a"
        upstream.archive("a")
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert payloads(holders)[1] == {
            "work": "gmail://thread/thread-a",
            "holder": "none",
            "title": "A question",
            "closed": True,
        }
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert len(holders) == 2  # a repeated sync sends no duplicate report
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_trashing_a_thread_reports_a_closed_holder(tmp_path: Path) -> None:
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    upstream.receive("a", "Junk")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        assert await connector.sync()
        await runtime.deliver_outbox()
        upstream.trash("a")
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert payloads(holders)[-1].get("closed") is True
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_read_or_a_reply_never_closes_a_thread(tmp_path: Path) -> None:
    """A read and a reply are ordinary deltas: the holder reports no close for either."""
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    upstream.receive("a", "Thread")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        assert await connector.sync()
        await runtime.deliver_outbox()
        upstream.read("a")
        assert await connector.sync()
        await runtime.deliver_outbox()
        upstream.receive("b", "Re: Thread", thread="thread-a")
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert len(holders) == 1
        assert "closed" not in holders[0]["payload"]
        assert received(messages, "b")["payload"]["work"] == "gmail://thread/thread-a"
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_history_sync_requests_label_and_delete_changes(tmp_path: Path) -> None:
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    upstream.receive("a", "First")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages)
    try:
        assert await connector.sync()  # the snapshot, not history
        upstream.receive("b", "Second")
        assert await connector.sync()
        assert upstream.history_types  # the second sync used the history endpoint
        assert set(upstream.history_types[-1]) == {
            "messageAdded",
            "labelAdded",
            "labelRemoved",
            "messageDeleted",
        }
    finally:
        runtime.close()
        await client.aclose()


async def settle(runtime: AppRuntime, connector: GmailConnector) -> None:
    assert await connector.sync()
    await runtime.deliver_outbox()


@pytest.mark.anyio
async def test_trash_closes_a_thread_even_when_inbox_stays_on_it(tmp_path: Path) -> None:
    """A trashed message counts as out of the inbox whatever its other labels say."""
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    upstream.receive("a", "Junk")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        await settle(runtime, connector)
        upstream.relabel("a", add=("TRASH",))
        await settle(runtime, connector)
        assert [p.get("closed") for p in payloads(holders)] == [None, True]
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_unarchiving_reopens_and_a_restart_sends_nothing_again(tmp_path: Path) -> None:
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    upstream.receive("a", "Back again")
    upstream.receive("old", "Archived long ago", labels=["UNREAD"])
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        await settle(runtime, connector)
        # A thread first seen already archived is never reported.
        assert [p["work"] for p in payloads(holders)] == ["gmail://thread/thread-a"]
        upstream.archive("a")
        await settle(runtime, connector)
        upstream.relabel("a", add=("INBOX",))
        await settle(runtime, connector)
        assert [p.get("closed") for p in payloads(holders)] == [None, True, None]
    finally:
        runtime.close()
        await client.aclose()
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        await settle(runtime, connector)
        assert len(holders) == 3
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_an_unreadable_message_does_not_hold_back_a_close(tmp_path: Path) -> None:
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    upstream.receive("a", "Done soon")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        await settle(runtime, connector)
        upstream.archive("a")
        upstream.receive("bad", "Unreadable")
        upstream.message_failures["bad"] = 503
        with pytest.raises(IncompleteSync):
            await connector.sync()
        await runtime.deliver_outbox()
        assert payloads(holders)[-1].get("closed") is True
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_an_archive_while_history_expired_still_closes_the_thread(tmp_path: Path) -> None:
    """After a 404 on history the snapshot cannot see label changes; the open threads'
    messages are read again, so the archive in the gap is not lost."""
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    upstream.receive("a", "Archived offline")
    upstream.receive("b", "Deleted offline")
    upstream.receive("c", "Still open")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        await settle(runtime, connector)
        upstream.archive("a")
        upstream.delete("b")
        upstream.minimum = upstream.sequence + 1  # the saved cursor expires
        await settle(runtime, connector)
        closed = {p["work"] for p in payloads(holders) if p.get("closed")}
        assert closed == {"gmail://thread/thread-a", "gmail://thread/thread-b"}
        assert len(holders) == 5
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_an_older_inbox_message_never_stored_keeps_its_thread_open(tmp_path: Path) -> None:
    """F4: the close is confirmed with Gmail's whole thread, not just the stored window."""
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    old = upstream.now - timedelta(days=60)
    upstream.receive("old", "Long thread", received_at=old, thread="thread-x")
    upstream.receive("new", "Re: Long thread", thread="thread-x")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        await settle(runtime, connector)
        assert [p.get("closed") for p in payloads(holders)] == [None]
        upstream.archive("new")  # "old" still carries INBOX
        await settle(runtime, connector)
        assert [p.get("closed") for p in payloads(holders)] == [None]
        upstream.archive("old")
        await settle(runtime, connector)
        assert [p.get("closed") for p in payloads(holders)] == [None, True]
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_close_gmail_cannot_confirm_waits_for_a_later_sync(tmp_path: Path) -> None:
    """Silence is never a close: a failed thread read holds the close back, not the others'
    (the sync reports degraded while it waits, F10)."""
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    upstream.receive("a", "Archived")
    upstream.receive("b", "Also archived")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        await settle(runtime, connector)
        upstream.archive("a")
        upstream.archive("b")
        upstream.thread_failures["thread-a"] = 503
        with pytest.raises(IncompleteSync):
            await connector.sync()
        await runtime.deliver_outbox()
        closed = [p["work"] for p in payloads(holders) if p.get("closed")]
        assert closed == ["gmail://thread/thread-b"]
        del upstream.thread_failures["thread-a"]
        await settle(runtime, connector)
        closed = [p["work"] for p in payloads(holders) if p.get("closed")]
        assert closed == ["gmail://thread/thread-b", "gmail://thread/thread-a"]
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_thread_restored_to_the_inbox_while_history_expired_reopens(
    tmp_path: Path,
) -> None:
    """F1: after a history 404 every remembered thread is read again, closed ones included."""
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    upstream.receive("a", "Back from the archive")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        await settle(runtime, connector)
        upstream.archive("a")
        await settle(runtime, connector)
        upstream.relabel("a", add=("INBOX",))
        upstream.minimum = upstream.sequence + 1  # the saved cursor expires
        await settle(runtime, connector)
        assert [p.get("closed") for p in payloads(holders)] == [None, True, None]
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_one_unreadable_thread_after_expiry_does_not_hold_back_the_others(
    tmp_path: Path,
) -> None:
    """F2: a thread that keeps failing stays queued; the rest refresh and report."""
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    upstream.receive("a", "Archived offline")
    upstream.receive("b", "Unreadable for now")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        await settle(runtime, connector)
        upstream.archive("a")
        upstream.archive("b")
        upstream.message_failures["b"] = 503
        upstream.thread_failures["thread-b"] = 503
        upstream.minimum = upstream.sequence + 1  # the saved cursor expires
        with pytest.raises(IncompleteSync):
            await connector.sync()
        await runtime.deliver_outbox()
        closed = [p["work"] for p in payloads(holders) if p.get("closed")]
        assert closed == ["gmail://thread/thread-a"]
        del upstream.message_failures["b"]
        del upstream.thread_failures["thread-b"]
        await settle(runtime, connector)
        closed = [p["work"] for p in payloads(holders) if p.get("closed")]
        assert closed == ["gmail://thread/thread-a", "gmail://thread/thread-b"]
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_an_upgraded_install_reports_the_threads_already_in_its_inbox(
    tmp_path: Path,
) -> None:
    """F3: a database from before thread state backfills the import window's threads once."""
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    upstream.receive("a", "Still open")
    upstream.receive("b", "Archived", labels=["UNREAD"])
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        await settle(runtime, connector)
        with runtime.transaction() as conn:  # the tables an older connector never had
            for table in ("gmail_messages", "gmail_holder_state", "gmail_refresh"):
                conn.execute(f"DROP TABLE {table}")
    finally:
        runtime.close()
        await client.aclose()
    holders.clear()
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        await settle(runtime, connector)
        assert payloads(holders) == [
            {"work": "gmail://thread/thread-a", "holder": "none", "title": "Still open"}
        ]
        upstream.archive("a")
        await settle(runtime, connector)
        assert [p.get("closed") for p in payloads(holders)] == [None, True]
    finally:
        runtime.close()
        await client.aclose()
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        requests = len(upstream.requests)
        await settle(runtime, connector)
        listings = [p for _, p in upstream.requests[requests:] if p.endswith("/messages")]
        assert not listings  # the backfill ran once
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_steady_poll_neither_scans_nor_rewrites_the_thread_state(tmp_path: Path) -> None:
    """F5: holder work follows the threads that changed, not the whole mailbox."""
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    for name in ("a", "b", "c"):
        upstream.receive(name, f"Thread {name}")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    statements: list[str] = []
    try:
        await settle(runtime, connector)
        with runtime.transaction() as conn:
            conn.set_trace_callback(statements.append)
        await settle(runtime, connector)
        upstream.receive("d", "Re: Thread c", thread="thread-c")
        await settle(runtime, connector)
        thread_state = [s for s in statements if "gmail_holder_state" in s or "gmail_messages" in s]
        assert thread_state
        reads = [s for s in thread_state if s.lstrip().upper().startswith(("SELECT", "DELETE"))]
        assert not [s for s in reads if "WHERE" not in s.upper()]
        assert not [
            s
            for s in thread_state
            if "gmail_holder_state" in s and not s.lstrip().upper().startswith("SELECT")
        ]
        assert len(holders) == 3
    finally:
        with runtime.transaction() as conn:
            conn.set_trace_callback(None)
        runtime.close()
        await client.aclose()


def threads_read(upstream: FakeGmail, since: int = 0) -> list[str]:
    """The threads.get requests made since request ``since``, by thread id."""
    return [path.rsplit("/", 1)[-1] for _, path in upstream.requests[since:] if "/threads/" in path]


def due(runtime: AppRuntime) -> list[str]:
    with runtime.transaction() as conn:
        return [row[0] for row in conn.execute("SELECT thread_id FROM gmail_refresh")]


@pytest.mark.anyio
async def test_a_thread_that_never_reads_leaves_the_refresh_queue_after_its_attempts(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """F7: a refresh that can never succeed is given up, not retried (and degraded) forever."""
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    upstream.receive("a", "Readable")
    upstream.receive("b", "Never readable")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        await settle(runtime, connector)
        upstream.thread_failures["thread-b"] = 400
        upstream.minimum = upstream.sequence + 1  # the saved cursor expires
        for _ in range(reconcile.ATTEMPTS - 1):
            with pytest.raises(IncompleteSync):
                await connector.sync()
            upstream.minimum = 1  # the new snapshot's cursor is good again
        await settle(runtime, connector)  # the last attempt gives it up: no longer degraded
        assert due(runtime) == []
        assert "thread-b" in caplog.text
        requests = len(upstream.requests)
        await settle(runtime, connector)
        assert threads_read(upstream, requests) == []  # not retried again
        assert [p.get("closed") for p in payloads(holders)] == [None, None]  # b left as reported
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_history_expiry_reads_a_bounded_number_of_threads_per_sync_and_each_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F8: the re-read after expiry is capped per sync, the rest waits without degrading the
    sync, and a thread the refresh read whole is not read again to confirm its close."""
    monkeypatch.setattr(reconcile, "READS", 2)
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    for name in ("a", "b", "c", "d", "e"):
        upstream.receive(name, f"Thread {name}")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        await settle(runtime, connector)
        upstream.archive("a")
        upstream.minimum = upstream.sequence + 1  # the saved cursor expires
        requests = len(upstream.requests)
        await settle(runtime, connector)  # deferred work is not a degraded sync
        upstream.minimum = 1
        assert len(threads_read(upstream, requests)) == 2
        assert len(due(runtime)) == 3
        for _ in range(3):
            await settle(runtime, connector)
        assert due(runtime) == []
        read = threads_read(upstream, requests)
        assert sorted(read) == [f"thread-{name}" for name in "abcde"]  # each exactly once
        closed = [p["work"] for p in payloads(holders) if p.get("closed")]
        assert closed == ["gmail://thread/thread-a"]
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_first_seen_thread_kept_in_the_inbox_by_older_mail_is_reported_open(
    tmp_path: Path,
) -> None:
    """F6: a thread whose window mail is all archived is confirmed with Gmail's whole thread
    before it is passed over as closed; one that really is closed is still never reported."""
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    old = upstream.now - timedelta(days=60)
    upstream.receive("old", "Kept in the inbox", received_at=old, thread="thread-x")
    upstream.receive("new", "Re: Kept in the inbox", labels=["UNREAD"], thread="thread-x")
    upstream.receive("gone", "Archived", labels=["UNREAD"])
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        await settle(runtime, connector)
        assert [p["work"] for p in payloads(holders)] == ["gmail://thread/thread-x"]
        requests = len(upstream.requests)
        await settle(runtime, connector)
        assert threads_read(upstream, requests) == []  # confirmed once, not every sync
        assert len(holders) == 1
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_first_seen_threads_past_the_cap_are_confirmed_on_later_syncs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F6 within F8's cap: the first-seen threads the sync has no read left for wait, queued."""
    monkeypatch.setattr(reconcile, "READS", 1)
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    old = upstream.now - timedelta(days=60)
    for name in ("x", "y"):
        upstream.receive(f"{name}-old", "Open", received_at=old, thread=f"thread-{name}")
        upstream.receive(name, "Re: Open", labels=["UNREAD"], thread=f"thread-{name}")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        await settle(runtime, connector)
        assert len(holders) == 1
        assert len(due(runtime)) == 1
        await settle(runtime, connector)
        assert sorted(p["work"] for p in payloads(holders)) == [
            "gmail://thread/thread-x",
            "gmail://thread/thread-y",
        ]
        assert due(runtime) == []
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_thread_keeps_its_reported_title_and_a_title_alone_reports_nothing(
    tmp_path: Path,
) -> None:
    """F9: losing the message that named the thread neither re-reports it nor renames it."""
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    upstream.receive("a", "A question")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        await settle(runtime, connector)
        upstream.receive("b", "Re: A question", thread="thread-a")
        await settle(runtime, connector)
        upstream.delete("a")
        await settle(runtime, connector)
        assert len(holders) == 1
        upstream.archive("b")
        await settle(runtime, connector)
        assert payloads(holders)[-1] == {
            "work": "gmail://thread/thread-a",
            "holder": "none",
            "title": "A question",
            "closed": True,
        }
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_message_stored_without_a_subject_gets_it_once_read(tmp_path: Path) -> None:
    """F9: a message seeded by a label change (no subject yet) takes its subject when read."""
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    upstream.receive("a", "Named later")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages)
    try:
        await settle(runtime, connector)
        with runtime.transaction() as conn:
            conn.execute("UPDATE gmail_messages SET title='' WHERE id='a'")
            state.remember(conn, Mail.model_validate(upstream.records["a"]))
            row = conn.execute("SELECT title FROM gmail_messages WHERE id='a'").fetchone()
        assert row[0] == "Named later"
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_close_that_never_confirms_is_given_up_visibly_and_a_later_change_retries_it(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """F10: a closing thread whose read keeps failing is counted like a refresh: the sync is
    degraded until ``ATTEMPTS`` failures, then it is given up with a warning and left as last
    reported. F12: a later label change on that thread confirms it again."""
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    upstream.receive("a", "Archived but unreadable")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        await settle(runtime, connector)
        upstream.archive("a")
        upstream.thread_failures["thread-a"] = 400
        for _ in range(reconcile.ATTEMPTS - 1):
            with pytest.raises(IncompleteSync):
                await connector.sync()
        await settle(runtime, connector)  # the last attempt gives it up: no longer degraded
        assert "thread-a" in caplog.text
        assert due(runtime) == []
        requests = len(upstream.requests)
        await settle(runtime, connector)
        assert threads_read(upstream, requests) == []  # not retried again
        assert [p.get("closed") for p in payloads(holders)] == [None]  # left as reported
        del upstream.thread_failures["thread-a"]
        upstream.relabel("a", add=("STARRED",))
        await settle(runtime, connector)
        assert [p.get("closed") for p in payloads(holders)] == [None, True]
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_thread_whose_refresh_failed_is_not_read_again_in_the_same_sync(
    tmp_path: Path,
) -> None:
    """F11: report() does not re-read a thread refresh() already tried this sync; a later
    successful confirmation clears its attempt."""
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    upstream.receive("a", "Archived")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        await settle(runtime, connector)
        with runtime.transaction() as conn:
            state.queue_refresh(conn, ["thread-a"])
        upstream.archive("a")
        upstream.thread_failures["thread-a"] = 503
        requests = len(upstream.requests)
        with pytest.raises(IncompleteSync):
            await connector.sync()
        assert threads_read(upstream, requests) == ["thread-a"]
        del upstream.thread_failures["thread-a"]
        await settle(runtime, connector)
        assert due(runtime) == []
        assert [p.get("closed") for p in payloads(holders)] == [None, True]
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_another_install_imports_the_window_again(tmp_path: Path) -> None:
    """A move to another PPMA install forgets what the old one was told (#1060)."""
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    upstream.receive("a", "Test a")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        assert connector.runtime.prepare_install("http://127.0.0.1:8765") is False
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert [message["payload"]["upstream_id"] for message in messages.values()] == ["a"]
        assert len(holders) == 1
        messages.clear()
        holders.clear()
        assert connector.runtime.prepare_install("http://127.0.0.1:9999") is True
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert [message["payload"]["upstream_id"] for message in messages.values()] == ["a"]
        assert len(holders) == 1
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_same_install_relink_resets_nothing(tmp_path: Path) -> None:
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    upstream.receive("a", "Test a")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        assert connector.runtime.prepare_install("http://127.0.0.1:8765") is False
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert len(messages) == 1
        messages.clear()
        holders.clear()
        assert connector.runtime.prepare_install("http://127.0.0.1:8765") is False
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert messages == {}
        assert holders == []
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_relink_during_a_sync_does_not_commit_over_the_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    upstream = FakeGmail()
    messages: dict[str, Any] = {}
    holders: list[dict[str, Any]] = []
    upstream.receive("a", "Test a")
    runtime, client, connector = build(tmp_path / "app.db", upstream, messages, holders)
    try:
        assert connector.runtime.prepare_install("http://127.0.0.1:8765") is False
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert len(messages) == 1
        messages.clear()
        holders.clear()
        listing = connector.api.history

        async def listing_then_relink(cursor: str, page: str | None) -> dict[str, Any]:
            answer = await listing(cursor, page)
            assert connector.runtime.prepare_install("http://127.0.0.1:9999") is True
            return answer

        monkeypatch.setattr(connector.api, "history", listing_then_relink)
        assert await connector.sync() is False
        monkeypatch.setattr(connector.api, "history", listing)
        await runtime.deliver_outbox()
        assert messages == {}
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert [message["payload"]["upstream_id"] for message in messages.values()] == ["a"]
    finally:
        runtime.close()
        await client.aclose()
