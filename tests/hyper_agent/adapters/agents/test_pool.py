"""Tests for ``PooledAgent``: per-class concurrency, deadlines and System-1 headroom (#154)."""

import asyncio
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from ppma.hyper_agent.adapters.agents.pool import CAPACITY, SYSTEM1_HEADROOM, PooledAgent
from ppma.hyper_agent.ports import (
    AskAnswer,
    AskBudget,
    AskRequest,
    BudgetExhaustedError,
    JsonShape,
    ModelProvenance,
    OptionsShape,
    ServiceClass,
    TextShape,
    TransientInferenceError,
    Usage,
    service_class,
)

BOTH_CLASSES = frozenset({ServiceClass.SYSTEM1, ServiceClass.SYSTEM2})
POOL_NOW = datetime(2026, 10, 27, 12, 0, tzinfo=UTC)


def _system1_request(task: str = "ingest.gate") -> AskRequest:
    return AskRequest(
        task=task,
        instructions="i",
        question="q",
        shape=OptionsShape(("triage", "ignore")),
    )


def _system2_request(task: str = "history.extract") -> AskRequest:
    return AskRequest(task=task, instructions="i", question="q", shape=TextShape())


def _gate_request() -> AskRequest:
    """The Ingestor's gate as ``Asks.json`` builds it: a JSON answer under the gate's task."""
    return AskRequest(
        task="ingest.gate", instructions="i", question="q", shape=JsonShape({"type": "object"})
    )


def _answer() -> AskAnswer:
    return AskAnswer(
        text="done",
        json=None,
        options=None,
        calibrated=False,
        provenance=ModelProvenance(
            adapter="watched", model="watched", at=datetime(2026, 10, 27, tzinfo=UTC)
        ),
        usage=Usage(input_tokens=1, output_tokens=1, cost_usd=0.0),
    )


class _Watched:
    """An engine whose blocked asks finish one at a time, when the test releases them."""

    def __init__(
        self, *, block: frozenset[ServiceClass] = frozenset({ServiceClass.SYSTEM2})
    ) -> None:
        self._block = block
        self.calls: list[ServiceClass] = []
        self.permits: list[asyncio.Event] = []
        self.running = 0
        self.peak = 0
        self.failure: BaseException | None = None
        self._wide = False

    @property
    def name(self) -> str:
        """The adapter id."""
        return "watched"

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Answer, after the test's permit for this class if the class is blocked."""
        klass = service_class(request)
        self.calls.append(klass)
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            if klass in self._block and not self._wide:
                permit = asyncio.Event()
                self.permits.append(permit)
                await permit.wait()
            if self.failure is not None:
                raise self.failure
            return _answer()
        finally:
            self.running -= 1

    def release(self, index: int) -> None:
        """Let the blocked ask that arrived at ``index`` finish."""
        self.permits[index].set()

    def open_wide(self) -> None:
        """Let every blocked ask — this one and every later one — finish."""
        self._wide = True
        for permit in self.permits:
            permit.set()


async def _until(predicate: Callable[[], bool]) -> None:
    for _ in range(1000):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("the engine never reached the state under test")


def test_the_pool_names_the_agent_it_wraps() -> None:
    assert PooledAgent(_Watched()).name == "watched"


@pytest.mark.anyio
async def test_an_answer_passes_through_unchanged() -> None:
    """The pool adds no retry and no rewriting: the inner answer is the pool's answer."""
    engine = _Watched(block=frozenset())
    assert await PooledAgent(engine).ask(_system1_request()) == _answer()


@pytest.mark.anyio
async def test_system2_asks_never_hold_more_than_the_headroom_leaves() -> None:
    engine = _Watched()
    pool = PooledAgent(engine, capacity=3, system1_headroom=1)
    asks = [asyncio.create_task(pool.ask(_system2_request())) for _ in range(4)]
    await _until(lambda: len(engine.calls) == 2)
    await asyncio.sleep(0)
    assert len(engine.calls) == 2, "a third System-2 ask took a slot only System 1 may use"
    engine.open_wide()
    assert len(await asyncio.wait_for(asyncio.gather(*asks), timeout=5)) == 4
    assert engine.peak == 2, "System-2 work held more than capacity minus the headroom"
    assert pool.in_flight == {ServiceClass.SYSTEM1: 0, ServiceClass.SYSTEM2: 0}


