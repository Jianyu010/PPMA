"""Offline regressions for status observer isolation (Issue #755)."""

import asyncio
from datetime import UTC, datetime

import pytest

from ppma.hyper_agent.adapters.agents.runtime import RuntimeAgent
from ppma.hyper_agent.ports.ask import AskAnswer, AskRequest, OptionsShape, TextShape
from ppma.hyper_agent.ports.errors import NotClearedError, PermanentInferenceError
from ppma.hyper_agent.ports.service import ServiceClass
from ppma.hyper_agent.ports.types import ModelProvenance, Usage


def _request(*, system1: bool = False) -> AskRequest:
    return AskRequest(
        task="test",
        instructions="test",
        question="test",
        shape=OptionsShape(("yes", "no")) if system1 else TextShape(),
    )


class StubAgent:
    def __init__(self, name: str, failure: Exception | None = None) -> None:
        self.name = name
        self.failure = failure
        self.calls = 0

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.calls += 1
        if self.failure is not None:
            raise self.failure
        options = {"yes": 1.0, "no": 0.0} if isinstance(request.shape, OptionsShape) else None
        return AskAnswer(
            text=None if options is not None else "OK",
            json=None,
            options=options,
            calibrated=False,
            provenance=ModelProvenance(adapter=self.name, model="fake", at=datetime.now(UTC)),
            usage=Usage(input_tokens=2, output_tokens=1),
        )


def _broken_observer(slot: str, ok: bool, reason: str | None) -> None:
    raise RuntimeError("status sink failed")


@pytest.mark.anyio
async def test_broken_status_observer_cannot_replace_success_or_retry() -> None:
    runtime = RuntimeAgent()
    agent = StubAgent("main")
    runtime.replace("main", agent)
    runtime.bind_status(_broken_observer)
    answer = await runtime.ask(_request())
    assert answer.text == "OK"
    assert answer.provenance.adapter == "main"
    assert answer.usage == Usage(input_tokens=2, output_tokens=1)
    assert agent.calls == 1


@pytest.mark.anyio
async def test_broken_status_observer_cannot_mask_inference_failure() -> None:
    original = PermanentInferenceError("provider failed")
    original.calls = 3
    runtime = RuntimeAgent()
    agent = StubAgent("main", original)
    runtime.replace("main", agent)
    runtime.bind_status(_broken_observer)
    with pytest.raises(PermanentInferenceError) as caught:
        await runtime.ask(_request())
    assert caught.value is original
    assert caught.value.calls == 3
    assert agent.calls == 1


@pytest.mark.anyio
async def test_trust_refusal_falls_back_once_despite_broken_observer() -> None:
    runtime = RuntimeAgent()
    s1 = StubAgent("s1", NotClearedError("not cleared"))
    main = StubAgent("main")
    runtime.replace("system1", s1)
    runtime.replace("main", main)
    runtime.bind_status(_broken_observer)
    answer = await runtime.ask(_request(system1=True))
    assert answer.provenance.adapter == "main"
    assert s1.calls == main.calls == 1


@pytest.mark.anyio
async def test_broken_observer_preserves_fallback_failure() -> None:
    runtime = RuntimeAgent()
    original = PermanentInferenceError("main failed")
    runtime.replace("system1", StubAgent("s1", NotClearedError("not cleared")))
    main = StubAgent("main", original)
    runtime.replace("main", main)
    runtime.bind_status(_broken_observer)
    with pytest.raises(PermanentInferenceError) as caught:
        await runtime.ask(_request(system1=True))
    assert caught.value is original
    assert main.calls == 1


