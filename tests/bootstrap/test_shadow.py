"""Shadow runs at the wire: the owner's opt-in, and the durable records it feeds (#160)."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma.bootstrap.shadow import (
    DEFAULT_TASKS,
    ShadowRecords,
    shadow_enabled,
    shadow_policy,
    shadow_purpose,
    with_shadow,
)
from ppma.hyper_agent.adapters.agents.shadow import ShadowAgent
from ppma.hyper_agent.ports import (
    AskAnswer,
    AskRequest,
    ModelProvenance,
    TextShape,
    Usage,
)
from ppma.hyper_agent.ports.settings import Purpose
from ppma.hyper_agent.ports.shadow import ShadowedAnswer, ShadowRecord
from ppma.storage.adapters.shadow_log import SqliteShadowLog

AT = datetime(2026, 10, 27, 12, 0, tzinfo=UTC)


class _Engine:
    """An engine that answers with its own text and remembers the asks it saw."""

    def __init__(self, text: str) -> None:
        self._text = text
        self.requests: list[AskRequest] = []

    @property
    def name(self) -> str:
        """The adapter id."""
        return self._text

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Answer, recording the ask."""
        self.requests.append(request)
        return AskAnswer(
            text=self._text,
            json=None,
            options=None,
            calibrated=False,
            provenance=ModelProvenance(adapter=self._text, model=None, at=AT),
            usage=Usage(),
        )


class _Runtime:
    """A ``PurposeSource`` that hands out one engine and remembers what it was asked for."""

    def __init__(self, engine: _Engine, *, routed: tuple[Purpose, ...] = ("judging",)) -> None:
        self._engine = engine
        self._routed = routed
        self.purposes: list[Purpose] = []

    def has_purpose(self, purpose: Purpose) -> bool:
        """Only the purposes this fake was configured with have their own route."""
        return purpose in self._routed

    def purpose_agent(self, purpose: Purpose) -> _Engine:
        """Hand out the engine, recording the purpose."""
        assert purpose in self._routed, "an unrouted purpose must never be asked for an engine"
        self.purposes.append(purpose)
        return self._engine


def _gate_request(*, question: str = "q", correlation: str | None = None) -> AskRequest:
    return AskRequest(
        task="ingest.gate",
        instructions="i",
        question=question,
        shape=TextShape(),
        correlation=correlation,
    )


@pytest.mark.anyio
async def test_nothing_is_wrapped_or_opened_when_shadowing_is_off(tmp_path: Path) -> None:
    inner = _Engine("live")
    wiring = with_shadow(
        inner,
        fallback=_Engine("fallback"),
        runtime=None,
        store=tmp_path / "ppma.db",
        environ={},
        clock=lambda: AT,
    )
    assert wiring.agent is inner, "CI and every un-opted deployment keep the agent they built"
    assert wiring.closers == ()
    assert wiring.join is None, "nothing joins outcomes when nothing is shadowed"
    assert not (tmp_path / "ppma.db").exists(), "no shadow store is opened for nothing"


@pytest.mark.anyio
async def test_the_opt_in_shadows_onto_the_named_purpose(tmp_path: Path) -> None:
    runtime = _Runtime(_Engine("shadow"))
    wiring = with_shadow(
        _Engine("live"),
        fallback=_Engine("fallback"),
        runtime=runtime,
        store=tmp_path / "ppma.db",
        environ={"PPMA_SHADOW": "1", "PPMA_SHADOW_PURPOSE": "judging"},
        clock=lambda: AT,
    )
    assert isinstance(wiring.agent, ShadowAgent)
    assert runtime.purposes == ["judging"], "the shadow engine is the configured purpose"
    assert len(wiring.closers) == 2, "build() closes the shadows and their store"
    await wiring.agent.ask(_gate_request())
    for close in wiring.closers:
        await close()


@pytest.mark.anyio
async def test_an_unrouted_purpose_shadows_onto_the_fallback(tmp_path: Path) -> None:
    """#1770 F2: the default purpose is usually unpinned, and that must not fail every shadow."""
    runtime = _Runtime(_Engine("shadow"), routed=())
    path = tmp_path / "ppma.db"
    wiring = with_shadow(
        _Engine("live"),
        fallback=_Engine("fallback"),
        runtime=runtime,
        store=path,
        environ={"PPMA_SHADOW": "1"},
        clock=lambda: AT,
    )
    assert isinstance(wiring.agent, ShadowAgent)
    assert runtime.purposes == [], "an unpinned purpose is not asked for an engine"
    await wiring.agent.ask(_gate_request())
    await wiring.agent.aclose()
    for close in wiring.closers:
        await close()
    store = SqliteShadowLog(path)
    (record,) = await ShadowRecords(store).recent()
    assert record.s2 is not None
    assert record.s2.text == "fallback", "the shadow engine is the agent every ask goes through"
    await store.close()


@pytest.mark.anyio
async def test_a_shadowed_ask_lands_in_the_store_build_opened(tmp_path: Path) -> None:
    path = tmp_path / "ppma.db"
    wiring = with_shadow(
        _Engine("live"),
        fallback=_Engine("shadow"),
        runtime=None,
        store=path,
        environ={"PPMA_SHADOW": "1"},
        clock=lambda: AT,
    )
    answer = await wiring.agent.ask(_gate_request())
    assert answer.text == "live", "the live answer is the one the Core sees"
    for close in wiring.closers:
        await close()
    store = SqliteShadowLog(path)
    (record,) = await ShadowRecords(store).recent()
    assert record.task == "ingest.gate"
    assert record.s1 is not None
    assert record.s1.text == "live"
    assert record.s2 is not None
    assert record.s2.text == "shadow", "the shadow engine answered the same question"
    await store.close()