@pytest.mark.anyio
async def test_system1_asks_may_use_the_whole_pool() -> None:
    engine = _Watched(block=frozenset({ServiceClass.SYSTEM1}))
    pool = PooledAgent(engine, capacity=2, system1_headroom=1)
    asks = [asyncio.create_task(pool.ask(_system1_request())) for _ in range(2)]
    await _until(lambda: engine.running == 2)
    assert engine.peak == 2, "System 1 is held to the System-2 share of the pool"
    engine.open_wide()
    await asyncio.wait_for(asyncio.gather(*asks), timeout=5)


@pytest.mark.anyio
async def test_a_system1_ask_goes_ahead_of_a_saturated_system2_queue() -> None:
    engine = _Watched()
    pool = PooledAgent(engine, capacity=2, system1_headroom=1)
    extractions = [asyncio.create_task(pool.ask(_system2_request())) for _ in range(3)]
    await _until(lambda: len(engine.calls) == 1)
    decision = await asyncio.wait_for(pool.ask(_system1_request()), timeout=5)
    assert decision.text == "done", "the decision waited for work that had no deadline"
    engine.open_wide()
    await asyncio.wait_for(asyncio.gather(*extractions), timeout=5)


@pytest.mark.anyio
async def test_a_gate_ask_in_its_json_shape_takes_the_system1_lane() -> None:
    """The gate answers a document, and it is still System 1: the next free slot (#154).

    An event is held until the verdict arrives, so a gate ask must not queue behind System-2
    work. Classifying by shape alone would leave it waiting behind the extraction already queued.
    """
    engine = _Watched()
    pool = PooledAgent(engine, capacity=2, system1_headroom=1)
    first = asyncio.create_task(pool.ask(_system2_request()))
    await _until(lambda: len(engine.calls) == 1)
    behind = asyncio.create_task(pool.ask(_system2_request()))
    await asyncio.sleep(0)
    gate = asyncio.create_task(pool.ask(_gate_request()))
    await _until(lambda: len(engine.calls) >= 2)
    assert engine.calls[:2] == [ServiceClass.SYSTEM2, ServiceClass.SYSTEM1], (
        "the gate ask queued behind the System-2 ask instead of taking a free slot"
    )
    assert await asyncio.wait_for(gate, timeout=5) == _answer()
    assert not behind.done(), "the queued extraction still waits for the System-2 share"
    engine.open_wide()
    await asyncio.wait_for(asyncio.gather(first, behind), timeout=5)
    assert pool.in_flight == {ServiceClass.SYSTEM1: 0, ServiceClass.SYSTEM2: 0}


@pytest.mark.anyio
async def test_a_system1_ask_takes_the_next_freed_slot_from_a_queued_system2_ask() -> None:
    engine = _Watched(block=BOTH_CLASSES)
    pool = PooledAgent(engine, capacity=2, system1_headroom=1)
    first = asyncio.create_task(pool.ask(_system1_request()))
    second = asyncio.create_task(pool.ask(_system1_request()))
    await _until(lambda: len(engine.calls) == 2)
    extraction = asyncio.create_task(pool.ask(_system2_request()))
    decision = asyncio.create_task(pool.ask(_system1_request()))
    await _until(lambda: len(pool._system1_waiters) == 1 and len(pool._system2_waiters) == 1)
    engine.release(0)
    await _until(lambda: len(engine.calls) == 3)
    assert engine.calls[2] is ServiceClass.SYSTEM1, (
        "a freed slot went to the queued extraction, not the queued decision"
    )
    assert not extraction.done(), "the extraction must keep waiting"
    engine.open_wide()
    await asyncio.wait_for(asyncio.gather(first, second, extraction, decision), timeout=5)


@pytest.mark.anyio
async def test_a_failed_ask_frees_its_slot() -> None:
    engine = _Watched(block=frozenset())
    engine.failure = TransientInferenceError("engine blipped")
    pool = PooledAgent(engine, capacity=1, system1_headroom=0)
    with pytest.raises(TransientInferenceError):
        await pool.ask(_system2_request())
    assert pool.in_flight == {ServiceClass.SYSTEM1: 0, ServiceClass.SYSTEM2: 0}
    engine.failure = None
    answer = await asyncio.wait_for(pool.ask(_system1_request()), timeout=5)
    assert answer.text == "done", "the failed ask kept its slot"


