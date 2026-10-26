"""Real Core/Committer tests with a fake clock: budget, release, restart and owner routes."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ppma.api.app import create_app
from ppma.api.auth import DevTokenAuth
from ppma.api.interruptions import interruptions_router
from ppma.bootstrap.wiring import wire_core
from ppma.core.calibration import FixedCalibrator
from ppma.core.commit import Committer
from ppma.core.decisions import ActivationDecision, BasisRef, CommandDraft
from ppma.core.facade.commits import decision
from ppma.core.facade.interruptions import Interruptions
from ppma.core.interruptions import OwnerSetting
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.storage.adapters.sqlite import SqliteEventLedger, SqliteStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.ids import new_ulid
from tests.api import helpers
from tests.runtime.helpers import Built, build_runtime

SPACE = "me"


@dataclass
class Clock:
    """A test-owned UTC clock; no sleeps or live providers."""

    now: datetime = datetime(2026, 10, 22, 23, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


async def issue(
    built: Built,
    clock: Clock,
    count: int = 1,
    *,
    ask: bool = False,
    lifetime: timedelta = timedelta(days=3),
) -> None:
    """Issue real commands through the facade's Committer, with unique ids."""
    commit = built.core._commit
    drafts = tuple(
        CommandDraft(
            target="inbox",
            type="ui.ask" if ask else "ui.notify",
            args={"question": "Ready?", "options": ["Yes"]}
            if ask
            else {"title": "News", "body": "x"},
            confidence=1.0,
            calibrated=True,
            rationale="a change matters",
            expires_at=clock.now + lifetime,
        )
        for _ in range(count)
    )
    id_ = built.core._ids()
    await commit.apply(
        SPACE, command_builder(id_, drafts), trigger="test:news", confidences=[1.0] * count
    )


def command_builder(
    id_: str, drafts: tuple[CommandDraft, ...]
) -> Callable[[int], Awaitable[ActivationDecision]]:
    """A fresh-version builder used only to drive genuine command commits."""

    async def build(version: int) -> ActivationDecision:
        return decision(
            id_,
            rationale="news",
            basis=(BasisRef("test", "news"),),
            commands=drafts,
            expected_version=version,
        )

    return build


@pytest.mark.anyio
async def test_quiet_feed_releases_only_the_cap_after_restart(tmp_path: Path) -> None:
    clock = Clock()
    built = build_runtime(tmp_path, clock=clock)
    await built.core.pin_interruptions(SPACE, OwnerSetting(pinned_cap=2))
    await issue(built, clock, 5)
    held = await built.core.release_interruptions(SPACE)
    assert held["ready"] == []
    assert len(held["held"]) == 5
    assert len(await built.views.feed_items(SPACE, now=clock.now)) == 5
    assert (await built.core.interruption_budget(SPACE))["used"] == 0
    # Throw away all service-local state. Only persisted Core records and the clock survive.
    recovered = Interruptions(built.core._commit, built.core._zones, ids=built.core._ids)
    clock.now += timedelta(hours=8)
    first = await recovered.release(SPACE)
    assert len(first["ready"]) == 2
    assert len(first["held"]) == 3
    assert len((await recovered.release(SPACE))["ready"]) == 2
    assert (await recovered.get(SPACE))["used"] == 2
    clock.now += timedelta(days=1)
    second = await recovered.release(SPACE)
    assert len(set(second["ready"]) - set(first["ready"])) == 2
    assert len(second["held"]) == 1
    assert (await recovered.get(SPACE))["used"] == 2


@pytest.mark.anyio
async def test_expired_questions_and_notices_never_reserve_a_slot(tmp_path: Path) -> None:
    clock = Clock()
    built = build_runtime(tmp_path, clock=clock)
    await issue(built, clock, ask=True, lifetime=timedelta(hours=1))
    await issue(built, clock, lifetime=timedelta(hours=1))
    assert len((await built.core.release_interruptions(SPACE))["held"]) == 2
    clock.now += timedelta(hours=8)
    result = await built.core.release_interruptions(SPACE)
    assert result == {"ready": [], "held": {}, "items": [], "waiting": []}
    feed = await built.views.feed_items(SPACE, now=clock.now)
    assert next(item for item in feed if item["kind"] == "question")["status"] == "expired"
    assert (await built.core.interruption_budget(SPACE))["used"] == 0


