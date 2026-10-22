"""A clearance-refused app event can be read again without doorbell redelivery (#560)."""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import pytest

from ppma.bootstrap.wiring import wire_core
from ppma.core.calibration import FixedCalibrator
from ppma.core.commit import Committer
from ppma.core.triggers import BACKGROUND, EventTrigger
from ppma.hyper_agent.adapters.agents.fake import FakeAgent, default_answer
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.ports.ask import AskAnswer, AskRequest
from ppma.hyper_agent.ports.errors import NotClearedError, PermanentInferenceError
from ppma.hyper_agent.ports.trust import EngineTrust, TrustLevel
from ppma.missions.sandbox import Sandbox
from ppma.runtime.lanes import LaneItem
from ppma.runtime.service import Runtime
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import MessageBatch
from tests.runtime import helpers


async def _refused(built: helpers.Built, event_id: str) -> dict[str, Any]:
    with anyio.fail_after(5):
        while True:
            marker = await built.state.get("s1", f"refusals/{event_id}")
            if marker is not None:
                return dict(marker.value)
            await anyio.sleep(0.01)


async def _done(built: helpers.Built, event_id: str) -> dict[str, Any]:
    with anyio.fail_after(5):
        while True:
            marker = await built.state.get("s1", f"refusals/{event_id}")
            if marker is not None and marker.value.get("status") == "done":
                return dict(marker.value)
            await anyio.sleep(0.01)


def _agent() -> FakeAgent:
    return helpers.fake_agent(
        {
            "ingest.gate": [
                NotClearedError(
                    "not cleared for health",
                    engine="fake",
                    level="cloud",
                    missing=frozenset({"health"}),
                ),
                default_answer,
            ]
        }
    )


@pytest.mark.anyio
async def test_reread_kept_event_once_with_provenance(tmp_path: Path) -> None:
    built = helpers.build_runtime(tmp_path, agent=_agent())
    await built.runtime.start()
    try:
        message = helpers.event("s1", "notes.page_saved", payload={"title": "Planning"})
        await built.runtime.doorbell.ingest("s1", MessageBatch(messages=[message]))
        refused = await _refused(built, message.id)
        assert refused["status"] == "refused"
        assert refused["engine"] == "fake"
        assert refused["missing"] == ["health"]
        assert await built.runtime.reread_available("s1") == 1

        assert await built.runtime.reread_refused("s1") == 1
        assert await built.runtime.reread_refused("s1") == 0
        done = await _done(built, message.id)
        assert await built.runtime.reread_available("s1") == 0
        assert done["original_failure_id"] == refused["original_failure_id"]

        decisions = await built.state.list("s1", prefix="decisions/")
        reread = [r for r in decisions if r.value.get("trigger") == f"reread:{message.id}"]
        assert len(reread) == 1
        assert {"kind": "reread", "ref": refused["original_failure_id"], "note": None} in (
            reread[0].value["basis"]
        )
        assert (
            sum(
                1
                for entry in await built.ledger.read("s1", limit=100)
                if entry.message.id == message.id
            )
            == 1
        )
        progress = await built.state.get("s1", f"ingest/{message.id}")
        assert progress is not None
        assert progress.value["ingestion"]["status"] == "committed"
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_queued_reread_survives_restart_before_handoff(tmp_path: Path) -> None:
    built = helpers.build_runtime(tmp_path, agent=_agent())
    await built.runtime.start()
    message = helpers.event("s1", "notes.page_saved", payload={"title": "Planning"})
    try:
        await built.runtime.doorbell.ingest("s1", MessageBatch(messages=[message]))
        await _refused(built, message.id)
        assert await built.core.claim_refusals("s1") == [message.id]
        assert await built.core.claim_refusals("s1") == []
        assert await built.core.queued_refusals("s1") == [message.id]
    finally:
        await built.runtime.stop()

    # The server stopped after the durable claim but before submitting the lane item.
    resumed = Runtime(
        built.core,
        built.router,
        built.ledger,
        built.runtime._harness,
        Sandbox(tmp_path),
        state=built.state,
    )
    await resumed.start()
    try:
        assert (await _done(built, message.id))["status"] == "done"
        assert await built.core.queued_refusals("s1") == []
    finally:
        await resumed.stop()


