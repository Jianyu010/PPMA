"""Tests for ``ppma.runtime.lanes`` — per-lane queues and their worker pools."""

import asyncio
import gc
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from hashlib import sha256
from typing import get_args

import pytest

from ppma.common.profiling import TRIGGER_KINDS, UNKNOWN_TRIGGER_KIND
from ppma.core.commit import Applied
from ppma.core.core import Handled
from ppma.core.decisions import ActivationDecision, DecisionKind
from ppma.core.triggers import (
    BACKGROUND,
    ContinuationTrigger,
    DispatchResultTrigger,
    EventTrigger,
    MissionMessageTrigger,
    Profile,
    SurfaceChangedTrigger,
    TimerTrigger,
    Trigger,
    UserMessageTrigger,
)
from ppma.hyper_agent.ports import TransientInferenceError
from ppma.runtime import lanes
from ppma.runtime.lanes import (
    Lane,
    LaneItem,
    RetryPolicy,
    _cause_count,
    _diagnostic_trace,
    _FairQueue,
    _trigger_kind,
    _trigger_token,
)
from tests.mission_contract import fixtures
from tests.runtime import helpers

_NOW = datetime(2026, 10, 9, 12, 0, 0, tzinfo=UTC)

Handler = Callable[[Trigger, Profile, Callable[[str], Awaitable[None]] | None], Awaitable[Handled]]


def _handled(decision_id: str) -> Handled:
    return Handled(
        decision=ActivationDecision(
            decision_id=decision_id, kind=DecisionKind.NOOP, rationale="test", basis=()
        ),
        applied=Applied(version=1, commands=(), events=()),
    )


def _item(timer_id: str) -> LaneItem:
    return LaneItem(trigger=TimerTrigger(space="s1", timer_id=timer_id, fired_at=_NOW))