@pytest.mark.anyio
async def test_competing_service_instances_cannot_double_take_the_last_slot(tmp_path: Path) -> None:
    clock = Clock(datetime(2026, 10, 22, 12, tzinfo=UTC))
    built = build_runtime(tmp_path, clock=clock)
    await built.core.pin_interruptions(SPACE, OwnerSetting(pinned_cap=1))
    await issue(built, clock, 3)
    peers = [
        Interruptions(built.core._commit, built.core._zones, ids=built.core._ids) for _ in range(4)
    ]
    results = await asyncio.gather(*(peer.release(SPACE) for peer in peers))
    assert len(set().union(*(set(r["ready"]) for r in results))) == 1
    assert (await built.core.interruption_budget(SPACE))["used"] == 1


@pytest.mark.anyio
async def test_pins_survive_app_detection_and_unpin_restores_detected_hours(tmp_path: Path) -> None:
    built = build_runtime(tmp_path)
    await built.core.pin_interruptions(
        SPACE, OwnerSetting(pinned_cap=1, pinned_quiet_hours={"start": "20:00", "end": "09:00"})
    )
    message = helpers.event(
        SPACE,
        "health.sleep_pattern",
        app="health",
        payload={"quiet_hours": {"start": "23:00", "end": "08:00"}},
    )
    await built.core.ingest(message)
    pinned = await built.core.interruption_budget(SPACE)
    assert pinned["quiet_hours"]["end"] == "09:00"
    assert pinned["cap"] == 1
    await built.core.pin_interruptions(SPACE, OwnerSetting())
    assert (await built.core.interruption_budget(SPACE))["quiet_hours"]["end"] == "08:00"


@pytest.mark.anyio
async def test_owner_routes_validate_and_do_not_count_reads(tmp_path: Path) -> None:
    clock = Clock(datetime(2026, 10, 22, 12, tzinfo=UTC))
    built = build_runtime(tmp_path, clock=clock)
    app = create_app(built.runtime, built.views, built.core, auth=DevTokenAuth())
    # Local routes are enabled by the normal bootstrap's local tap; attach it explicitly here.
    app.include_router(interruptions_router([]))
    response = await helpers.request(
        app,
        "PUT",
        "/_local/interruptions",
        headers=helpers.JSON_HEADERS,
        body=json.dumps({"pinned_cap": -1}).encode(),
    )
    assert response.status == 422
    await issue(built, clock, 2)
    for _ in range(2):
        response = await helpers.request(app, "GET", "/_local/interruptions")
        assert response.json()["used"] == 0
    response = await helpers.request(app, "POST", "/_local/interruptions/poll")
    assert all(item["interruption"] == "ready" for item in response.json())
    assert (await built.core.interruption_budget(SPACE))["used"] == 2


@pytest.mark.anyio
async def test_proposed_hours_need_owner_confirmation_and_create_no_memory(tmp_path: Path) -> None:
    from tests.api import system_helpers as v0
    from tests.api.test_timezone import _agent, _call

    async with v0.v0_backend(tmp_path, _agent()) as app:
        response = await _call(
            app, "POST", "/_local/requests", {"text": "Don't bother me before 8"}
        )
        assert response.status == 202
        proposed = response.json()["proposal"]
        assert proposed["pinned_quiet_hours"]["end"] == "08:00"
        current = (await _call(app, "GET", "/_local/interruptions")).json()
        assert current["quiet_source"] == "default"
        assert await v0.records(app, "surface/entries/", space=SPACE) == {}
        confirmed = await _call(app, "PUT", "/_local/interruptions", proposed)
        assert confirmed.json()["quiet_source"] == "pinned"
        assert confirmed.json()["quiet_hours"]["end"] == "08:00"


@pytest.mark.anyio
async def test_budget_routes_are_loopback_and_owner_only(monkeypatch: pytest.MonkeyPatch) -> None:
    from ppma.bootstrap import build

    token = "owner-test-" * 5
    monkeypatch.setenv("PPMA_OWNER_TOKEN", token)
    app = build("fake", auth="strict")
    for method, path in (("GET", "/_local/interruptions"), ("POST", "/_local/interruptions/poll")):
        denied = await helpers.request(app, method, path)
        assert denied.status == 401
        remote = await helpers.request(
            app,
            method,
            path,
            headers={"authorization": f"Bearer {token}"},
            client=("203.0.113.9", 1),
        )
        assert remote.status == 403


