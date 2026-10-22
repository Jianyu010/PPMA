"""Availability transitions use the real Core/ledger and retain separate upstream evidence."""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ppma.core.liveness import STREAM_STATUS
from ppma.runtime.ingress.doorbell import IngestRejected
from ppma.runtime.observe.liveness import Liveness
from ppma.storage.ports.read import LedgerEntry
from ppma_contracts.envelope import Message, Source
from ppma_contracts.ingest import MessageBatch
from tests.runtime.helpers import build_runtime, event, issued_command


@pytest.mark.anyio
async def test_grace_recovery_and_upstream_degradation(tmp_path: Path) -> None:
    now = datetime(2026, 10, 17, tzinfo=UTC)
    built = build_runtime(tmp_path, clock=lambda: now)
    runtime = built.runtime
    await runtime.start()
    await runtime.liveness.stop()  # Drive the observer clock explicitly.
    observer = runtime.liveness
    try:
        runtime.delivery._streams[("me", "notes")] = 2
        await observer.poll()
        assert await runtime.settle(5)
        assert not built.agent.requests, "first connection is recorded without business inference"
        assert (await observer.snapshot("me", "notes"))["status"] == "connected"
        runtime.delivery._streams[("me", "notes")] = 1
        await observer.poll()
        del runtime.delivery._streams[("me", "notes")]
        await observer.poll()
        now += timedelta(seconds=29)
        await observer.poll()
        assert (
            len([e for e in await built.ledger.read("me") if e.message.type == STREAM_STATUS]) == 1
        )
        runtime.delivery._streams[("me", "notes")] = 1
        await observer.poll()
        del runtime.delivery._streams[("me", "notes")]
        await observer.poll()
        now += timedelta(seconds=31)
        await observer.poll()
        await observer.poll()
        assert (await observer.snapshot("me", "notes"))["status"] == "disconnected"
        runtime.delivery._streams[("me", "notes")] = 1
        await observer.poll()
        upstream = event(
            "me",
            "app.status",
            payload={
                "state": "degraded",
                "reason": "Upstream rate limited",
                "since": now.isoformat(),
            },
        )
        await runtime.doorbell.ingest("me", MessageBatch(messages=[upstream]), source_app="notes")
        card = await observer.snapshot("me", "notes")
        assert card["status"] == "disconnected"
        assert card["status_detail"] == "Upstream rate limited"
        transitions = [e for e in await built.ledger.read("me") if e.message.type == STREAM_STATUS]
        assert [e.message.payload["state"] for e in transitions] == ["ok", "disconnected", "ok"]
        # A new observer rebuilds the view from recorded facts without app probes.
        restored = Liveness(built.ledger, runtime.delivery, runtime.doorbell, lambda: now)
        assert await restored.snapshot("me", "notes") == card
        assert await runtime.settle(5)
        decisions = await built.state.list("me", prefix="decisions/")
        assert all(
            any(d.value.get("trigger") == e.message.id for d in decisions) for e in transitions
        )
    finally:
        await runtime.stop()


@pytest.mark.anyio
async def test_simultaneous_first_observations_keep_one_ledger_order(tmp_path: Path) -> None:
    """#1047: streams seen in one poll record their first status in a stable order.

    Without the sort, the ledger order follows the set's arbitrary iteration order, so the
    record and replay takes of the soak night disagreed about which stream came first.
    """
    built = build_runtime(tmp_path)
    runtime = built.runtime
    await runtime.start()
    await runtime.liveness.stop()  # Drive the observation explicitly.
    try:
        # Insert in an order that differs from the expected one: the ledger must not follow it.
        apps = ("workout", "mail", "diet", "calendar")
        for app in apps:
            runtime.delivery._streams[("me", app)] = 1
        await runtime.liveness.poll()
        transitions = [
            entry for entry in await built.ledger.read("me") if entry.message.type == STREAM_STATUS
        ]
        assert [entry.message.payload["app"] for entry in transitions] == sorted(apps)
        assert [entry.message.payload["initial"] for entry in transitions] == [True] * len(apps)
    finally:
        await runtime.stop()