@pytest.mark.anyio
async def test_lane_processes_every_submitted_item() -> None:
    seen: list[str] = []

    async def handler(
        trigger: Trigger,
        profile: Profile,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> Handled:
        assert isinstance(trigger, TimerTrigger)
        seen.append(trigger.timer_id)
        return _handled("d0")

    lane = Lane("test", BACKGROUND, 2, handler)
    await lane.start()
    first = lane.submit(_item("t1"))
    second = lane.submit(_item("t2"))

    assert (await first).decision.decision_id == "d0"
    assert (await second).decision.decision_id == "d0"
    await lane.stop()

    assert sorted(seen) == ["t1", "t2"]


@pytest.mark.anyio
async def test_interactive_queue_wait_is_logged_without_private_content(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [100.0]
    monkeypatch.setattr("ppma.runtime.lanes.monotonic", lambda: now[0])
    first_started = asyncio.Event()
    release_first = asyncio.Event()

    async def handler(
        trigger: Trigger,
        profile: Profile,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> Handled:
        if isinstance(trigger, TimerTrigger) and trigger.timer_id == "first":
            first_started.set()
            await release_first.wait()
        return _handled("ok")

    lane = Lane("interactive", BACKGROUND, 1, handler)
    await lane.start()
    try:
        with caplog.at_level(logging.INFO, logger="ppma.runtime.lanes"):
            first = lane.submit(_item("first"))
            await first_started.wait()
            private_event = helpers.event(
                "s1", "notes.page_saved", payload={"text": "private diary entry"}
            )
            second = lane.submit(LaneItem(EventTrigger(space="s1", seq=2, message=private_event)))
            now[0] = 103.0
            release_first.set()
            await asyncio.gather(first, second)
    finally:
        release_first.set()
        await lane.stop()

    messages = [r.getMessage() for r in caplog.records if r.name == "ppma.runtime.lanes"]
    assert len(messages) == 2
    token = sha256(str(private_event.id).encode("utf-8")).hexdigest()[:16]
    assert f"lane=interactive trigger=EventTrigger token={token} wait_s=" in messages[1]
    assert float(messages[1].split("wait_s=")[1]) == 3.0
    assert str(private_event.id) not in "\n".join(messages)
    assert "private diary entry" not in "\n".join(messages)


@pytest.mark.anyio
async def test_diagnostic_exception_cannot_strand_lane_futures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_token(trigger: Trigger) -> str:
        raise ValueError("private diagnostics failure")

    monkeypatch.setattr("ppma.runtime.lanes._trigger_token", broken_token)
    seen: list[str] = []

    async def handler(
        trigger: Trigger,
        profile: Profile,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> Handled:
        assert isinstance(trigger, TimerTrigger)
        seen.append(trigger.timer_id)
        return _handled(trigger.timer_id)

    lane = Lane("interactive", BACKGROUND, 1, handler)
    await lane.start()
    try:
        results = await asyncio.wait_for(
            asyncio.gather(lane.submit(_item("first")), lane.submit(_item("second"))),
            timeout=3.0,
        )
    finally:
        await lane.stop()

    assert [result.decision.decision_id for result in results] == ["first", "second"]
    assert seen == ["first", "second"]


@pytest.mark.anyio
async def test_background_lane_does_not_log_fast_queue_drains(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("ppma.runtime.lanes.monotonic", lambda: 1.0)

    async def handler(
        trigger: Trigger,
        profile: Profile,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> Handled:
        return _handled("ok")

    lane = Lane("background", BACKGROUND, 1, handler)
    await lane.start()
    try:
        with caplog.at_level(logging.INFO, logger="ppma.runtime.lanes"):
            await lane.submit(_item("fast"))
    finally:
        await lane.stop()

    assert not [r for r in caplog.records if r.name == "ppma.runtime.lanes"]


@pytest.mark.anyio
async def test_handler_failure_fails_the_future_but_the_worker_keeps_running() -> None:
    calls = 0

    async def handler(
        trigger: Trigger,
        profile: Profile,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> Handled:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("boom")
        return _handled("d1")

    lane = Lane("test", BACKGROUND, 1, handler)
    await lane.start()

    failed = lane.submit(_item("t1"))
    with pytest.raises(RuntimeError, match="boom"):
        await failed

    recovered = await lane.submit(_item("t2"))
    await lane.stop()

    assert recovered.decision.decision_id == "d1"
    assert calls == 2


@pytest.mark.anyio
async def test_stop_cancels_queued_and_inflight_futures() -> None:
    started = asyncio.Event()

    async def handler(
        trigger: Trigger,
        profile: Profile,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> Handled:
        assert isinstance(trigger, TimerTrigger)
        if trigger.timer_id == "inflight":
            started.set()
            await asyncio.sleep(3600)
        return _handled("d0")

    lane = Lane("test", BACKGROUND, 1, handler)
    await lane.start()
    inflight = lane.submit(_item("inflight"))
    await started.wait()
    queued = lane.submit(_item("queued"))
    await lane.stop()

    assert inflight.cancelled()
    assert queued.cancelled()


@pytest.mark.anyio
async def test_lane_reports_queued_items_and_counts_only_handled_ones() -> None:
    """#1131: ``queued`` is true until a worker takes the item; ``handled`` skips failures."""
    release = asyncio.Event()

    async def handler(
        trigger: Trigger,
        profile: Profile,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> Handled:
        assert isinstance(trigger, TimerTrigger)
        if trigger.timer_id == "fails":
            raise RuntimeError("boom")
        await release.wait()
        return _handled("d0")

    lane = Lane("test", BACKGROUND, 1, handler)
    await lane.start()
    taken = lane.submit(_item("taken"))
    behind = lane.submit(_item("behind"))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not lane.queued(taken)
    assert lane.queued(behind)

    failing = lane.submit(_item("fails"))
    release.set()
    await taken
    await behind
    with pytest.raises(RuntimeError, match="boom"):
        await failing
    await lane.stop()

    assert not lane.queued(behind)
    assert lane.handled == 2


@pytest.mark.anyio
async def test_detached_failure_emits_no_never_retrieved_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls = 0

    async def handler(
        trigger: Trigger,
        profile: Profile,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> Handled:
        nonlocal calls
        calls += 1
        raise RuntimeError("boom")

    lane = Lane("test", BACKGROUND, 1, handler)
    await lane.start()
    try:
        with caplog.at_level(logging.ERROR, logger="asyncio"):
            lane.submit_detached(_item("t1"))
            lane.submit_detached(_item("t2"))
            for _ in range(1000):
                if calls == 2:
                    break
                await asyncio.sleep(0.005)
            await asyncio.sleep(0)
            gc.collect()
            await asyncio.sleep(0)
    finally:
        await lane.stop()

    assert calls == 2
    assert not any("never retrieved" in record.getMessage() for record in caplog.records)


@pytest.mark.anyio
async def test_transient_failure_reports_each_retry_attempt() -> None:
    calls = 0
    notices: list[tuple[int, int, float, str]] = []
    ended: list[str] = []

    async def handler(
        trigger: Trigger,
        profile: Profile,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> Handled:
        nonlocal calls
        calls += 1
        if calls <= 2:
            raise TransientInferenceError("429 rate limited")
        return _handled("done")

    async def no_wait(seconds: float) -> None:
        return None

    def on_retry(
        trigger: Trigger, attempt: int, max_attempts: int, delay: float, exc: BaseException
    ) -> None:
        notices.append((attempt, max_attempts, delay, type(exc).__name__))

    def on_retry_end(trigger: Trigger) -> None:
        assert isinstance(trigger, TimerTrigger)
        ended.append(trigger.timer_id)

    lane = Lane(
        "test",
        BACKGROUND,
        1,
        handler,
        retry=RetryPolicy(max_attempts=3, base_delay=0.5),
        retry_sleep=no_wait,
        on_retry=on_retry,
        on_retry_end=on_retry_end,
    )
    await lane.start()
    try:
        result = await lane.submit(_item("t1"))
    finally:
        await lane.stop()

    assert result.decision.decision_id == "done"
    assert calls == 3
    assert notices == [
        (1, 3, 0.5, "TransientInferenceError"),
        (2, 3, 1.0, "TransientInferenceError"),
    ]
    assert ended == ["t1", "t1"]


@pytest.mark.anyio
async def test_a_reply_delta_already_shown_is_never_retried_for_a_second_answer() -> None:
    # §20 R18: the caller has already seen part of the reply, so a failure ends the turn instead of
    # being retried. A retry runs the whole turn again, and since the local router re-reads the
    # engines' health on every ask it could route that retry to the other engine — sending a second,
    # complete answer behind the prefix the client already has.
    calls = 0
    shown: list[str] = []
    notices: list[object] = []

    async def handler(
        trigger: Trigger,
        profile: Profile,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> Handled:
        nonlocal calls
        calls += 1
        assert on_delta is not None, "a streaming turn is given the delta callback"
        await on_delta("Paris is the capital")
        raise TransientInferenceError("the stream dropped a third of the way")

    async def show(chunk: str) -> None:
        shown.append(chunk)

    def on_retry(
        trigger: Trigger, attempt: int, max_attempts: int, delay: float, exc: BaseException
    ) -> None:
        notices.append((attempt, delay))

    lane = Lane(
        "test",
        BACKGROUND,
        1,
        handler,
        retry=RetryPolicy(max_attempts=3, base_delay=0.5),
        on_retry=on_retry,
    )
    await lane.start()
    try:
        with pytest.raises(TransientInferenceError, match="dropped"):
            await lane.submit(
                LaneItem(
                    trigger=TimerTrigger(space="s1", timer_id="t1", fired_at=_NOW),
                    on_delta=show,
                )
            )
    finally:
        await lane.stop()

    assert shown == ["Paris is the capital"], "the client saw the prefix exactly once"
    assert calls == 1, "a delta already shown is not asked again, so no second answer is produced"
    assert notices == [], "the failure is final rather than a retry worth announcing"


@pytest.mark.anyio
async def test_permanent_failure_is_never_reported_as_a_retry() -> None:
    notices: list[object] = []
    ended: list[object] = []

    async def handler(
        trigger: Trigger,
        profile: Profile,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> Handled:
        raise RuntimeError("boom")

    def on_retry(
        trigger: Trigger, attempt: int, max_attempts: int, delay: float, exc: BaseException
    ) -> None:
        notices.append((attempt, delay))

    def on_retry_end(trigger: Trigger) -> None:
        ended.append(trigger)

    lane = Lane(
        "test",
        BACKGROUND,
        1,
        handler,
        on_retry=on_retry,
        on_retry_end=on_retry_end,
    )
    await lane.start()
    try:
        with pytest.raises(RuntimeError, match="boom"):
            await lane.submit(_item("t1"))
    finally:
        await lane.stop()

    assert notices == []
    assert ended == []


def test_coalesced_surface_wake_never_inherits_a_single_request_token() -> None:
    user = helpers.event("s1", "user.request", payload={"text": "private"})
    event = EventTrigger(space="s1", seq=1, message=user)
    single = SurfaceChangedTrigger("s1", ("surface/wake/1",), _NOW, 1, (str(user.id),))
    multiple = SurfaceChangedTrigger("s1", ("surface/wake/1",), _NOW, 1, (str(user.id), "other"))
    assert _trigger_token(event) is not None
    # Even one recorded cause cannot prove exclusivity: the Core can coalesce
    # additional pending wake records after this trigger was submitted.
    assert _trigger_token(single) is None
    assert _trigger_token(multiple) is None


KIND_BY_TRIGGER: tuple[tuple[type, str], ...] = (
    (EventTrigger, "event"),
    (UserMessageTrigger, "user_message"),
    (TimerTrigger, "timer"),
    (DispatchResultTrigger, "dispatch_result"),
    (SurfaceChangedTrigger, "surface_change"),
    (ContinuationTrigger, "continuation"),
    (MissionMessageTrigger, "mission_message"),
)


def test_every_trigger_in_the_union_names_one_profiler_kind() -> None:
    """#1839: a new trigger type fails here until it names itself in the closed vocabulary.

    ``_trigger_kind`` reads the type and nothing else, so a blank instance is enough. The union is
    the list that grows; this is what keeps it from drifting away from the vocabulary a reader of
    the log is promised.
    """
    assert set(get_args(Trigger)) == {cls for cls, _ in KIND_BY_TRIGGER}
    for cls, name in KIND_BY_TRIGGER:
        assert name in TRIGGER_KINDS
        assert _trigger_kind(object.__new__(cls)) == name
    assert _trigger_kind(object.__new__(object)) == UNKNOWN_TRIGGER_KIND  # type: ignore[arg-type]


def test_only_a_wake_reports_how_many_causes_it_names() -> None:
    """#1839: a count of the cause ids a wake carries, and never an id that names them."""
    wake = SurfaceChangedTrigger("s1", ("surface/wake/1",), _NOW, 1, ("a", "b", "c"))
    assert _cause_count(wake) == 3
    # Zero is a real answer, and it does not mean "recovery": a wake that names no cause reviews
    # every unreviewed change, whether it was rebuilt after a crash or derived from a trigger
    # whose change has no ledger id to give (#1846 F1).
    assert _cause_count(SurfaceChangedTrigger("s1", (), _NOW, 1)) == 0
    assert _cause_count(TimerTrigger(space="s1", timer_id="t1", fired_at=_NOW)) is None
    assert _cause_count(ContinuationTrigger(space="s1", event_id="e1")) is None


def test_a_broken_token_does_not_relabel_the_trigger_or_drop_its_cause_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1846 F2: only the token encodes an id, so only the token may fail.

    A mission-protocol drift that leaves ``message.message_id`` unreadable must still tell a
    reader that a mission message opened the trace, and must not erase the wake's cause count.
    """

    def broken(trigger: Trigger) -> str | None:
        raise AttributeError("message_id")

    monkeypatch.setattr(lanes, "_trigger_token", broken)
    wake = SurfaceChangedTrigger("s1", ("surface/wake/1",), _NOW, 1, ("a", "b"))
    token, kind, count = _diagnostic_trace(wake)
    assert token is None
    assert kind == "surface_change"
    assert count == 2


def test_a_finished_ingestion_and_a_mission_message_name_their_cause() -> None:
    """#1838: the two triggers that used to record no token now record what a reader needs."""
    message = helpers.event("s1", "user.request", payload={"text": "private"})
    continuation = ContinuationTrigger(space="s1", event_id=str(message.id))
    assert _trigger_token(continuation) == sha256(str(message.id).encode("utf-8")).hexdigest()[:16]
    mission_message = fixtures.route_request()
    mission = MissionMessageTrigger(space="s1", message=mission_message)
    expected = sha256(mission_message.message_id.encode("utf-8")).hexdigest()[:16]
    assert _trigger_token(mission) == expected
    # A wake still coalesces, so it must not inherit the token of the one event that started it.
    assert _trigger_token(SurfaceChangedTrigger("s1", ("surface/wake/1",), _NOW, 1, ("a",))) is None


@pytest.mark.anyio
async def test_surface_wake_queue_log_uses_none_sentinel(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def handler(
        trigger: Trigger,
        profile: Profile,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> Handled:
        return _handled("ok")

    lane = Lane("interactive", BACKGROUND, 1, handler)
    await lane.start()
    try:
        wake = SurfaceChangedTrigger("s1", ("surface/wake/1",), _NOW, 1, ("private-source",))
        with caplog.at_level(logging.INFO, logger="ppma.runtime.lanes"):
            await lane.submit(LaneItem(wake))
    finally:
        await lane.stop()

    lines = [r.getMessage() for r in caplog.records if r.name == "ppma.runtime.lanes"]
    assert any("trigger=SurfaceChangedTrigger token=none wait_s=" in line for line in lines)
    assert not any("private-source" in line for line in lines)


def _app_item(app: str, n: int) -> LaneItem:
    message = helpers.event("s1", f"{app}.thing", app=app)
    return LaneItem(trigger=EventTrigger(space="s1", seq=n, message=message))


@pytest.mark.anyio
async def test_one_app_flood_does_not_delay_another_app() -> None:
    """#1093: a mail queued behind 50 code events is handled after at most one of them."""
    order: list[str] = []
    release = asyncio.Event()

    async def handler(
        trigger: Trigger,
        profile: Profile,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> Handled:
        assert isinstance(trigger, EventTrigger)
        order.append(trigger.message.source.app)
        await release.wait()
        return _handled("d0")

    lane = Lane("background", BACKGROUND, 1, handler)
    await lane.start()
    try:
        futures = [lane.submit(_app_item("code", n)) for n in range(50)]
        futures.append(lane.submit(_app_item("mail", 99)))
        release.set()
        await asyncio.gather(*futures)
    finally:
        await lane.stop()

    assert order.index("mail") <= 1
    assert order.count("code") == 50


@pytest.mark.anyio
async def test_a_cancelled_woken_getter_passes_the_wakeup_on() -> None:
    """``put_nowait`` wakes the first getter; cancelled before it runs, it hands the wakeup to
    the next live getter, so the queued item is not stranded (#1115 F1)."""
    queue = _FairQueue[str](lambda item: item)
    first = asyncio.create_task(queue.get())
    second = asyncio.create_task(queue.get())
    await asyncio.sleep(0)  # both getters wait
    queue.put_nowait("mail")
    first.cancel()  # woken, but cancelled before it resumes
    assert await asyncio.wait_for(second, timeout=1) == "mail"
    with pytest.raises(asyncio.CancelledError):
        await first


@pytest.mark.anyio
async def test_a_getter_cancelled_while_waiting_wakes_no_one() -> None:
    """A getter cancelled before any put leaves the queue's waiters as they were (#1115 F1)."""
    queue = _FairQueue[str](lambda item: item)
    first = asyncio.create_task(queue.get())
    second = asyncio.create_task(queue.get())
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    queue.put_nowait("mail")
    assert await asyncio.wait_for(second, timeout=1) == "mail"