def stored_command(id_: str, at: datetime, *, expires_at: object) -> StateChange:
    """A command record as a historical writer may have left it (bypassing the Committer)."""
    return StateChange(
        key=f"commands/{id_}",
        value={
            "command_id": id_,
            "decision_id": f"decision-{id_}",
            "issued_at": at.isoformat(),
            "target": "inbox",
            "type": "ui.notify",
            "args": {"title": id_, "body": "x"},
            "expires_at": expires_at,
        },
    )


async def seed(built: Built, clock: Clock, changes: list[StateChange]) -> None:
    await built.state.commit(
        SPACE,
        changes,
        CommitProvenance(actor="test", trigger="legacy", decision_id=None, basis=(), at=clock.now),
    )


@pytest.mark.anyio
async def test_a_legacy_naive_or_bad_expiry_does_not_break_release(tmp_path: Path) -> None:
    # OpenCode F1: a stored command's naive or malformed expiry must not fail the poll.
    clock = Clock()
    built = build_runtime(tmp_path, clock=clock)
    await built.core.pin_interruptions(
        SPACE,
        OwnerSetting(pinned_cap=10, pinned_quiet_hours={"start": "00:00", "end": "00:00"}),
    )
    await seed(
        built,
        clock,
        [
            # A naive instant reads as UTC, as the Core writes them.
            stored_command(
                "naive", clock.now - timedelta(minutes=1), expires_at="2026-10-23T01:00:00"
            ),
            stored_command("bad", clock.now - timedelta(minutes=2), expires_at="not-an-instant"),
        ],
    )
    result = await built.core.release_interruptions(SPACE)
    assert set(result["ready"]) == {"naive", "bad"}
    assert (await built.core.interruption_budget(SPACE))["used"] == 2


@pytest.mark.anyio
async def test_history_outside_the_feed_window_takes_no_slot(tmp_path: Path) -> None:
    # OpenCode F3: only the ordinary window plus already-held items are candidates, so an
    # install's older commands neither take today's slots nor come back as news.
    clock = Clock(datetime(2026, 10, 22, 10, tzinfo=UTC))
    built = build_runtime(tmp_path, clock=clock)
    await built.core.pin_interruptions(
        SPACE,
        OwnerSetting(pinned_cap=10, pinned_quiet_hours={"start": "00:00", "end": "00:00"}),
    )
    ids = [f"old-{n:03d}" for n in range(205)]
    expires_at = (clock.now + timedelta(days=2)).isoformat()
    await seed(
        built,
        clock,
        [
            stored_command(id_, clock.now + timedelta(seconds=n), expires_at=expires_at)
            for n, id_ in enumerate(ids)
        ]
        # old-000 was held by an older release, so it stays a candidate outside the window.
        + [
            StateChange(
                key="interruptions/pending/old-000", value={"not_before": clock.now.isoformat()}
            )
        ],
    )
    result = await built.core.release_interruptions(SPACE)
    assert result["ready"] == ["old-000", *ids[5:14]]
    assert not {"old-001", "old-002", "old-003", "old-004"} & set(result["ready"])
    assert [item["id"] for item in result["items"]] == result["ready"]
    assert (await built.core.interruption_budget(SPACE))["used"] == 10


@pytest.mark.anyio
async def test_the_poll_keeps_a_held_question_in_view_across_quiet_hours_and_midnight(
    tmp_path: Path,
) -> None:
    # OpenCode F7: a pending question the budget holds must stay in the desktop's read, or the
    # watcher takes it for answered and closes its window (and drops *Ask me later*).
    clock = Clock(datetime(2026, 10, 22, 12, tzinfo=UTC))
    built = build_runtime(tmp_path, clock=clock)
    await built.core.pin_timezone(SPACE, "UTC")
    app = create_app(built.runtime, built.views, built.core, auth=DevTokenAuth())
    app.include_router(interruptions_router([]))
    await issue(built, clock, ask=True)

    async def poll() -> list[tuple[object, object, object]]:
        response = await helpers.request(app, "POST", "/_local/interruptions/poll")
        return [(item["kind"], item["status"], item["interruption"]) for item in response.json()]

    assert await poll() == [("question", "pending", "ready")]
    assert (await built.core.interruption_budget(SPACE))["used"] == 1
    clock.now += timedelta(hours=10)  # 22:00: quiet hours begin, the allowance is today's
    assert await poll() == [("question", "pending", "held")]
    assert (await built.core.interruption_budget(SPACE))["used"] == 1
    clock.now += timedelta(hours=10)  # 08:00 the next day: the allowance is yesterday's
    assert await poll() == [("question", "pending", "ready")]
    # The retry takes no new slot, and yesterday's allowance is not counted for today.
    assert (await built.core.interruption_budget(SPACE))["used"] == 0