@pytest.mark.anyio
async def test_other_permanent_failures_never_offer_reread(tmp_path: Path) -> None:
    agent = helpers.fake_agent({"ingest.gate": PermanentInferenceError("bad output")})
    built = helpers.build_runtime(tmp_path, agent=agent)
    await built.runtime.start()
    try:
        message = helpers.event("s1", "notes.page_saved", payload={"title": "Planning"})
        await built.runtime.doorbell.ingest("s1", MessageBatch(messages=[message]))
        with anyio.fail_after(5):
            while await built.state.get("s1", f"ingest/{message.id}") is None:
                await asyncio.sleep(0.01)
        assert await built.runtime.reread_available("s1") == 0
        assert await built.runtime.reread_refused("s1") == 0
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_uncaught_reread_failure_retires_claim_in_same_decision(tmp_path: Path) -> None:
    """A failed lane handoff cannot leave an endless restart/re-read loop (#560)."""
    built = helpers.build_runtime(tmp_path, agent=_agent())
    await built.runtime.start()
    try:
        message = helpers.event("s1", "notes.page_saved", payload={"title": "Planning"})
        await built.runtime.doorbell.ingest("s1", MessageBatch(messages=[message]))
        refused = await _refused(built, message.id)
        assert await built.core.claim_refusals("s1") == [message.id]
        entry = await built.ledger.get("s1", message.id)
        assert entry is not None
        await built.runtime._record_failure(
            LaneItem(trigger=EventTrigger("s1", entry.seq, message, reread=True)),
            PermanentInferenceError("unexpected permanent failure outside Ingestor"),
            transient=False,
        )
        marker = await _done(built, message.id)
        assert marker["status"] == "done"
        assert marker["original_failure_id"] == refused["original_failure_id"]
        assert await built.core.queued_refusals("s1") == []
        assert await built.core.claim_refusals("s1") == []
        decided = await built.state.list("s1", prefix="decisions/")
        failed = [x for x in decided if x.value.get("trigger") == f"reread:{message.id}"]
        assert len(failed) == 1
        assert {"kind": "reread", "ref": refused["original_failure_id"], "note": None} in (
            failed[0].value["basis"]
        )
    finally:
        await built.runtime.stop()


class _SwitchAgent:
    """Hot-swap ClearedAgent after owner approval without bypassing its actual trust check."""

    def __init__(self, inner: FakeAgent) -> None:
        self.name = "trust-switch"
        self.inner = inner
        self._current = ClearedAgent(inner, EngineTrust.of(TrustLevel.CLOUD))

    async def ask(self, request: AskRequest) -> AskAnswer:
        return await self._current.ask(request)

    def approve(self) -> None:
        self._current = ClearedAgent(
            self.inner,
            EngineTrust.of(TrustLevel.CLOUD, ("health", "financial", "personal")),
        )


def _switch_built(root: Path) -> tuple[helpers.Built, _SwitchAgent]:
    """A Runtime whose agent refuses uncleared labels, then can be cleared by the owner."""
    ledger = InMemoryEventLedger()
    state = InMemoryStateStore()
    committer = Committer(ledger, state)
    inner = helpers.fake_agent()
    switched = _SwitchAgent(inner)
    wired = wire_core(
        committer,
        state,
        ledger,
        switched,
        calibrator=FixedCalibrator(),
        clock=helpers.utcnow,
        ids=new_ulid,
    )
    runtime = Runtime(wired.core, wired.router, ledger, wired.harness, Sandbox(root), state=state)
    return (
        helpers.Built(runtime, wired.core, ledger, state, wired.views, inner, wired.router),
        switched,
    )


async def _refuse_many(built: helpers.Built, count: int) -> None:
    """Ingest ``count`` app events and wait until every one is refused and eligible."""
    messages = [
        helpers.event("s1", "notes.page_saved", payload={"title": f"note {index}"})
        for index in range(count)
    ]
    await built.runtime.doorbell.ingest("s1", MessageBatch(messages=messages))
    with anyio.fail_after(10):
        while await built.runtime.reread_available("s1") < count:
            await anyio.sleep(0.01)