@pytest.mark.anyio
async def test_stale_in_flight_result_does_not_report_new_slot_health() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    events: list[tuple[str, bool]] = []

    class SlowAgent(StubAgent):
        async def ask(self, request: AskRequest) -> AskAnswer:
            started.set()
            await release.wait()
            return await super().ask(request)

    runtime = RuntimeAgent()
    runtime.replace("main", SlowAgent("old"))
    runtime.bind_status(lambda slot, ok, reason: events.append((slot, ok)))
    pending = asyncio.create_task(runtime.ask(_request()))
    await started.wait()
    runtime.replace("main", StubAgent("new"))
    release.set()
    assert (await pending).provenance.adapter == "old"
    assert events == []
    assert (await runtime.ask(_request())).provenance.adapter == "new"
    assert events == [("main", True)]


@pytest.mark.anyio
async def test_broken_status_observer_warning_does_not_leak_details(
    caplog: pytest.LogCaptureFixture,
) -> None:
    runtime = RuntimeAgent()
    runtime.replace("main", StubAgent("main"))

    def leaking_observer(slot: str, ok: bool, reason: str | None) -> None:
        raise RuntimeError("private-provider-credential")

    runtime.bind_status(leaking_observer)
    assert (await runtime.ask(_request())).text == "OK"
    assert "status observer failed (RuntimeError)" in caplog.text
    assert "private-provider-credential" not in caplog.text


@pytest.mark.anyio
async def test_a_system1_fallback_is_reported_once_for_its_class() -> None:
    """#161: only the runtime knows the answer came from the main engine; the tally asks it."""
    runtime = RuntimeAgent()
    runtime.replace("system1", StubAgent("s1", NotClearedError("not cleared")))
    runtime.replace("main", StubAgent("main"))
    seen: list[ServiceClass] = []
    runtime.bind_fallback_observer(seen.append)
    answer = await runtime.ask(_request(system1=True))
    assert answer.provenance.adapter == "main"
    assert seen == [ServiceClass.SYSTEM1]


@pytest.mark.anyio
async def test_an_ask_served_by_its_own_engine_reports_no_fallback() -> None:
    runtime = RuntimeAgent()
    runtime.replace("system1", StubAgent("s1"))
    runtime.replace("main", StubAgent("main"))
    seen: list[ServiceClass] = []
    runtime.bind_fallback_observer(seen.append)
    await runtime.ask(_request(system1=True))
    await runtime.ask(_request())
    assert seen == []


@pytest.mark.anyio
async def test_a_broken_fallback_observer_cannot_change_the_answer(
    caplog: pytest.LogCaptureFixture,
) -> None:
    runtime = RuntimeAgent()
    runtime.replace("system1", StubAgent("s1", NotClearedError("not cleared")))
    runtime.replace("main", StubAgent("main"))

    def broken(_klass: ServiceClass) -> None:
        raise RuntimeError("private-provider-credential")

    runtime.bind_fallback_observer(broken)
    assert (await runtime.ask(_request(system1=True))).provenance.adapter == "main"
    assert "fallback observer failed (RuntimeError)" in caplog.text
    assert "private-provider-credential" not in caplog.text


def test_a_fallback_route_exists_only_with_both_slots() -> None:
    """#161 F1: no System-1 engine means there is no fallback to measure, only a guess."""
    runtime = RuntimeAgent()
    routes: list[bool] = []
    runtime.bind_fallback_route(routes.append)
    assert routes == [False]  # bound before any slot is configured
    runtime.replace("main", StubAgent("main"))
    assert routes == [False, False]  # a main engine alone cannot fall back
    runtime.replace("system1", StubAgent("s1"))
    assert routes == [False, False, True]
    runtime.replace("system1", None)
    assert routes == [False, False, True, False]


def test_a_broken_route_observer_cannot_fail_a_slot_change(
    caplog: pytest.LogCaptureFixture,
) -> None:
    runtime = RuntimeAgent()

    def broken(_available: bool) -> None:
        raise RuntimeError("private-provider-credential")

    runtime.bind_fallback_route(broken)
    runtime.replace("main", StubAgent("main"))
    runtime.replace("system1", StubAgent("s1"))
    assert "fallback route observer failed (RuntimeError)" in caplog.text
    assert "private-provider-credential" not in caplog.text