@pytest.mark.anyio
async def test_prior_day_receipts_leave_the_store_once_their_command_leaves_the_window(
    tmp_path: Path,
) -> None:
    # OpenCode F10: a receipt no longer in the feed window can neither be retried nor replayed,
    # so release prunes it instead of rebuilding its command on every poll.
    clock = Clock(datetime(2026, 10, 22, 10, tzinfo=UTC))
    built = build_runtime(tmp_path, clock=clock)
    await built.core.pin_timezone(SPACE, "UTC")
    await built.core.pin_interruptions(
        SPACE,
        OwnerSetting(pinned_cap=10, pinned_quiet_hours={"start": "00:00", "end": "00:00"}),
    )
    ids = [f"old-{n:03d}" for n in range(205)]
    expires_at = (clock.now + timedelta(days=2)).isoformat()
    await seed(
        built,
        clock,
        [
            stored_command(id_, clock.now + timedelta(seconds=n), expires_at=expires_at)
            for n, id_ in enumerate(ids)
        ]
        + [
            # A reservation taken yesterday for a command that is now outside the window.
            StateChange(
                key="interruptions/reserved/old-000",
                value={
                    "day": "2026-10-21",
                    "reserved_at": (clock.now - timedelta(days=1)).isoformat(),
                },
            )
        ],
    )
    result = await built.core.release_interruptions(SPACE)
    assert result["ready"] == ids[5:15]
    assert await built.state.get(SPACE, "interruptions/reserved/old-000") is None
    # Today's receipts stay: a lost HTTP response is still retried within the day.
    assert await built.state.get(SPACE, f"interruptions/reserved/{ids[5]}") is not None


@pytest.mark.anyio
async def test_sqlite_reopen_and_independent_committers_preserve_the_daily_cap(
    tmp_path: Path,
) -> None:
    clock = Clock()
    database = tmp_path / "budget.db"
    ledger = SqliteEventLedger(database, clock=clock)
    state = SqliteStateStore(database, clock=clock)
    first = wire_core(
        Committer(ledger, state, clock=clock),
        state,
        ledger,
        FakeAgent(clock=clock),
        calibrator=FixedCalibrator(),
        clock=clock,
        ids=new_ulid,
    ).core
    await first.pin_interruptions(SPACE, OwnerSetting(pinned_cap=1))
    drafts = tuple(
        CommandDraft(
            target="inbox",
            type="ui.notify",
            args={"title": str(n), "body": "x"},
            confidence=1.0,
            calibrated=True,
            rationale="news",
            expires_at=clock.now + timedelta(days=2),
        )
        for n in range(3)
    )
    await first._commit.apply(
        SPACE,
        command_builder(first._ids(), drafts),
        trigger="test:durable-news",
        confidences=[1.0] * 3,
    )
    assert len((await first.release_interruptions(SPACE))["held"]) == 3
    await state.close()
    await ledger.close()

    clock.now += timedelta(hours=8)
    stores = [
        (SqliteEventLedger(database, clock=clock), SqliteStateStore(database, clock=clock))
        for _ in range(2)
    ]
    try:
        peers = [
            wire_core(
                Committer(log, store, clock=clock),
                store,
                log,
                FakeAgent(clock=clock),
                calibrator=FixedCalibrator(),
                clock=clock,
                ids=new_ulid,
            ).core
            for log, store in stores
        ]
        results = await asyncio.gather(*(core.release_interruptions(SPACE) for core in peers))
        assert len(set().union(*(set(result["ready"]) for result in results))) == 1
        assert (await peers[0].interruption_budget(SPACE))["used"] == 1
        assert len((await peers[1].release_interruptions(SPACE))["held"]) == 2
    finally:
        for log, store in stores:
            await log.close()
            await store.close()
