"""The real connector and SDK run on fake north HTTP and a fake Calendar REST upstream."""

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
from ppma_bridge.sdk import AppRuntime, ManualClock
from ppma_bridge.sync import read_value, write_value
from ppma_gcal import CalendarConnector
from ppma_gcal.api import CalendarAPI
from ppma_gcal.models import BlockMove, CalendarEvent, manifest

from ppma_conformance.fake_calendar import FAKE_TOKEN, FakeCalendar
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.manifest import ToolEffect

NOW = datetime(2026, 10, 17, 12, tzinfo=UTC)


class North:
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


class Tokens:
    async def token(self, *, force: bool = False) -> str:
        return FAKE_TOKEN


class RevokedTokens:
    """An account whose grant the provider now refuses with ``401``."""

    async def token(self, *, force: bool = False) -> str:
        return "offline-revoked-token"


def build(
    path: Path, north: North, upstream: FakeCalendar, *, tokens: Any = None
) -> tuple[AppRuntime, ContractClient, CalendarConnector]:
    client = ContractClient(
        "http://127.0.0.1:8765",
        "app-token",
        space="me",
        app="gcal",
        transport=httpx.MockTransport(north.reply),
    )
    clock = ManualClock(NOW)
    runtime = AppRuntime(manifest(), client, path, clock)
    api = CalendarAPI(
        GoogleHTTP(
            "https://www.googleapis.com/calendar/v3",
            Tokens() if tokens is None else tokens,
            api_path="/calendar/v3",
            transport=httpx.MockTransport(upstream.respond),
        )
    )
    return runtime, client, CalendarConnector(runtime, api, clock=clock)


def command() -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.COMMAND,
        type="gcal.add_block",
        space="me",
        source=Source(app="ppma", app_version="0"),
        target="gcal",
        occurred_at=NOW,
        expires_at=NOW + timedelta(hours=1),
        confidence=0.9,
        rationale="test block",
        decision_id=new_ulid(),
        payload={
            "title": "Test block",
            "start": "2026-10-18T08:00:00Z",
            "end": "2026-10-18T09:00:00Z",
        },
    )


def test_minimal_calendar_tombstone_with_empty_etag_stays_readable() -> None:
    event = CalendarEvent(id="a", status="cancelled", etag="")
    assert event.revision
    assert event.fact()["status"] == "cancelled"


def test_a_move_does_not_match_a_time_without_an_offset() -> None:
    """An offset-less ``dateTime`` is unreadable rather than a ``TypeError`` in verification."""
    move = BlockMove(upstream_id="a", start="2026-10-18T10:00:00Z", end="2026-10-18T11:00:00Z")
    assert not move.matches(
        {
            "start": {"dateTime": "2026-10-18T10:00:00"},
            "end": {"dateTime": "2026-10-18T11:00:00"},
        }
    )


def test_add_block_declares_its_upstream_create() -> None:
    """The Calendar write is a create that happens upstream, not an untethered external effect.

    Declaring ``external`` used to be the only way past the SDK's ``tool()`` guard; it told PPMA
    something untrue about the effect (#551). The truthful ``create`` keeps the reconcile hook
    that recovery verifies the write with.
    """
    tool = next(decl for decl in manifest().tools if decl.name == "gcal.add_block")
    assert tool.effect is ToolEffect.CREATE