@pytest.mark.anyio
async def test_status_cannot_forge_another_app_or_transport(tmp_path: Path) -> None:
    built = build_runtime(tmp_path)
    payload = {"state": "ok", "reason": "Recovered", "since": datetime.now(UTC).isoformat()}
    messages = [
        event("me", "app.status", app="calendar", payload=payload),
        event("me", STREAM_STATUS, payload={**payload, "app": "notes"}),
        event("me", STREAM_STATUS, app="ppma", payload={**payload, "app": "notes"}),
        event("me", "app.status", payload={**payload, "since": "2026-10-17T00:00:00"}),
    ]
    for message in messages:
        with pytest.raises(IngestRejected):
            await built.runtime.doorbell.ingest(
                "me",
                MessageBatch(messages=[message]),
                source_app="notes",
            )
    assert await built.ledger.head("me") == 0


@pytest.mark.anyio
async def test_restart_recovers_owed_transport_observation(tmp_path: Path) -> None:
    built = build_runtime(tmp_path)
    message = event(
        "me",
        STREAM_STATUS,
        app="ppma",
        payload={
            "app": "notes",
            "state": "disconnected",
            "reason": "Stream lost",
            "since": datetime.now(UTC).isoformat(),
        },
    )
    await built.core.ingest(message)
    assert [entry.message.id for entry in await built.core.unhandled("me")] == [message.id]


@pytest.mark.anyio
async def test_snapshot_does_not_wait_for_record_and_polls_do_not_duplicate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = build_runtime(tmp_path)
    observer = built.runtime.liveness
    entered, release = asyncio.Event(), asyncio.Event()
    record = built.runtime.doorbell.record

    async def slow_record(space: str, message: Message) -> bool:
        entered.set()
        await release.wait()
        return await record(space, message)

    monkeypatch.setattr(built.runtime.doorbell, "record", slow_record)
    built.runtime.delivery._streams[("me", "notes")] = 1
    first = asyncio.create_task(observer.poll())
    second = None
    try:
        await asyncio.wait_for(entered.wait(), 1)
        second = asyncio.create_task(observer.poll())
        card = await asyncio.wait_for(observer.snapshot("me", "notes"), 0.2)
        assert card["status"] == "disconnected"
    finally:
        release.set()
        await first
        if second is not None:
            await second
    transitions = [e for e in await built.ledger.read("me") if e.message.type == STREAM_STATUS]
    assert len(transitions) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("permanent", [False, True])
async def test_settle_retries_availability_failure_without_false_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, permanent: bool
) -> None:
    built = build_runtime(tmp_path)
    calls = 0

    async def flaky_poll() -> None:
        nonlocal calls
        calls += 1
        if permanent or calls == 1:
            raise OSError("temporary ledger failure")

    monkeypatch.setattr(built.runtime.liveness, "poll", flaky_poll)
    assert await built.runtime.settle(0.1 if permanent else 1) is not permanent
    assert calls > 1


@pytest.mark.anyio
async def test_last_seen_at_is_the_last_observation_not_the_connect_instant(tmp_path: Path) -> None:
    now = datetime(2026, 10, 17, tzinfo=UTC)
    built = build_runtime(tmp_path, clock=lambda: now)
    observer = built.runtime.liveness
    built.runtime.delivery._streams[("me", "notes")] = 1
    await observer.poll()
    connected = now
    assert (await observer.snapshot("me", "notes"))["last_seen_at"] == connected
    # A stream that stays up records no further transition, but the Apps page still needs to
    # know PPMA is hearing from it: the field is freshness, not "since".
    now += timedelta(hours=3)
    await observer.poll()
    card = await observer.snapshot("me", "notes")
    assert card["status"] == "connected"
    assert card["last_seen_at"] == now > connected