@pytest.mark.anyio
async def test_a_cancelled_waiter_leaves_the_queue() -> None:
    engine = _Watched()
    pool = PooledAgent(engine, capacity=1, system1_headroom=0)
    running = asyncio.create_task(pool.ask(_system2_request()))
    await _until(lambda: engine.running == 1)
    queued = asyncio.create_task(pool.ask(_system2_request()))
    await asyncio.sleep(0)
    assert not queued.done(), "the second ask should be waiting for the one slot"
    queued.cancel()
    with pytest.raises(asyncio.CancelledError):
        await queued
    engine.open_wide()
    await asyncio.wait_for(running, timeout=5)
    assert pool.in_flight == {ServiceClass.SYSTEM1: 0, ServiceClass.SYSTEM2: 0}
    await asyncio.wait_for(pool.ask(_system2_request()), timeout=5)


@pytest.mark.anyio
async def test_an_ask_whose_deadline_passed_before_a_slot_fails_without_a_call() -> None:
    engine = _Watched()
    pool = PooledAgent(engine, capacity=1, system1_headroom=0, clock=lambda: POOL_NOW)
    running = asyncio.create_task(pool.ask(_system2_request()))
    await _until(lambda: engine.running == 1)
    late = replace(_system1_request(), deadline=POOL_NOW - timedelta(seconds=1))
    with pytest.raises(BudgetExhaustedError) as refused:
        await pool.ask(late)
    assert refused.value.calls == 0, "the pool never reached the engine"
    assert engine.calls == [ServiceClass.SYSTEM2], "the late ask asked no engine"
    assert not pool._system1_waiters, "a refused ask leaves no waiter behind"
    engine.open_wide()
    await asyncio.wait_for(running, timeout=5)


@pytest.mark.anyio
async def test_a_queued_ask_stops_waiting_at_its_deadline() -> None:
    engine = _Watched()
    pool = PooledAgent(engine, capacity=1, system1_headroom=0, clock=lambda: POOL_NOW)
    running = asyncio.create_task(pool.ask(_system2_request()))
    await _until(lambda: engine.running == 1)
    queued = replace(_system1_request(), deadline=POOL_NOW + timedelta(milliseconds=20))
    with pytest.raises(BudgetExhaustedError) as refused:
        await asyncio.wait_for(pool.ask(queued), timeout=5)
    assert refused.value.calls == 0, "nothing was sent for the ask that gave up"
    assert not pool._system1_waiters, "the timed-out ask leaves no waiter behind"
    engine.open_wide()
    await asyncio.wait_for(running, timeout=5)


@pytest.mark.anyio
async def test_an_ask_with_time_left_waits_for_its_slot() -> None:
    engine = _Watched()
    pool = PooledAgent(engine, capacity=1, system1_headroom=0, clock=lambda: POOL_NOW)
    running = asyncio.create_task(pool.ask(_system2_request()))
    await _until(lambda: engine.running == 1)
    waiting = asyncio.create_task(
        pool.ask(replace(_system1_request(), deadline=POOL_NOW + timedelta(seconds=30)))
    )
    await asyncio.sleep(0)
    assert not waiting.done(), "an ask with time left should wait for its slot"
    engine.open_wide()
    assert (await asyncio.wait_for(waiting, timeout=5)).text == "done"
    await asyncio.wait_for(running, timeout=5)


class _Captured:
    """An engine that records the requests it was asked, deadline included."""

    def __init__(self) -> None:
        self.seen: list[AskRequest] = []

    @property
    def name(self) -> str:
        """The adapter id."""
        return "captured"

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.seen.append(request)
        return _answer()