@pytest.mark.anyio
async def test_sync_pagination_outbox_failure_restart_and_expired_cursor(tmp_path: Path) -> None:
    north, upstream = North(), FakeCalendar(page_size=1)
    for identifier in ("a", "b", "c"):
        upstream.edit(identifier, summary="Test event " + identifier)
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        assert await connector.sync()
        north.fail = True
        await runtime.deliver_outbox()
        first_ids = set(north.attempts)
        assert len(first_ids) == 3
    finally:
        runtime.close()
        await client.aclose()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        north.fail = False
        await runtime.deliver_outbox()
        assert set(north.messages) == first_ids
        with runtime.transaction() as conn:
            write_value(conn, "gcal/cursor", "expired")
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert set(north.messages) == first_ids
        upstream.edit("a", summary="User changed the title")
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert len(north.messages) == 4
        assert any(
            message["payload"].get("title") == "User changed the title"
            for message in north.messages.values()
        )
        assert FAKE_TOKEN not in json.dumps(north.messages)
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_command_once_echo_link_and_later_user_edit(tmp_path: Path) -> None:
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        request = command()
        upstream.drop_insert_response = True
        await runtime._handle_command(request)
        await runtime._handle_command(request)
        await runtime.deliver_outbox()
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "executed"
        assert len(upstream.inserts) == 1
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert [message["type"] for message in north.messages.values()] == ["command.outcome"]
        with runtime.transaction() as conn:
            echo = conn.execute("SELECT outcome_id FROM gcal_echoes").fetchone()
            assert echo[0] == outcome.id
        identifier = connector.upstream_id(request.id)
        upstream.edit(identifier, summary="User edit after PPMA's write")
        assert await connector.sync()
        await runtime.deliver_outbox()
        news = [
            message
            for message in north.messages.values()
            if message["type"] == "gcal.event_changed"
        ]
        assert len(news) == 1
        assert news[0]["payload"]["upstream_id"] == identifier
        assert news[0]["payload"]["title"] == "User edit after PPMA's write"
        assert FAKE_TOKEN not in json.dumps(north.messages)
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_write_verified_names_the_command_not_its_outcome(tmp_path: Path) -> None:
    """An echo event's causation is the command that caused it, as the contract says (#551)."""
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        request = command()
        await runtime._handle_command(request)
        recorded = runtime.recorded_outcome(request.id)
        assert recorded is not None
        # The write's outcome was not a success, yet the event is there: the echo is a fact.
        failed = recorded.model_copy(update={"payload": {**recorded.payload, "status": "failed"}})
        runtime.recorded_outcome = lambda _id: failed  # type: ignore[assignment]  # test seam
        assert await connector.sync()
        await runtime.deliver_outbox()
        verified = [m for m in north.messages.values() if m["type"] == "gcal.write_verified"]
        assert len(verified) == 1
        assert verified[0]["causation_id"] == request.id
        assert verified[0]["causation_id"] != recorded.id
        assert verified[0]["payload"]["command_id"] == request.id
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_crash_after_upstream_insert_is_reconciled_without_inserting_again(
    tmp_path: Path,
) -> None:
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    request = command()
    try:
        upstream.crash_after_insert = True
        with pytest.raises(asyncio.CancelledError):
            await runtime._handle_command(request)
        assert runtime.recorded_outcome(request.id) is None
        assert len(upstream.inserts) == 1
    finally:
        runtime.close()
        await client.aclose()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        await runtime._recover()
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "executed"
        assert len(upstream.inserts) == 1
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert all(message["type"] == "command.outcome" for message in north.messages.values())
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_full_sync_absence_and_minimal_cancellation_are_facts(tmp_path: Path) -> None:
    north, upstream = North(), FakeCalendar()
    upstream.edit("a", summary="Test appointment")
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        await connector.sync()
        await runtime.deliver_outbox()
        upstream.records.clear()
        with runtime.transaction() as conn:
            write_value(conn, "gcal/cursor", "expired")
        await connector.sync()
        await runtime.deliver_outbox()
        assert any(
            message["payload"].get("status") == "unavailable" for message in north.messages.values()
        )
        upstream.records["a"] = {"id": "a", "status": "cancelled"}
        with runtime.transaction() as conn:
            write_value(conn, "gcal/cursor", "expired")
        await connector.sync()
        await runtime.deliver_outbox()
        assert any(
            message["payload"].get("status") == "cancelled" for message in north.messages.values()
        )
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_invalid_event_is_retained_while_other_facts_and_cursor_advance(
    tmp_path: Path,
) -> None:
    north, upstream = North(), FakeCalendar()
    upstream.edit("bad", summary="Invalid timestamp", start={"dateTime": "not-a-date"})
    upstream.edit("good", summary="Healthy event")
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        with pytest.raises(ProviderError, match="queued for retry"):
            await connector.sync()
        await runtime.deliver_outbox()
        assert {value["payload"]["upstream_id"] for value in north.messages.values()} == {"good"}
        with runtime.transaction() as conn:
            assert read_value(conn, "gcal/cursor") == f"c{upstream.sequence}"
            assert conn.execute("SELECT count(*) FROM gcal_pending").fetchone()[0] == 1
    finally:
        runtime.close()
        await client.aclose()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        upstream.edit("later", summary="Another healthy event")
        with pytest.raises(ProviderError, match="queued for retry"):
            await connector.sync()
        await runtime.deliver_outbox()
        assert len(north.messages) == 2
        # Recover via the bounded retry queue, even without a new sync notification.
        upstream.records["bad"]["start"] = {"dateTime": NOW.isoformat()}
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert {value["payload"]["upstream_id"] for value in north.messages.values()} == {
            "good",
            "later",
            "bad",
        }
        with runtime.transaction() as conn:
            assert conn.execute("SELECT count(*) FROM gcal_pending").fetchone()[0] == 0
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_pending_record_retains_the_actual_provider_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    north, upstream = North(), FakeCalendar()
    upstream.edit("bad", start={"dateTime": "invalid"})
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)

    async def unavailable(identifier: str) -> dict[str, Any]:
        raise ProviderError(503, "Synthetic provider outage")

    try:
        with pytest.raises(ProviderError, match="queued for retry"):
            await connector.sync()
        upstream.edit("healthy", summary="Healthy change during per-record outage")
        monkeypatch.setattr(connector.api, "get", unavailable)
        with pytest.raises(ProviderError) as exc:
            await connector.sync()
        assert exc.value.status == 503
        assert "HTTP 503" in str(exc.value)
        await runtime.deliver_outbox()
        assert {event["payload"]["upstream_id"] for event in north.messages.values()} == {"healthy"}
        with runtime.transaction() as conn:
            assert read_value(conn, "gcal/cursor") == f"c{upstream.sequence}"
            assert conn.execute("SELECT count(*) FROM gcal_pending").fetchone()[0] == 1
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize("status", [404, 410])
async def test_gone_retained_event_is_removed_without_resetting_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
) -> None:
    north, upstream = North(), FakeCalendar()
    upstream.edit("bad", start={"dateTime": "invalid"})
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    cursors: list[str | None] = []
    original = connector.api.changes

    async def gone(identifier: str) -> dict[str, Any]:
        raise ProviderError(status, "Synthetic deleted event")

    async def changes(cursor: str | None, page: str | None) -> dict[str, Any]:
        cursors.append(cursor)
        return await original(cursor, page)

    try:
        with pytest.raises(IncompleteSync):
            await connector.sync()
        upstream.edit("healthy", summary="Healthy change after deletion")
        monkeypatch.setattr(connector.api, "get", gone)
        monkeypatch.setattr(connector.api, "changes", changes)
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert cursors == ["c1"]
        assert {event["payload"]["upstream_id"] for event in north.messages.values()} == {"healthy"}
        with runtime.transaction() as conn:
            assert conn.execute("SELECT count(*) FROM gcal_pending").fetchone()[0] == 0
            assert read_value(conn, "gcal/cursor") == "c2"
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_retained_event_rate_limit_still_stops_further_provider_requests(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    north, upstream = North(), FakeCalendar()
    upstream.edit("bad", start={"dateTime": "invalid"})
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)

    async def limited(identifier: str) -> dict[str, Any]:
        raise ProviderError(429, "Synthetic rate limit")

    async def no_more_requests(cursor: str | None, page: str | None) -> dict[str, Any]:
        raise AssertionError("rate limiting must back off before requesting another page")

    try:
        with pytest.raises(IncompleteSync):
            await connector.sync()
        monkeypatch.setattr(connector.api, "get", limited)
        monkeypatch.setattr(connector.api, "changes", no_more_requests)
        with pytest.raises(ProviderError) as exc:
            await connector.sync()
        assert exc.value.status == 429
        assert not isinstance(exc.value, IncompleteSync)
        with runtime.transaction() as conn:
            assert conn.execute("SELECT count(*) FROM gcal_pending").fetchone()[0] == 1
            assert read_value(conn, "gcal/cursor") == "c1"
    finally:
        runtime.close()
        await client.aclose()