@pytest.mark.anyio
async def test_one_read_again_queues_every_refusal_so_a_second_call_queues_none(
    tmp_path: Path,
) -> None:
    """#902: the card's count and the queued count agree; a pending re-read is not re-queued."""
    built, switched = _switch_built(tmp_path)
    await built.runtime.start()
    try:
        await _refuse_many(built, 30)
        switched.approve()
        assert await built.runtime.reread_refused("s1") == 30
        assert await built.runtime.reread_refused("s1") == 0
        with anyio.fail_after(10):
            while await built.runtime.reread_available("s1") != 0:
                await anyio.sleep(0.01)
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_missed_count_excludes_events_already_queued_for_reread(tmp_path: Path) -> None:
    """#902: once claimed, an event is pending, not missed, until its re-read finishes."""
    built, _ = _switch_built(tmp_path)
    await built.runtime.start()
    try:
        await _refuse_many(built, 30)
        claimed = await built.core.claim_refusals("s1", limit=None)
        assert len(claimed) == 30
        assert await built.runtime.reread_available("s1") == 0
        assert await built.runtime.reread_pending("s1") == 30
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_real_clearance_guard_refuses_unsent_then_allows_reread(tmp_path: Path) -> None:
    ledger = InMemoryEventLedger()
    state = InMemoryStateStore()
    committer = Committer(ledger, state)
    inner = helpers.fake_agent()
    switched = _SwitchAgent(inner)
    wired = wire_core(
        committer,
        state,
        ledger,
        switched,
        calibrator=FixedCalibrator(),
        clock=helpers.utcnow,
        ids=new_ulid,
    )
    runtime = Runtime(
        wired.core, wired.router, ledger, wired.harness, Sandbox(tmp_path), state=state
    )
    built = helpers.Built(runtime, wired.core, ledger, state, wired.views, inner, wired.router)
    await runtime.start()
    try:
        message = helpers.event("s1", "notes.page_saved", payload={"title": "Planning"})
        await runtime.doorbell.ingest("s1", MessageBatch(messages=[message]))
        refused = await _refused(built, message.id)
        assert refused["missing"]
        assert inner.requests == [], "uncleared agent must refuse before egress"
        switched.approve()
        assert await runtime.reread_refused("s1") == 1
        assert (await _done(built, message.id))["status"] == "done"
        assert inner.requests, "the cleared agent must receive the reread"
    finally:
        await runtime.stop()