@pytest.mark.anyio
async def test_an_ask_with_no_deadline_is_bounded_by_the_deployment_ask_bound() -> None:
    """The gate names no deadline of its own, and it must still not queue past its budget.

    The pool refuses a slot that arrives after the time the runtime was willing to give the ask;
    without a stamped deadline the latest gate would wait behind the lane's holder forever.
    """
    engine = _Watched()
    pool = PooledAgent(
        engine, capacity=1, system1_headroom=0, clock=lambda: POOL_NOW, ask_seconds=0.02
    )
    running = asyncio.create_task(pool.ask(_system2_request()))
    await _until(lambda: engine.running == 1)
    with pytest.raises(BudgetExhaustedError) as refused:
        await asyncio.wait_for(pool.ask(_gate_request()), timeout=5)
    assert refused.value.calls == 0, "the pool never reached the engine"
    assert engine.calls == [ServiceClass.SYSTEM2], "the late gate asked no engine"
    assert not pool._system1_waiters, "a refused ask leaves no waiter behind"
    engine.open_wide()
    await asyncio.wait_for(running, timeout=5)


@pytest.mark.anyio
async def test_a_system2_ask_keeps_the_wait_it_always_had() -> None:
    """Open work has no deadline to miss: the bound the pool stamps is System 1's alone.

    A queued extraction waits however long its lane takes, as before #154's gate bound: refusing
    it would turn a sustained backlog that used to be answered into an error.
    """
    engine = _Watched()
    pool = PooledAgent(
        engine, capacity=1, system1_headroom=0, clock=lambda: POOL_NOW, ask_seconds=0.02
    )
    running = asyncio.create_task(pool.ask(_system2_request()))
    await _until(lambda: engine.running == 1)
    queued = asyncio.create_task(pool.ask(_system2_request()))
    await asyncio.sleep(0.05)  # longer than the deployment's 0.02 s
    assert not queued.done(), "a queued System-2 ask was refused by a bound it never had"
    engine.open_wide()
    finished = await asyncio.wait_for(asyncio.gather(running, queued), timeout=5)
    assert len(finished) == 2


@pytest.mark.anyio
async def test_a_system2_ask_reaches_the_engine_without_a_deadline() -> None:
    """The pool rewrites nothing for open work: the request the engine sees is the one sent."""
    engine = _Captured()
    pool = PooledAgent(engine, clock=lambda: POOL_NOW, ask_seconds=5.0)
    await pool.ask(_system2_request())
    assert engine.seen[0].deadline is None, "open work was given a deadline it never had"


@pytest.mark.anyio
async def test_a_task_s_own_budget_is_the_deadline_it_is_given() -> None:
    """A task that sets its own wall bound keeps it: the deployment value never shortens it."""
    engine = _Captured()
    pool = PooledAgent(engine, clock=lambda: POOL_NOW, ask_seconds=1.0)
    await pool.ask(replace(_system1_request(), budget=AskBudget(max_seconds=300.0)))
    assert engine.seen[0].deadline == POOL_NOW + timedelta(seconds=300)


@pytest.mark.anyio
async def test_a_deadline_the_core_set_is_kept_unchanged() -> None:
    """A wake-relative deadline is the Core's word, not the pool's default to overwrite."""
    engine = _Captured()
    pool = PooledAgent(engine, clock=lambda: POOL_NOW, ask_seconds=300.0)
    deadline = POOL_NOW + timedelta(seconds=5)
    await pool.ask(replace(_system1_request(), deadline=deadline))
    assert engine.seen[0].deadline == deadline


def test_a_non_positive_ask_bound_is_refused() -> None:
    with pytest.raises(ValueError, match="positive, finite"):
        PooledAgent(_Watched(), ask_seconds=0)


def test_the_defaults_never_queue_normal_work() -> None:
    # The lanes can have about eleven asks in flight (all System 2 today).
    assert CAPACITY - SYSTEM1_HEADROOM >= 12, "normal System-2 work would wait for a slot"
    assert SYSTEM1_HEADROOM >= 1, "System 1 needs slots System 2 never holds"


@pytest.mark.parametrize(
    ("capacity", "headroom"),
    [(0, 0), (-1, 0), (2, 2), (2, -1)],
)
def test_invalid_pool_sizes_are_refused(capacity: int, headroom: int) -> None:
    with pytest.raises(ValueError, match=r"at least one slot|System-1 headroom"):
        PooledAgent(_Watched(), capacity=capacity, system1_headroom=headroom)