def test_every_emitted_event_is_labelled_so_it_is_not_unknown_to_the_flow_policy() -> None:
    assert all(declared.sensitivity == "personal" for declared in manifest().emits)


@pytest.mark.anyio
async def test_another_install_imports_the_calendar_again(tmp_path: Path) -> None:
    """A move to another PPMA install forgets what the old one was told (#1060)."""
    north, upstream = North(), FakeCalendar()
    upstream.edit("a", summary="Test event a")
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        assert connector.runtime.prepare_install("http://127.0.0.1:8765") is False
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert [message["type"] for message in north.messages.values()] == ["gcal.event_changed"]
        north.messages.clear()
        north.attempts.clear()
        assert connector.runtime.prepare_install("http://127.0.0.1:9999") is True
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert [message["type"] for message in north.messages.values()] == ["gcal.event_changed"]
        assert next(iter(north.messages.values()))["payload"]["upstream_id"] == "a"
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_same_install_relink_resets_nothing(tmp_path: Path) -> None:
    north, upstream = North(), FakeCalendar()
    upstream.edit("a", summary="Test event a")
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        assert connector.runtime.prepare_install("http://127.0.0.1:8765") is False
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert len(north.messages) == 1
        north.messages.clear()
        north.attempts.clear()
        assert connector.runtime.prepare_install("http://127.0.0.1:8765") is False
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert north.messages == {}
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_relink_during_a_sync_does_not_commit_over_the_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    north, upstream = North(), FakeCalendar()
    upstream.edit("a", summary="Test event a")
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        assert connector.runtime.prepare_install("http://127.0.0.1:8765") is False
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert len(north.messages) == 1
        north.messages.clear()
        north.attempts.clear()
        changes = connector.api.changes

        async def changes_then_relink(cursor: str | None, page: str | None) -> dict[str, Any]:
            answer = await changes(cursor, page)
            assert connector.runtime.prepare_install("http://127.0.0.1:9999") is True
            return answer

        monkeypatch.setattr(connector.api, "changes", changes_then_relink)
        assert await connector.sync() is False
        monkeypatch.setattr(connector.api, "changes", changes)
        await runtime.deliver_outbox()
        assert north.messages == {}
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert [message["type"] for message in north.messages.values()] == ["gcal.event_changed"]
    finally:
        runtime.close()
        await client.aclose()


def move_command(
    identifier: str, start: str = "2026-10-18T10:00:00Z", end: str = "2026-10-18T11:00:00Z"
) -> Message:
    """A reschedule of one block, as the app's confirmation flow sends it (#1001)."""
    base = command()
    return base.model_copy(
        update={
            "id": new_ulid(),
            "type": "gcal.move_block",
            "payload": {"upstream_id": identifier, "start": start, "end": end},
        }
    )


async def _add(upstream: FakeCalendar, runtime: AppRuntime, connector: CalendarConnector) -> str:
    request = command()
    await runtime._handle_command(request)
    return connector.upstream_id(request.id)


@pytest.mark.anyio
async def test_move_block_moves_only_a_ppma_block_and_links_its_echo(tmp_path: Path) -> None:
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        identifier = await _add(upstream, runtime, connector)
        request = move_command(identifier)
        await runtime._handle_command(request)
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "executed"
        moved = upstream.records[identifier]
        assert moved["start"]["dateTime"] == "2026-10-18T10:00:00+00:00"
        # The block keeps the title and the tags that say PPMA created it.
        assert moved["summary"] == "Test block"
        assert moved["extendedProperties"]["private"]["ppma_instance"] == connector.instance
        # A retried command leaves the same instants and sends no second change.
        await runtime._handle_command(request)
        assert sum(1 for method, _ in upstream.requests if method == "PATCH") == 1
        await runtime.deliver_outbox()
        # The move's own echo is not a new fact; a later user edit is.
        assert await connector.sync()
        await runtime.deliver_outbox()
        assert all(m["type"] == "command.outcome" for m in north.messages.values())
        upstream.edit(identifier, summary="User edit after the move")
        assert await connector.sync()
        await runtime.deliver_outbox()
        news = [m for m in north.messages.values() if m["type"] == "gcal.event_changed"]
        assert len(news) == 1
        assert news[0]["payload"]["title"] == "User edit after the move"
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_move_block_refuses_an_event_ppma_did_not_create(tmp_path: Path) -> None:
    north, upstream = North(), FakeCalendar()
    upstream.edit(
        "personal",
        summary="Personal meeting",
        start={"dateTime": "2026-10-18T10:00:00Z"},
        end={"dateTime": "2026-10-18T11:00:00Z"},
    )
    runtime, client, _ = build(tmp_path / "app.db", north, upstream)
    try:
        request = move_command("personal")
        await runtime._handle_command(request)
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "rejected"
        assert "PPMA created" in outcome.payload["detail"]
        # Nothing was written: the personal event keeps its time.
        assert upstream.records["personal"]["start"]["dateTime"] == "2026-10-18T10:00:00Z"
        assert not any(method == "PATCH" for method, _ in upstream.requests)
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_move_block_reconciles_a_lost_update_response(tmp_path: Path) -> None:
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        identifier = await _add(upstream, runtime, connector)
        upstream.drop_update_response = True
        request = move_command(identifier)
        await runtime._handle_command(request)
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "executed"
        assert upstream.records[identifier]["start"]["dateTime"] == "2026-10-18T10:00:00+00:00"
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_crash_after_a_move_is_reconciled_without_moving_again(tmp_path: Path) -> None:
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        identifier = await _add(upstream, runtime, connector)
        request = move_command(identifier)
        upstream.crash_after_update = True
        with pytest.raises(asyncio.CancelledError):
            await runtime._handle_command(request)
        assert runtime.recorded_outcome(request.id) is None
    finally:
        runtime.close()
        await client.aclose()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        await runtime._recover()
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "executed"
        assert upstream.records[identifier]["start"]["dateTime"] == "2026-10-18T10:00:00+00:00"
    finally:
        runtime.close()
        await client.aclose()