@pytest.mark.anyio
async def test_transient_reread_lane_failure_can_be_reoffered_without_restart(
    tmp_path: Path,
) -> None:
    """A temporary failure returns to owner-actionable state without a server restart (#560)."""
    built = helpers.build_runtime(tmp_path, agent=_agent())
    await built.runtime.start()
    message = helpers.event("s1", "notes.page_saved", payload={"title": "Planning"})
    try:
        await built.runtime.doorbell.ingest("s1", MessageBatch(messages=[message]))
        refused = await _refused(built, message.id)
        assert await built.core.claim_refusals("s1") == [message.id]
        entry = await built.ledger.get("s1", message.id)
        assert entry is not None
        await built.runtime._record_failure(
            LaneItem(trigger=EventTrigger("s1", entry.seq, message, reread=True)),
            TimeoutError("temporary outage"),
            transient=True,
        )
        marker = await built.state.get("s1", f"refusals/{message.id}")
        assert marker is not None
        assert marker.value["status"] == "refused"
        assert marker.value["original_failure_id"] == refused["original_failure_id"]
        assert await built.core.queued_refusals("s1") == []
        assert await built.runtime.reread_available("s1") == 1
        assert await built.runtime.reread_refused("s1") == 1
        done = await _done(built, message.id)
        assert done["original_failure_id"] == refused["original_failure_id"]
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_renewed_refusal_extends_window_but_keeps_original_failure(tmp_path: Path) -> None:
    """Re-refusal updates eligibility time without rewriting its first failure (#560 F3)."""
    now = [datetime(2026, 10, 1, tzinfo=UTC)]

    def clock() -> datetime:
        return now[0]

    refusals = [
        NotClearedError(
            "health not cleared",
            engine="fake",
            level="cloud",
            missing=frozenset({"health"}),
        )
        for _ in range(2)
    ]
    agent = helpers.fake_agent({"ingest.gate": refusals}, clock=clock)
    built = helpers.build_runtime(tmp_path, agent=agent, clock=clock)
    await built.runtime.start()
    try:
        message = helpers.event("s1", "notes.page_saved", payload={"title": "Planning"})
        await built.runtime.doorbell.ingest("s1", MessageBatch(messages=[message]))
        first = await _refused(built, message.id)
        assert first["at"] == now[0].isoformat()
        now[0] += timedelta(days=6, hours=23)
        assert await built.runtime.reread_refused("s1") == 1
        with anyio.fail_after(5):
            while True:
                rerefused = await built.state.get("s1", f"refusals/{message.id}")
                if (
                    rerefused is not None
                    and rerefused.value.get("status") == "refused"
                    and rerefused.value.get("latest_failure_id") != first["latest_failure_id"]
                ):
                    break
                await anyio.sleep(0.01)
        assert rerefused is not None
        assert rerefused.value["at"] == now[0].isoformat()
        assert rerefused.value["original_failure_id"] == first["original_failure_id"]
        assert await built.runtime.reread_available("s1") == 1
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_missing_original_event_is_retired_before_a_replay_claim(tmp_path: Path) -> None:
    """Ledger eviction cannot produce an unfinishable queued marker (#560 F5)."""
    built = helpers.build_runtime(tmp_path, agent=_agent())
    await built.runtime.start()
    try:
        message = helpers.event("s1", "notes.page_saved", payload={"title": "Planning"})
        await built.runtime.doorbell.ingest("s1", MessageBatch(messages=[message]))
        refused = await _refused(built, message.id)
        assert refused["status"] == "refused"
        # Simulate the ledger's retention/eviction deleting the original lookup.
        built.ledger._by_id["s1"].pop(message.id)
        assert await built.ledger.get("s1", message.id) is None
        assert await built.runtime.reread_refused("s1") == 0
        record = await built.state.get("s1", f"refusals/{message.id}")
        assert record is not None
        assert record.value["status"] == "gone"
        assert await built.core.queued_refusals("s1") == []
        assert await built.runtime.reread_available("s1") == 0
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_claim_the_drain_cannot_find_is_released_not_left_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#902 review F1: a claim whose event the drain cannot read never stays pending forever."""
    built = helpers.build_runtime(tmp_path, agent=_agent())
    await built.runtime.start()
    try:
        message = helpers.event("s1", "notes.page_saved", payload={"title": "Planning"})
        await built.runtime.doorbell.ingest("s1", MessageBatch(messages=[message]))
        await _refused(built, message.id)
        assert await built.core.claim_refusals("s1", limit=None) == [message.id]

        async def vanished(space: str, event_id: str) -> None:
            return None

        monkeypatch.setattr(built.runtime._ledger, "get", vanished)
        await built.runtime._drain_rereads("s1", [message.id])
        assert await built.runtime.reread_pending("s1") == 0
        marker = await built.state.get("s1", f"refusals/{message.id}")
        assert marker is not None
        assert marker.value["status"] == "gone"
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_failed_drain_hands_its_claims_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#902 review F1: an exception in the drain releases the claims it had not finished."""
    built = helpers.build_runtime(tmp_path, agent=_agent())
    await built.runtime.start()
    try:
        message = helpers.event("s1", "notes.page_saved", payload={"title": "Planning"})
        await built.runtime.doorbell.ingest("s1", MessageBatch(messages=[message]))
        await _refused(built, message.id)
        assert await built.core.claim_refusals("s1", limit=None) == [message.id]

        def broken(item: LaneItem) -> None:
            raise RuntimeError("lane refused the item")

        monkeypatch.setattr(built.runtime._lanes[BACKGROUND.name], "submit", broken)
        await built.runtime._drain_rereads("s1", [message.id])
        assert await built.runtime.reread_pending("s1") == 0
        assert await built.runtime.reread_available("s1") == 1
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_failed_drain_never_hands_back_a_re_read_already_in_flight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#902 review F3: only claims the drain had not handed to the lane are released."""
    built = helpers.build_runtime(
        tmp_path,
        agent=helpers.fake_agent(
            {
                "ingest.gate": [
                    *[
                        NotClearedError(
                            "not cleared for health",
                            engine="fake",
                            level="cloud",
                            missing=frozenset({"health"}),
                        )
                    ]
                    * 2,
                    default_answer,
                ]
            }
        ),
    )
    await built.runtime.start()
    try:
        first = helpers.event("s1", "notes.page_saved", payload={"title": "One"})
        second = helpers.event("s1", "notes.page_saved", payload={"title": "Two"})
        await built.runtime.doorbell.ingest("s1", MessageBatch(messages=[first]))
        await _refused(built, first.id)
        await built.runtime.doorbell.ingest("s1", MessageBatch(messages=[second]))
        await _refused(built, second.id)
        claimed = await built.core.claim_refusals("s1", limit=None)
        assert set(claimed) == {first.id, second.id}

        lane = built.runtime._lanes[BACKGROUND.name]
        real = lane.submit

        def once(item: LaneItem) -> Any:
            if item.trigger.message.id == claimed[1]:  # type: ignore[union-attr]  # an EventTrigger
                raise RuntimeError("lane refused the item")
            return real(item)

        monkeypatch.setattr(lane, "submit", once)
        await built.runtime._drain_rereads("s1", claimed)
        # The one handed on is read (done); only the one never handed on is offered again.
        assert (await _done(built, claimed[0]))["status"] == "done"
        marker = await built.state.get("s1", f"refusals/{claimed[1]}")
        assert marker is not None
        assert marker.value["status"] == "refused"
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_parked_wave_hands_the_rest_back_instead_of_stalling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#902 review F4: a re-read parked on a down engine never holds later waves as pending."""
    from ppma.runtime import service

    monkeypatch.setattr(service, "REREAD_BATCH", 1)
    monkeypatch.setattr(service, "REREAD_WAVE_TIMEOUT", 0.05)
    built = helpers.build_runtime(
        tmp_path,
        agent=helpers.fake_agent(
            {
                "ingest.gate": [
                    *[
                        NotClearedError(
                            "not cleared for health",
                            engine="fake",
                            level="cloud",
                            missing=frozenset({"health"}),
                        )
                    ]
                    * 2,
                    default_answer,
                ]
            }
        ),
    )
    await built.runtime.start()
    try:
        first = helpers.event("s1", "notes.page_saved", payload={"title": "One"})
        second = helpers.event("s1", "notes.page_saved", payload={"title": "Two"})
        await built.runtime.doorbell.ingest("s1", MessageBatch(messages=[first]))
        await _refused(built, first.id)
        await built.runtime.doorbell.ingest("s1", MessageBatch(messages=[second]))
        await _refused(built, second.id)
        claimed = await built.core.claim_refusals("s1", limit=None)
        before = await built.state.get("s1", f"refusals/{claimed[1]}")
        assert before is not None

        lane = built.runtime._lanes[BACKGROUND.name]
        parked: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        monkeypatch.setattr(lane, "submit", lambda item: parked)  # the engine never comes back

        with anyio.fail_after(5):
            await built.runtime._drain_rereads("s1", claimed)
        # The parked one stays owed (it settles itself when it runs); the rest is offered again.
        assert await built.core.queued_refusals("s1") == [claimed[0]]
        after = await built.state.get("s1", f"refusals/{claimed[1]}")
        assert after is not None
        assert after.value["status"] == "refused"
        # F5: a release keeps the original refusal time, so the seven-day window never extends.
        assert after.value["at"] == before.value["at"]
        parked.cancel()
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_slow_wave_that_keeps_finishing_is_not_parked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#902 review F6: a wave longer than the window is waited for while items keep finishing."""
    from ppma.runtime import service

    monkeypatch.setattr(service, "REREAD_BATCH", 3)
    monkeypatch.setattr(service, "REREAD_WAVE_TIMEOUT", 0.1)
    built = helpers.build_runtime(
        tmp_path,
        agent=helpers.fake_agent(
            {
                "ingest.gate": [
                    *[
                        NotClearedError(
                            "not cleared for health",
                            engine="fake",
                            level="cloud",
                            missing=frozenset({"health"}),
                        )
                    ]
                    * 4,
                    default_answer,
                ]
            }
        ),
    )
    await built.runtime.start()
    try:
        events = [
            helpers.event("s1", "notes.page_saved", payload={"title": str(n)}) for n in range(4)
        ]
        for message in events:
            await built.runtime.doorbell.ingest("s1", MessageBatch(messages=[message]))
            await _refused(built, message.id)
        claimed = await built.core.claim_refusals("s1", limit=None)
        assert len(claimed) == 4

        loop = asyncio.get_running_loop()
        submitted: list[str] = []

        def slow(item: LaneItem) -> asyncio.Future[Any]:
            # Each re-read finishes 0.07 s after the previous one: a wave of three takes 0.21 s,
            # twice the window, yet every window sees progress.
            submitted.append(item.trigger.message.id)  # type: ignore[union-attr]  # EventTrigger
            future: asyncio.Future[Any] = loop.create_future()
            loop.call_later(0.07 * (len(submitted) % 3 or 3), future.set_result, None)
            return future

        monkeypatch.setattr(built.runtime._lanes[BACKGROUND.name], "submit", slow)
        with anyio.fail_after(5):
            await built.runtime._drain_rereads("s1", claimed)
        # Every claim was handed on and none was given back as missed.
        assert submitted == claimed
        assert await built.runtime.reread_available("s1") == 0
    finally:
        await built.runtime.stop()