def test_shadowing_is_off_unless_the_deployment_asks_for_it() -> None:
    assert shadow_enabled({}) is False
    assert shadow_policy({}) is None, "CI's case: no policy, no shadow, nothing opened"
    assert shadow_policy({"PPMA_SHADOW": "0"}) is None
    assert shadow_policy({"PPMA_SHADOW": "off"}) is None


def test_the_opt_in_names_the_two_system1_questions_by_default() -> None:
    policy = shadow_policy({"PPMA_SHADOW": "1"})
    assert policy is not None
    assert policy.tasks == frozenset(DEFAULT_TASKS)
    assert policy.enabled


def test_the_owner_can_narrow_the_tasks_and_the_rate() -> None:
    policy = shadow_policy(
        {"PPMA_SHADOW": "on", "PPMA_SHADOW_TASKS": "ingest.gate", "PPMA_SHADOW_RATE": "0.25"}
    )
    assert policy is not None
    assert policy.tasks == frozenset({"ingest.gate"})
    assert policy.sample_rate == pytest.approx(0.25)


def test_a_typo_in_a_shadowed_task_fails_the_build() -> None:
    with pytest.raises(ValueError, match=r"ingest\.gates"):
        shadow_policy({"PPMA_SHADOW": "1", "PPMA_SHADOW_TASKS": "ingest.gates"})


def test_a_malformed_number_fails_the_build() -> None:
    with pytest.raises(ValueError, match="PPMA_SHADOW_CAP_USD"):
        shadow_policy({"PPMA_SHADOW": "1", "PPMA_SHADOW_CAP_USD": "one dollar"})


def test_the_shadow_purpose_must_be_a_configured_one() -> None:
    assert shadow_purpose({}) == "chat"
    with pytest.raises(ValueError, match="PPMA_SHADOW_PURPOSE"):
        shadow_purpose({"PPMA_SHADOW_PURPOSE": "reasoning"})


@pytest.mark.anyio
async def test_a_record_round_trips_through_the_store() -> None:
    store = SqliteShadowLog()
    records = ShadowRecords(store)
    s1 = ShadowedAnswer(
        adapter="s1-engine",
        at=AT,
        text="digest",
        calibrated=False,
        calls=1,
        usage=Usage(input_tokens=10, output_tokens=2, cost_usd=0.001, cost_known=True),
    )
    s2 = ShadowedAnswer.failed(adapter="s2-engine", at=AT, error=RuntimeError("down"))
    record = ShadowRecord(id="question-1", task="ingest.gate", at=AT, s1=s1, s2=s2)
    await records.append(record)
    (loaded,) = await records.recent()
    assert loaded.id == record.id
    assert loaded.task == record.task
    assert loaded.s1 == s1, "the S1 answer keeps its usage and provenance"
    assert loaded.s2 is not None
    assert loaded.s2.failure == "RuntimeError"
    await store.close()


@pytest.mark.anyio
async def test_the_outcome_joins_the_record_it_names() -> None:
    store = SqliteShadowLog()
    records = ShadowRecords(store)
    answer = ShadowedAnswer(adapter="s1-engine", at=AT, text="ignore")
    await records.append(
        ShadowRecord(id="question-2", task="command.exit_check", at=AT, s1=answer, s2=answer)
    )
    assert await records.attach_outcome("question-2", {"dropped": True}) is True
    assert await records.attach_outcome("nowhere", {"dropped": True}) is False
    (loaded,) = await records.recent()
    assert loaded.outcome == {"dropped": True}
    await store.close()


@pytest.mark.anyio
async def test_a_rewritten_question_keeps_the_outcome_it_earned() -> None:
    store = SqliteShadowLog()
    records = ShadowRecords(store)
    answer = ShadowedAnswer(adapter="engine", at=AT, text="a", usage=Usage())
    await records.append(ShadowRecord(id="q", task="ingest.gate", at=AT, s1=answer, s2=answer))
    await records.attach_outcome("q", {"digested": True})
    await records.append(
        ShadowRecord(id="q", task="ingest.gate", at=AT, s1=answer, s2=answer, outcome=None)
    )
    (loaded,) = await records.recent()
    assert loaded.outcome == {"digested": True}, "re-running a take must not erase its label"
    await store.close()


@pytest.mark.anyio
async def test_an_outcome_joins_every_question_of_its_decision(tmp_path: Path) -> None:
    path = tmp_path / "ppma.db"
    wiring = with_shadow(
        _Engine("live"),
        fallback=_Engine("shadow"),
        runtime=None,
        store=path,
        environ={"PPMA_SHADOW": "1"},
        clock=lambda: AT,
    )
    assert wiring.join is not None
    assert isinstance(wiring.agent, ShadowAgent)
    # A shadow writes its record after the live answer returns, so drain between asks: the
    # policy's concurrency bound would otherwise skip the third question.
    asks = (("one", "decision-1"), ("two", "decision-1"), ("three", "decision-2"))
    for question, decision in asks:
        await wiring.agent.ask(_gate_request(question=question, correlation=decision))
        await wiring.agent.aclose()
    joined = await wiring.join("decision-1", {"command": "c1", "status": "executed"})
    assert joined == 2, "both questions of that decision carry its outcome"
    for close in wiring.closers:
        await close()
    store = SqliteShadowLog(path)
    loaded = await ShadowRecords(store).recent()
    assert {(record.correlation, record.outcome is not None) for record in loaded} == {
        ("decision-1", True),
        ("decision-2", False),
    }, "an outcome reaches its own decision's questions and no other"
    await store.close()