@pytest.mark.anyio
async def test_snapshot_reports_each_directions_latest_traffic(tmp_path: Path) -> None:
    """The card also says when PPMA last heard from an app and last told it to act (#1137).

    The home orbit's moving dots follow real traffic, so the availability overlay carries the
    newest event received from the app and the newest command issued to it — read from the
    ledger, so a restarted observer rebuilds them, and absent for an app never heard from.
    """
    now = datetime(2026, 10, 22, tzinfo=UTC)
    built = build_runtime(tmp_path, clock=lambda: now)
    observer = built.runtime.liveness
    received = (await built.ledger.append("me", event("me", "notes.page_saved"))).entry
    now += timedelta(seconds=30)
    commanded = (
        await built.ledger.append("me", issued_command("me", "notes.open_page", "notes"))
    ).entry
    card = await observer.snapshot("me", "notes")
    assert card["last_event_at"] == received.recorded_at
    assert card["last_command_at"] == commanded.recorded_at
    # The snapshot says the stamps are the ledger's truth, so null below means "no traffic",
    # not "unknown" — the orbit needs the difference to seed a quiet app's baseline (F3).
    assert card["traffic_known"] is True
    # An app the space never heard from has neither stamp.
    stranger = await observer.snapshot("me", "calendar")
    assert stranger["last_event_at"] is None
    assert stranger["last_command_at"] is None
    assert stranger["traffic_known"] is True
    # Newer traffic moves the stamp, and a restarted observer rebuilds the same answer.
    now += timedelta(seconds=30)
    again = (await built.ledger.append("me", event("me", "notes.page_saved"))).entry
    assert (await observer.snapshot("me", "notes"))["last_event_at"] == again.recorded_at
    # A command another source recorded is not PPMA issuing one: the outbound stamp stands (F6).
    foreign = issued_command("me", "notes.open_page", "notes").model_copy(
        update={"source": Source(app="notes", app_version="0.0.0")}
    )
    await built.ledger.append("me", foreign)
    assert (await observer.snapshot("me", "notes"))["last_command_at"] == commanded.recorded_at
    restored = Liveness(built.ledger, built.runtime.delivery, built.runtime.doorbell, lambda: now)
    assert await restored.snapshot("me", "notes") == await observer.snapshot("me", "notes")


@pytest.mark.anyio
async def test_settle_reports_unsettled_when_observation_hangs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = build_runtime(tmp_path)
    hanging = asyncio.Event()

    async def hanging_poll() -> None:
        await hanging.wait()

    monkeypatch.setattr(built.runtime.liveness, "poll", hanging_poll)
    # ``timeout`` bounds the barrier: a stalled ledger append must not hold the caller past it.
    assert await asyncio.wait_for(built.runtime.settle(0.2), 5) is False


@pytest.mark.anyio
async def test_record_failure_does_not_duplicate_the_transition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = build_runtime(tmp_path)
    observer = built.runtime.liveness
    record = built.runtime.doorbell.record
    failed = False

    async def record_then_fail(space: str, message: Message) -> bool:
        nonlocal failed
        recorded = await record(space, message)
        if not failed:
            failed = True
            raise OSError("routing failed after the append")
        return recorded

    monkeypatch.setattr(built.runtime.doorbell, "record", record_then_fail)
    built.runtime.delivery._streams[("me", "notes")] = 1
    with pytest.raises(OSError, match="routing failed after the append"):
        await observer.poll()
    # What ``_run`` does next: the ledger already holds the transition, so a second poll must
    # not append the same one again under a fresh id.
    await observer.poll()
    transitions = [e for e in await built.ledger.read("me") if e.message.type == STREAM_STATUS]
    assert len(transitions) == 1


@pytest.mark.anyio
async def test_failed_reconcile_read_does_not_duplicate_the_transition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = build_runtime(tmp_path)
    observer = built.runtime.liveness
    record = built.runtime.doorbell.record
    read = built.ledger.read
    failing = False

    async def record_then_break_the_read(space: str, message: Message) -> bool:
        nonlocal failing
        recorded = await record(space, message)
        failing = True  # The reconcile read after this append is the one that fails.
        return recorded

    async def read_once_then_recover(
        space: str, *, after: int = 0, limit: int = 100
    ) -> Sequence[LedgerEntry]:
        nonlocal failing
        if failing:
            failing = False
            raise OSError("ledger read failed after the append")
        return await read(space, after=after, limit=limit)

    monkeypatch.setattr(built.runtime.doorbell, "record", record_then_break_the_read)
    monkeypatch.setattr(built.ledger, "read", read_once_then_recover)
    built.runtime.delivery._streams[("me", "notes")] = 1
    await observer.poll()  # The transition is recorded; only the reconcile read fails.
    await observer.poll()  # Reads the space back before composing anything.
    transitions = [e for e in await built.ledger.read("me") if e.message.type == STREAM_STATUS]
    assert len(transitions) == 1