async def _behind_live_work(
    built: helpers.Built,
    monkeypatch: pytest.MonkeyPatch,
    delays: list[float | None],
    *,
    queued: Sequence[bool] = (),
    live_work: bool = True,
) -> tuple[list[str], list[str]]:
    """Drain two claimed re-reads while live app events keep being handled on the same lane.

    One event is claimed per entry of ``delays``. Re-read ``n`` finishes ``delays[n]`` seconds
    after it is handed on (``None``: never); with ``queued[n]`` it waits in the lane's queue until
    then, else a worker holds it. Without ``live_work`` the lane handles nothing else. Returns the
    claims and the re-reads handed on.
    """
    events = [
        helpers.event("s1", "notes.page_saved", payload={"title": str(n)})
        for n in range(len(delays))
    ]
    for message in events:
        await built.runtime.doorbell.ingest("s1", MessageBatch(messages=[message]))
        await _refused(built, message.id)
    claimed = await built.core.claim_refusals("s1", limit=None)
    assert len(claimed) == len(delays)

    lane = built.runtime._lanes[BACKGROUND.name]
    loop = asyncio.get_running_loop()
    submitted: list[str] = []
    rereads: dict[asyncio.Future[Any], int] = {}
    live = lane.submit
    in_queue = lane.queued

    def behind(item: LaneItem) -> asyncio.Future[Any]:
        # Live work's own follow-ups take the lane as usual.
        if not (isinstance(item.trigger, EventTrigger) and item.trigger.reread):
            return live(item)
        submitted.append(item.trigger.message.id)
        future: asyncio.Future[Any] = loop.create_future()
        rereads[future] = len(submitted) - 1
        delay = delays[rereads[future]]
        if delay is not None:
            loop.call_later(delay, future.set_result, None)
        return future

    def waits(future: asyncio.Future[Any]) -> bool:
        if future in rereads:
            index = rereads[future]
            return index < len(queued) and queued[index] and not future.done()
        return in_queue(future)

    async def traffic() -> None:
        # Live app events keep being handled on the same lane all the while.
        for n in range(10_000):
            message = helpers.event("s1", "notes.page_saved", payload={"title": f"live {n}"})
            await live(LaneItem(trigger=EventTrigger("s1", 10_000 + n, message)))
            await anyio.sleep(0.02)

    monkeypatch.setattr(lane, "submit", behind)
    monkeypatch.setattr(lane, "queued", waits)
    async with anyio.create_task_group() as group:
        if live_work:
            group.start_soon(traffic)
        with anyio.fail_after(10):
            await built.runtime._drain_rereads("s1", claimed)
        group.cancel_scope.cancel()
    return claimed, submitted