def test_move_block_declares_an_upstream_update() -> None:
    tool = next(decl for decl in manifest().tools if decl.name == "gcal.move_block")
    assert tool.effect is ToolEffect.UPDATE
    assert tool.reversible
    assert "upstream_id" in tool.input_schema["properties"]


@pytest.mark.anyio
async def test_move_refuses_when_the_block_changed_since_it_was_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A user's edit between the ownership read and the PATCH is not overwritten (#1001 F6)."""
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        identifier = await _add(upstream, runtime, connector)
        read = connector.api.get

        async def racing_read(upstream_id: str) -> dict[str, Any]:
            record = await read(upstream_id)
            upstream.edit(identifier, summary="User drag")
            return record

        monkeypatch.setattr(connector.api, "get", racing_read)
        request = move_command(identifier)
        await runtime._handle_command(request)
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "rejected"
        assert "changed while the move was prepared" in outcome.payload["detail"]
        # The user's block keeps its original time: the conditional write wrote nothing.
        assert upstream.records[identifier]["start"]["dateTime"] == "2026-10-18T08:00:00+00:00"
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_sync_waits_for_a_move_so_its_echo_is_never_a_user_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sync cannot read the PATCH's revision before the receipt is committed (#1001 F1)."""
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        identifier = await _add(upstream, runtime, connector)
        assert await connector.sync()  # a cursor after the add
        await runtime.deliver_outbox()
        started, release = asyncio.Event(), asyncio.Event()
        update = connector.api.update

        async def slow_update(*args: Any, **kwargs: Any) -> dict[str, Any]:
            started.set()
            await release.wait()
            return await update(*args, **kwargs)

        monkeypatch.setattr(connector.api, "update", slow_update)
        moving = asyncio.create_task(runtime._handle_command(move_command(identifier)))
        await started.wait()
        syncing = asyncio.create_task(connector.sync())
        await asyncio.sleep(0)
        # The move holds the sync off while its write is in flight.
        assert connector._sync_lock.locked()
        assert not syncing.done()
        release.set()
        await moving
        assert await syncing
        await runtime.deliver_outbox()
        assert not [m for m in north.messages.values() if m["type"] == "gcal.event_changed"]
        assert upstream.records[identifier]["start"]["dateTime"] == "2026-10-18T10:00:00+00:00"
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_recovery_holds_the_sync_off_so_its_receipt_lands_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sync between recovery's read and its receipt would report the move as a user edit.

    ``move_block`` holds the sync lock across its read and receipt; recovery repeats the same
    sequence and must serialize the same way (#1001 F8).
    """
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        identifier = await _add(upstream, runtime, connector)
        assert await connector.sync()  # a cursor and a sensed fact before the move
        await runtime.deliver_outbox()
        request = move_command(identifier)
        upstream.crash_after_update = True
        with pytest.raises(asyncio.CancelledError):
            await runtime._handle_command(request)
    finally:
        runtime.close()
        await client.aclose()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        started, release = asyncio.Event(), asyncio.Event()
        get = connector.api.get

        async def slow_get(upstream_id: str) -> dict[str, Any]:
            started.set()
            await release.wait()
            return await get(upstream_id)

        monkeypatch.setattr(connector.api, "get", slow_get)
        recovering = asyncio.create_task(runtime._recover())
        await started.wait()
        syncing = asyncio.create_task(connector.sync())
        await asyncio.sleep(0)
        # Recovery holds the sync off until the moved revision has its receipt.
        assert connector._sync_lock.locked()
        assert not syncing.done()
        release.set()
        await recovering
        assert await syncing
        await runtime.deliver_outbox()
        assert not [m for m in north.messages.values() if m["type"] == "gcal.event_changed"]
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_user_edit_during_a_lost_move_response_is_not_absorbed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read-back's revision may carry a user's edit, so it is not receipted as the move's.

    A lost PATCH response is verified by reading the block back; if the block changed beyond its
    times in the meantime, that revision must still become ``gcal.event_changed`` (#1001 F9).
    """
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        identifier = await _add(upstream, runtime, connector)
        assert await connector.sync()  # a cursor after the add
        await runtime.deliver_outbox()
        update = connector.api.update

        async def lost_after_a_user_edit(*args: Any, **kwargs: Any) -> dict[str, Any]:
            await update(*args, **kwargs)
            upstream.edit(identifier, summary="User renamed")
            raise ProviderError(503, "response lost after update")

        monkeypatch.setattr(connector.api, "update", lost_after_a_user_edit)
        request = move_command(identifier)
        await runtime._handle_command(request)
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "executed"
        assert outcome.payload["result"]["revision"] == upstream.records[identifier]["etag"]
        assert await connector.sync()
        await runtime.deliver_outbox()
        news = [m for m in north.messages.values() if m["type"] == "gcal.event_changed"]
        # The user's rename is a fact, not PPMA's move echo.
        assert [m["payload"]["title"] for m in news][-1] == "User renamed"
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_timezone_change_during_a_lost_move_response_is_not_absorbed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A time zone edit keeps the instant but is still the user's, not the move's (#1001 F12)."""
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        identifier = await _add(upstream, runtime, connector)
        assert await connector.sync()  # a cursor after the add
        await runtime.deliver_outbox()
        update = connector.api.update

        async def lost_after_a_timezone_edit(*args: Any, **kwargs: Any) -> dict[str, Any]:
            await update(*args, **kwargs)
            start = upstream.records[identifier]["start"]
            upstream.edit(identifier, start={**start, "timeZone": "Asia/Shanghai"})
            raise ProviderError(503, "response lost after update")

        monkeypatch.setattr(connector.api, "update", lost_after_a_timezone_edit)
        request = move_command(identifier)
        await runtime._handle_command(request)
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "executed"
        assert outcome.payload["result"]["revision"] == upstream.records[identifier]["etag"]
        assert await connector.sync()
        await runtime.deliver_outbox()
        news = [m for m in north.messages.values() if m["type"] == "gcal.event_changed"]
        assert news[-1]["payload"]["start"]["timeZone"] == "Asia/Shanghai"
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_move_refuses_a_block_without_a_revision(tmp_path: Path) -> None:
    """Without an etag the PATCH would be unconditional, so the move writes nothing (#1001 F11)."""
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        identifier = await _add(upstream, runtime, connector)
        upstream.records[identifier].pop("etag")
        request = move_command(identifier)
        await runtime._handle_command(request)
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "rejected"
        assert "no revision" in outcome.payload["detail"]
        assert not any(method == "PATCH" for method, _ in upstream.requests)
        assert upstream.records[identifier]["start"]["dateTime"] == "2026-10-18T08:00:00+00:00"
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_move_reports_a_block_deleted_before_it_could_be_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A block gone by the read-back is the explained no-write result, not an escaping 404."""
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        identifier = await _add(upstream, runtime, connector)

        async def deleted_before_the_write(*args: Any, **kwargs: Any) -> dict[str, Any]:
            upstream.records.pop(identifier, None)
            raise ProviderError(404, "not found")

        monkeypatch.setattr(connector.api, "update", deleted_before_the_write)
        request = move_command(identifier)
        await runtime._handle_command(request)
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "rejected"
        assert "deleted while it was moved" in outcome.payload["detail"]
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_status_edit_made_while_the_process_was_down_is_not_absorbed(
    tmp_path: Path,
) -> None:
    """Recovery compares every sensed field a move leaves alone, status included (#1001 F10)."""
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        identifier = await _add(upstream, runtime, connector)
        assert await connector.sync()  # a cursor and a sensed fact before the move
        await runtime.deliver_outbox()
        request = move_command(identifier)
        upstream.crash_after_update = True
        with pytest.raises(asyncio.CancelledError):
            await runtime._handle_command(request)
        assert runtime.recorded_outcome(request.id) is None
    finally:
        runtime.close()
        await client.aclose()
    # While PPMA is down the user marks the moved block tentative.
    upstream.edit(identifier, status="tentative")
    edited = upstream.records[identifier]["etag"]
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        await runtime._recover()
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "executed"
        assert outcome.payload["result"]["revision"] == edited
        assert await connector.sync()
        await runtime.deliver_outbox()
        news = [m for m in north.messages.values() if m["type"] == "gcal.event_changed"]
        # The user's status change is a fact, not the move's echo.
        assert news[-1]["payload"]["status"] == "tentative"
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_description_edit_made_while_the_process_was_down_is_not_absorbed(
    tmp_path: Path,
) -> None:
    """The baseline the move read carries fields sensing does not, so their edits count too."""
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        identifier = await _add(upstream, runtime, connector)
        assert await connector.sync()
        await runtime.deliver_outbox()
        request = move_command(identifier)
        upstream.crash_after_update = True
        with pytest.raises(asyncio.CancelledError):
            await runtime._handle_command(request)
        assert runtime.recorded_outcome(request.id) is None
    finally:
        runtime.close()
        await client.aclose()
    # A description edit never reaches a sensed fact, so only the pre-write record can show it.
    upstream.edit(identifier, description="Notes added while PPMA was down")
    edited = upstream.records[identifier]["etag"]
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        await runtime._recover()
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "executed"
        assert outcome.payload["result"]["revision"] == edited
        assert await connector.sync()
        await runtime.deliver_outbox()
        news = [m for m in north.messages.values() if m["type"] == "gcal.event_changed"]
        assert news[-1]["payload"]["revision"] == edited
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_user_edit_that_keeps_title_and_instants_is_still_a_fact(tmp_path: Path) -> None:
    """A tentative or recurring block is a user change even though its effect looks like ours."""
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        identifier = await _add(upstream, runtime, connector)
        await runtime.deliver_outbox()
        assert await connector.sync()  # the insert's own echo
        await runtime.deliver_outbox()
        upstream.edit(identifier, status="tentative", recurrence=["RRULE:FREQ=WEEKLY"])
        assert await connector.sync()
        await runtime.deliver_outbox()
        news = [m for m in north.messages.values() if m["type"] == "gcal.event_changed"]
        assert len(news) == 1
        assert news[0]["payload"]["status"] == "tentative"
        assert news[0]["payload"]["recurrence"] == ["RRULE:FREQ=WEEKLY"]
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_replayed_pre_move_revision_is_not_a_user_edit(tmp_path: Path) -> None:
    """A cursor from before the block existed replays every PPMA revision, none as a fact."""
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        assert await connector.sync()  # the cursor predates the block
        identifier = await _add(upstream, runtime, connector)
        await runtime._handle_command(move_command(identifier))
        await runtime.deliver_outbox()
        assert await connector.sync()  # replays the added revision and the moved one
        await runtime.deliver_outbox()
        assert not [m for m in north.messages.values() if m["type"] == "gcal.event_changed"]
        assert upstream.records[identifier]["start"]["dateTime"] == "2026-10-18T10:00:00+00:00"
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_move_baseline_outlives_its_handler_until_the_outcome_commits(
    tmp_path: Path,
) -> None:
    """The handler cannot delete its baseline before the SDK commits its outcome (#1001 F14)."""
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        identifier = await _add(upstream, runtime, connector)
        request = move_command(identifier)
        await runtime._handle_command(request)
        with runtime.transaction() as conn:
            # The handler has returned still holding the record it read before the PATCH.
            assert conn.execute("SELECT baseline FROM gcal_moves").fetchone() is not None
        assert runtime.recorded_outcome(request.id) is not None
    finally:
        runtime.close()
        await client.aclose()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        # The committed outcome is what makes the baseline unnecessary, and startup can see it.
        with runtime.transaction() as conn:
            assert conn.execute("SELECT baseline FROM gcal_moves").fetchone() is None
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_recovery_reports_a_deleted_block_the_provider_answered_with_410(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 410 from the recovery read is the explained failed outcome, like 404 (#1001 F15)."""
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    request = move_command("ppma-gone")

    async def crash(_upstream_id: str) -> dict[str, Any]:
        raise asyncio.CancelledError

    try:
        monkeypatch.setattr(connector.api, "get", crash)
        with pytest.raises(asyncio.CancelledError):
            await runtime._handle_command(request)
    finally:
        runtime.close()
        await client.aclose()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)

    async def gone(_upstream_id: str) -> dict[str, Any]:
        raise ProviderError(410, "gone")

    try:
        monkeypatch.setattr(connector.api, "get", gone)
        await runtime._recover()
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "failed"
        assert "was not found" in outcome.payload["detail"]
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize("status", [404, 410])
async def test_move_refuses_a_block_that_no_longer_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    """A block deleted before the move is explained, not a bare provider error (#1001 F17)."""
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        identifier = await _add(upstream, runtime, connector)

        async def gone(_upstream_id: str) -> dict[str, Any]:
            raise ProviderError(status, "gone")

        monkeypatch.setattr(connector.api, "get", gone)
        request = move_command(identifier)
        await runtime._handle_command(request)
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "rejected"
        assert "no longer exists" in outcome.payload["detail"]
        assert not any(method == "PATCH" for method, _ in upstream.requests)
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_successful_move_sweeps_earlier_decided_baselines(tmp_path: Path) -> None:
    """A long-lived process drops decided baselines on the next move, not only at startup (F16)."""
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        identifier = await _add(upstream, runtime, connector)
        first = move_command(identifier)
        await runtime._handle_command(first)
        assert runtime.recorded_outcome(first.id) is not None
        with runtime.transaction() as conn:
            # The handler cannot drop its own row; the outcome only became visible afterwards.
            assert [row[0] for row in conn.execute("SELECT command_id FROM gcal_moves")] == [
                first.id
            ]
        second = move_command(identifier, start="2026-10-18T12:00:00Z", end="2026-10-18T13:00:00Z")
        await runtime._handle_command(second)
        with runtime.transaction() as conn:
            # The sweep at the start of the second move dropped the decided row.
            assert [row[0] for row in conn.execute("SELECT command_id FROM gcal_moves")] == [
                second.id
            ]
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_recovery_reports_an_added_block_the_provider_answered_with_410(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An interrupted add's 410 is the explained failed outcome, like the move's (#1001 F18)."""
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    request = command()
    try:
        upstream.crash_after_insert = True
        with pytest.raises(asyncio.CancelledError):
            await runtime._handle_command(request)
    finally:
        runtime.close()
        await client.aclose()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)

    async def gone(_identifier: str) -> dict[str, Any]:
        raise ProviderError(410, "gone")

    try:
        monkeypatch.setattr(connector.api, "get", gone)
        await runtime._recover()
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "failed"
        assert "was not found" in outcome.payload["detail"]
        assert len(upstream.inserts) == 1
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_recovery_does_not_execute_a_move_of_an_event_ppma_did_not_create(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recovery repeats the ownership rule: an interrupted move of another's event fails."""
    north, upstream = North(), FakeCalendar()
    upstream.edit(
        "personal",
        summary="Personal meeting",
        start={"dateTime": "2026-10-18T10:00:00Z"},
        end={"dateTime": "2026-10-18T11:00:00Z"},
    )
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    request = move_command("personal")

    async def crash(_upstream_id: str) -> dict[str, Any]:
        raise asyncio.CancelledError

    try:
        monkeypatch.setattr(connector.api, "get", crash)
        with pytest.raises(asyncio.CancelledError):
            await runtime._handle_command(request)
        assert runtime.recorded_outcome(request.id) is None
    finally:
        runtime.close()
        await client.aclose()
    runtime, client, _ = build(tmp_path / "app.db", north, upstream)
    try:
        await runtime._recover()
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "failed"
        assert "not created by PPMA" in outcome.payload["detail"]
        assert upstream.records["personal"]["start"]["dateTime"] == "2026-10-18T10:00:00Z"
    finally:
        runtime.close()
        await client.aclose()


def freebusy_uri(start: str = "2026-10-18T00:00:00Z", end: str = "2026-10-18T12:00:00Z") -> str:
    """One bounded availability read, addressed the way a resource command addresses it."""
    return f"gcal://freebusy/{start}/{end}"


async def _availability(connector: CalendarConnector, uri: str | None = None) -> dict[str, Any]:
    answer = await connector.freebusy(uri or freebusy_uri())
    fact: dict[str, Any] = json.loads(answer["text"])
    return fact


@pytest.mark.anyio
async def test_freebusy_reports_busy_windows_and_labels_the_free_time_inferred(
    tmp_path: Path,
) -> None:
    """Only busy windows are observed; the gaps between them are reported as inferred (#1001)."""
    north, upstream = North(), FakeCalendar()
    upstream.edit(
        "lecture",
        summary="Lecture",
        start={"dateTime": "2026-10-18T08:00:00Z"},
        end={"dateTime": "2026-10-18T09:30:00Z"},
    )
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        answer = await _availability(connector)
        assert answer["calendar_id"] == "primary"
        assert answer["busy"] == [
            {"start": "2026-10-18T08:00:00+00:00", "end": "2026-10-18T09:30:00+00:00"}
        ]
        assert answer["free"] == [
            {"start": "2026-10-18T00:00:00+00:00", "end": "2026-10-18T08:00:00+00:00"},
            {"start": "2026-10-18T09:30:00+00:00", "end": "2026-10-18T12:00:00+00:00"},
        ]
        assert answer["free_is_inferred"] is True
        assert answer["source"] == "google.freebusy"
        # The selected calendar is the only one asked about.
        assert ("POST", "/calendar/v3/freeBusy") in upstream.requests
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_freebusy_merges_overlaps_and_ignores_what_is_not_busy(tmp_path: Path) -> None:
    """Overlapping blocks are one busy window; a cancelled or transparent block is not busy."""
    north, upstream = North(), FakeCalendar()
    upstream.edit(
        "a",
        summary="A",
        start={"dateTime": "2026-10-18T08:00:00Z"},
        end={"dateTime": "2026-10-18T09:00:00Z"},
    )
    upstream.edit(
        "b",
        summary="B",
        start={"dateTime": "2026-10-18T08:30:00Z"},
        end={"dateTime": "2026-10-18T10:00:00Z"},
    )
    upstream.edit(
        "c",
        summary="C",
        transparency="transparent",
        start={"dateTime": "2026-10-18T10:00:00Z"},
        end={"dateTime": "2026-10-18T11:00:00Z"},
    )
    upstream.edit(
        "d",
        summary="D",
        status="cancelled",
        start={"dateTime": "2026-10-18T11:00:00Z"},
        end={"dateTime": "2026-10-18T12:00:00Z"},
    )
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        answer = await _availability(connector)
        assert answer["busy"] == [
            {"start": "2026-10-18T08:00:00+00:00", "end": "2026-10-18T10:00:00+00:00"}
        ]
        assert answer["free"] == [
            {"start": "2026-10-18T00:00:00+00:00", "end": "2026-10-18T08:00:00+00:00"},
            {"start": "2026-10-18T10:00:00+00:00", "end": "2026-10-18T12:00:00+00:00"},
        ]
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_freebusy_represents_an_all_day_block_and_a_dst_crossing_one(tmp_path: Path) -> None:
    """An all-day record is that day, and a block across a DST change lasts its real hours."""
    north, upstream = North(), FakeCalendar()
    upstream.edit(
        "holiday",
        summary="Holiday",
        start={"date": "2026-10-24"},
        end={"date": "2026-10-25"},
    )
    # Europe/Berlin leaves summer time at 03:00 CEST; wall clocks read 02:30 on both sides of it.
    upstream.edit(
        "class",
        summary="Class",
        start={"dateTime": "2026-10-25T02:30:00+02:00"},
        end={"dateTime": "2026-10-25T02:30:00+01:00"},
    )
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        answer = await _availability(
            connector,
            freebusy_uri("2026-10-25T00:00:00+02:00", "2026-10-25T06:00:00+01:00"),
        )
        # One requested range in local offsets is one UTC range: 22:00Z to 05:00Z.
        assert answer["range"] == {
            "start": "2026-10-24T22:00:00+00:00",
            "end": "2026-10-25T05:00:00+00:00",
        }
        assert answer["busy"] == [
            {"start": "2026-10-24T22:00:00+00:00", "end": "2026-10-25T00:00:00+00:00"},
            {"start": "2026-10-25T00:30:00+00:00", "end": "2026-10-25T01:30:00+00:00"},
        ]
        assert answer["free"] == [
            {"start": "2026-10-25T00:00:00+00:00", "end": "2026-10-25T00:30:00+00:00"},
            {"start": "2026-10-25T01:30:00+00:00", "end": "2026-10-25T05:00:00+00:00"},
        ]
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_freebusy_treats_an_error_entry_as_unknown_not_free(tmp_path: Path) -> None:
    """A calendar that reports an error has unknown availability: nothing is inferred free."""
    north, upstream = North(), FakeCalendar()
    upstream.freebusy_errors = [{"reason": "notFound"}]
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        with pytest.raises(ProviderError) as refused:
            await connector.freebusy(freebusy_uri())
        assert refused.value.status == 502
        assert "free/busy" in str(refused.value)
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_freebusy_refuses_an_answer_naming_another_calendar(tmp_path: Path) -> None:
    """Only the selected calendar may answer; a wider answer is refused, not narrowed."""
    north, upstream = North(), FakeCalendar()
    upstream.freebusy_extra = {"someone-else": {"busy": []}}
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        with pytest.raises(ProviderError) as refused:
            await connector.freebusy(freebusy_uri())
        assert refused.value.status == 502
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("2026-10-18T12:00:00Z", "2026-10-18T12:00:00Z"),
        ("2026-10-18T12:00:00Z", "2026-10-18T09:00:00Z"),
        ("2026-01-01T00:00:00Z", "2026-12-31T00:00:00Z"),
        ("2026-10-18T00:00:00", "2026-10-18T12:00:00"),
    ],
    ids=["empty", "inverted", "over-long", "no-offset"],
)
async def test_freebusy_refuses_an_unbounded_or_naive_window(
    tmp_path: Path, start: str, end: str
) -> None:
    """An unbounded, empty, inverted or offset-less range is refused before any request."""
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        with pytest.raises(ValueError, match="invalid availability window"):
            await connector.freebusy(freebusy_uri(start, end))
        assert not any(path.endswith("/freeBusy") for _, path in upstream.requests)
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_freebusy_does_not_read_a_refused_scope_as_an_empty_calendar(
    tmp_path: Path,
) -> None:
    """A revoked grant raises; it never returns an empty list that would look like free time."""
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream, tokens=RevokedTokens())
    try:
        with pytest.raises(AuthorizationError):
            await connector.freebusy(freebusy_uri())
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_refused_scope_rejects_a_move_without_writing(tmp_path: Path) -> None:
    """A revoked grant is an explained no-write outcome; no PATCH is ever sent."""
    north, upstream = North(), FakeCalendar()
    runtime, client, _ = build(tmp_path / "app.db", north, upstream, tokens=RevokedTokens())
    try:
        request = move_command("anything")
        await runtime._handle_command(request)
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "rejected"
        assert "authorization was refused" in outcome.payload["detail"]
        assert not any(method == "PATCH" for method, _ in upstream.requests)
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_refused_scope_rejects_an_add_without_creating_a_block(tmp_path: Path) -> None:
    """A revoked grant refuses the add with an explanation and creates nothing upstream."""
    north, upstream = North(), FakeCalendar()
    runtime, client, _ = build(tmp_path / "app.db", north, upstream, tokens=RevokedTokens())
    try:
        request = command()
        await runtime._handle_command(request)
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "rejected"
        assert "authorization was refused" in outcome.payload["detail"]
        assert upstream.inserts == []
    finally:
        runtime.close()
        await client.aclose()


class FlakyTokens:
    """A grant the provider stops accepting part-way through a command's requests."""

    def __init__(self, valid_calls: int) -> None:
        self.valid_calls = valid_calls
        self.calls = 0

    async def token(self, *, force: bool = False) -> str:
        self.calls += 1
        return FAKE_TOKEN if self.calls <= self.valid_calls else "offline-revoked-token"


@pytest.mark.anyio
async def test_a_refused_read_back_reports_the_lost_insert_as_unverified(tmp_path: Path) -> None:
    """The insert's response was lost and the grant then refused reads: say so, do not 401."""
    north, upstream = North(), FakeCalendar()
    runtime, client, _ = build(
        tmp_path / "app.db", north, upstream, tokens=FlakyTokens(valid_calls=1)
    )
    try:
        upstream.drop_insert_response = True
        request = command()
        await runtime._handle_command(request)
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "failed"
        assert "the created block could not be verified" in outcome.payload["detail"]
        assert len(upstream.inserts) == 1
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_a_refused_read_back_reports_the_lost_move_as_unverified(tmp_path: Path) -> None:
    """The PATCH's response was lost and the read-back is refused: an explained failure."""
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        identifier = await _add(upstream, runtime, connector)
    finally:
        runtime.close()
        await client.aclose()
    # The get and the PATCH still hold the grant; the read-back after the lost response does not.
    runtime, client, connector = build(
        tmp_path / "app.db", north, upstream, tokens=FlakyTokens(valid_calls=2)
    )
    try:
        upstream.drop_update_response = True
        request = move_command(identifier)
        await runtime._handle_command(request)
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "failed"
        assert "the move could not be verified" in outcome.payload["detail"]
        # The rejected read-back never turns into a second write.
        assert [method for method, _ in upstream.requests].count("PATCH") == 1
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_recovery_reports_an_interrupted_write_it_cannot_verify(tmp_path: Path) -> None:
    """A revoked grant at startup explains the interruption instead of aborting recovery."""
    north, upstream = North(), FakeCalendar()
    runtime, client, _ = build(tmp_path / "app.db", north, upstream)
    request = command()
    try:
        upstream.crash_after_insert = True
        with pytest.raises(asyncio.CancelledError):
            await runtime._handle_command(request)
        assert runtime.recorded_outcome(request.id) is None
    finally:
        runtime.close()
        await client.aclose()
    runtime, client, _ = build(tmp_path / "app.db", north, upstream, tokens=RevokedTokens())
    try:
        await runtime._recover()
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "failed"
        assert "could not be verified" in outcome.payload["detail"]
        assert len(upstream.inserts) == 1
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_recovery_reports_an_interrupted_move_it_cannot_verify(tmp_path: Path) -> None:
    """A revoked grant during move reconciliation is an outcome, not a bare exception."""
    north, upstream = North(), FakeCalendar()
    runtime, client, connector = build(tmp_path / "app.db", north, upstream)
    try:
        identifier = await _add(upstream, runtime, connector)
        request = move_command(identifier)
        upstream.crash_after_update = True
        with pytest.raises(asyncio.CancelledError):
            await runtime._handle_command(request)
        assert runtime.recorded_outcome(request.id) is None
    finally:
        runtime.close()
        await client.aclose()
    runtime, client, _ = build(tmp_path / "app.db", north, upstream, tokens=RevokedTokens())
    try:
        await runtime._recover()
        outcome = runtime.recorded_outcome(request.id)
        assert outcome is not None
        assert outcome.payload["status"] == "failed"
        assert "could not be verified" in outcome.payload["detail"]
    finally:
        runtime.close()
        await client.aclose()