def _refusals(n: int = 2) -> FakeAgent:
    return helpers.fake_agent(
        {
            "ingest.gate": [
                *[
                    NotClearedError(
                        "not cleared for health",
                        engine="fake",
                        level="cloud",
                        missing=frozenset({"health"}),
                    )
                ]
                * n,
                default_answer,
            ]
        }
    )


@pytest.mark.anyio
async def test_a_wave_queued_behind_live_work_is_not_parked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1131: a wave queued behind live app events that keep finishing waits its turn, past the
    cap a taken wave has."""
    from ppma.runtime import service

    monkeypatch.setattr(service, "REREAD_BATCH", 1)
    monkeypatch.setattr(service, "REREAD_WAVE_TIMEOUT", 0.2)
    monkeypatch.setattr(service, "REREAD_MAX_WINDOWS", 2)
    built = helpers.build_runtime(tmp_path, agent=_refusals())
    await built.runtime.start()
    try:
        # The first wave stays queued for five windows, more than the cap; parked, the drain
        # would never hand on the second re-read.
        claimed, submitted = await _behind_live_work(
            built, monkeypatch, [1.0, 0.0], queued=[True, True]
        )
        assert submitted == claimed
        assert await built.runtime.reread_available("s1") == 0
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_queued_wave_on_a_lane_that_handles_nothing_is_parked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1131 review F4: queued or not, a wave on a lane that handles nothing is handed back."""
    from ppma.runtime import service

    monkeypatch.setattr(service, "REREAD_BATCH", 1)
    monkeypatch.setattr(service, "REREAD_WAVE_TIMEOUT", 0.05)
    monkeypatch.setattr(service, "REREAD_MAX_WINDOWS", 1_000)
    built = helpers.build_runtime(tmp_path, agent=_refusals())
    await built.runtime.start()
    try:
        claimed, submitted = await _behind_live_work(
            built, monkeypatch, [None, 0.0], queued=[True, True], live_work=False
        )
        assert submitted == claimed[:1]
        assert await built.runtime.reread_available("s1") == 1
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_wave_stuck_on_a_busy_lane_is_handed_back_in_the_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1131 review F1: live work finishing never holds a stuck wave's backlog forever."""
    from ppma.runtime import service

    monkeypatch.setattr(service, "REREAD_BATCH", 1)
    monkeypatch.setattr(service, "REREAD_WAVE_TIMEOUT", 0.1)
    monkeypatch.setattr(service, "REREAD_MAX_WINDOWS", 3)
    built = helpers.build_runtime(tmp_path, agent=_refusals())
    await built.runtime.start()
    try:
        # A worker holds the re-read, which never finishes.
        claimed, submitted = await _behind_live_work(built, monkeypatch, [None, 0.0])
        # The stuck re-read stays owed; the one never handed on is offered again.
        assert submitted == claimed[:1]
        assert await built.core.queued_refusals("s1") == [claimed[0]]
        assert await built.runtime.reread_available("s1") == 1
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_partly_taken_stuck_wave_is_handed_back_in_the_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1131 review F5: one re-read of the wave still queued never lifts the cap on a taken one."""
    from ppma.runtime import service

    monkeypatch.setattr(service, "REREAD_BATCH", 2)
    monkeypatch.setattr(service, "REREAD_WAVE_TIMEOUT", 0.1)
    monkeypatch.setattr(service, "REREAD_MAX_WINDOWS", 3)
    built = helpers.build_runtime(tmp_path, agent=_refusals(3))
    await built.runtime.start()
    try:
        # A worker holds the first re-read, which never finishes; the second stays queued.
        claimed, submitted = await _behind_live_work(
            built, monkeypatch, [None, None, 0.0], queued=[False, True]
        )
        assert submitted == claimed[:2]
        assert await built.runtime.reread_available("s1") == 1
    finally:
        await built.runtime.stop()
