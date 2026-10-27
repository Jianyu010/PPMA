"""Conformance kit for the ``ask`` port: the checks every ``Agent`` adapter must pass.

An adapter joins the kit with two things::

    def my_factory(script: EngineScript) -> Agent:
        ...  # build MyAgent so that one ``ask`` behaves as ``script`` says

    class TestMyAgentConformance(AgentConformance):
        @pytest.fixture
        def agent_factory(self) -> ScriptedAgentFactory:
            return my_factory

``AgentConformance`` then runs one test per rule below. A factory raises
:class:`UnsupportedScript` for an engine behaviour the adapter cannot express (``FakeAgent`` has
no HTTP, no clock and no wall-clock budget); the check skips that case and the reason travels
into the skip message, so nothing is skipped silently.

Rules checked (from the ``Agent``/``AskAnswer`` docstrings, ``ports/errors.py`` and issue #331):

R1 shape    ``JsonShape`` -> ``json`` set (validated), ``text``/``options`` None; ``TextShape``
            -> ``text`` only; ``OptionsShape`` -> ``options`` over exactly the requested options,
            each in ``[0, 1]`` and summing to ~1.
R2 re-ask   one answer that breaks the shape then a valid one -> success with ``calls == 2``; two
            shape-breaking answers -> :class:`AnswerShapeError` (a ``PermanentInferenceError``).
R3 failures a timeout, HTTP 429/5xx and a dropped connection are ``TransientInferenceError``;
            HTTP 400/401, malformed output and bad config are ``PermanentInferenceError``; never a
            bare exception; no error message carries the prompt or question text.
R4 honesty  ``calibrated is False``; a non-empty, stable ``provenance.adapter`` (the adapter's
            ``name``, or the marks a wrapper states for its two probes); a timezone-aware
            ``provenance.at``; a ``usage`` with non-negative numbers; a model version that is
            either honest or absent, and a non-negative measured latency (#155).
R5 budget   ``AskBudget.max_seconds`` bounds the call: an engine slower than it fails transiently.
R6 spent    an engine that reports its money or token cap reached raises ``BudgetExhaustedError``
            (permanent; ADR-0028 §5), never a plain permanent error.
R7 no retry an adapter tries one engine call: a transient failure is raised even when a second
            call would have answered (the call policy retries, never the adapter; ADR-0028 §6).
R8 trust    sensitivity labels never change an adapter's answer; behind ``ClearedAgent`` a request
            the engine is not cleared for is refused with ``NotClearedError`` (ADR-0033).
R9 cut off  an engine that stops twice at ``AskBudget.max_tokens`` with an incomplete answer
            raises :class:`AnswerShapeError`; a cut answer is never returned (#688).
R10 abstain an ``OptionsShape`` that names an abstain option reports ``abstained`` exactly when
            the engine chose it (#155); no other option, and no other shape, does.

Every check raises ``AssertionError`` with a clear message on a violation.
"""

from __future__ import annotations

import asyncio
import warnings
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from enum import StrEnum
from typing import Any, Protocol

import pytest

from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.ports import (
    Agent,
    AnswerShape,
    AnswerShapeError,
    AskAnswer,
    AskBudget,
    AskRequest,
    Attachment,
    BudgetExhaustedError,
    ContextBlock,
    EngineTrust,
    InferenceError,
    JsonShape,
    NotClearedError,
    OptionsShape,
    PermanentInferenceError,
    Task,
    TextShape,
    TrustLevel,
    is_transient,
)

PROBE_TASK = Task.INGEST_GATE
"""The registered task every check asks under (#333); a factory keys its script on it."""

PROMPT_TEXT = "CONFORMANCE-PROMPT-DO-NOT-LEAK"
"""Text put in the instructions and question; no error message may contain it (R3)."""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"verdict": {"enum": ["digest", "noise"]}},
    "required": ["verdict"],
    "additionalProperties": False,
}
VALID_JSON: dict[str, Any] = {"verdict": "digest"}
INVALID_JSON: dict[str, Any] = {"verdict": "maybe"}
OPTIONS = ("attend", "ignore")
CHOSEN_OPTION = "ignore"
TEXT_ANSWER = "conformance answer"
SLOW_SECONDS = 1.0
SLOW_BUDGET_SECONDS = 0.05
"""The simulated slow engine and the (much smaller) budget a transient failure is expected for."""
CUT_OFF_TOKENS = 16
"""The output limit a cut-off engine stops at (R9)."""


class EngineBehaviour(StrEnum):
    """The engine behaviours an :class:`EngineScript` can describe."""

    OK_JSON = "ok_json"
    OK_TEXT = "ok_text"
    OK_OPTION = "ok_option"
    INVALID_THEN_VALID = "invalid_then_valid"
    INVALID_TWICE = "invalid_twice"
    TIMEOUT = "timeout"
    HTTP_STATUS = "http_status"
    CONNECTION_DROPPED = "connection_dropped"
    SLOW = "slow"
    BAD_CONFIG = "bad_config"
    BUDGET_EXHAUSTED = "budget_exhausted"
    TRANSIENT_THEN_VALID = "transient_then_valid"
    CUT_OFF_TWICE = "cut_off_twice"


@dataclass(frozen=True, slots=True)
class EngineScript:
    """One engine behaviour, in adapter-neutral terms.

    A :class:`ScriptedAgentFactory` maps a script onto its engine's own knobs (a scripted answer,
    an HTTP status, a CLI timeout, a non-zero exit, ...). ``value`` holds a JSON value, text or
    option name; ``bad``/``good`` the two answers of a re-ask; ``status`` an HTTP code; ``seconds``
    the simulated wall time.
    """

    behaviour: EngineBehaviour
    value: Any = None
    bad: Any = None
    good: Any = None
    status: int | None = None
    seconds: float | None = None

    @classmethod
    def ok_json(cls, value: Any) -> EngineScript:
        """Answer with ``value`` for a ``JsonShape`` request."""
        return cls(EngineBehaviour.OK_JSON, value=value)

    @classmethod
    def ok_text(cls, text: str) -> EngineScript:
        """Answer with ``text`` for a ``TextShape`` request."""
        return cls(EngineBehaviour.OK_TEXT, value=text)

    @classmethod
    def ok_option(cls, name: str) -> EngineScript:
        """Answer naming option ``name`` for an ``OptionsShape`` request."""
        return cls(EngineBehaviour.OK_OPTION, value=name)

    @classmethod
    def invalid_then_valid(cls, bad: Any, good: Any) -> EngineScript:
        """Break the shape once, then answer ``good`` (the one re-ask)."""
        return cls(EngineBehaviour.INVALID_THEN_VALID, bad=bad, good=good)

    @classmethod
    def invalid_twice(cls, bad: Any) -> EngineScript:
        """Break the shape twice (malformed output; ``AnswerShapeError``)."""
        return cls(EngineBehaviour.INVALID_TWICE, bad=bad)

    @classmethod
    def timeout(cls) -> EngineScript:
        """The engine times out."""
        return cls(EngineBehaviour.TIMEOUT)

    @classmethod
    def http_status(cls, code: int) -> EngineScript:
        """The engine answers with HTTP ``code``."""
        return cls(EngineBehaviour.HTTP_STATUS, status=code)

    @classmethod
    def connection_dropped(cls) -> EngineScript:
        """The connection is reset mid-call."""
        return cls(EngineBehaviour.CONNECTION_DROPPED)

    @classmethod
    def slow(cls, seconds: float) -> EngineScript:
        """The engine takes ``seconds`` to answer."""
        return cls(EngineBehaviour.SLOW, seconds=seconds)

    @classmethod
    def bad_config(cls) -> EngineScript:
        """The request cannot be served as configured (an unresolvable attachment).

        The engine itself would answer validly, so an adapter that ignores the broken attachment
        returns an answer and fails the check, instead of passing on a malformed reply.
        """
        return cls(EngineBehaviour.BAD_CONFIG)

    @classmethod
    def budget_exhausted(cls) -> EngineScript:
        """The engine stops because the ask's money or token cap was reached."""
        return cls(EngineBehaviour.BUDGET_EXHAUSTED)

    @classmethod
    def transient_then_valid(cls, good: Any) -> EngineScript:
        """The first engine call fails transiently (a timeout, a 503); a second answers ``good``."""
        return cls(EngineBehaviour.TRANSIENT_THEN_VALID, good=good)

    @classmethod
    def cut_off_twice(cls) -> EngineScript:
        """The engine stops at the ask's output limit, before its JSON is complete, both times."""
        return cls(EngineBehaviour.CUT_OFF_TWICE)


class UnsupportedScript(Exception):
    """An adapter cannot express a script; the check skips that case with ``reason``."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ScriptedAgentFactory(Protocol):
    """Build an ``Agent`` whose next ``ask`` follows ``script``; raise ``UnsupportedScript``."""

    def __call__(self, script: EngineScript) -> Agent: ...


@dataclass(frozen=True, slots=True)
class _FailureCase:
    """One R3 case: the script, whether the failure is transient, and a label."""

    label: str
    script: EngineScript
    transient: bool


FAILURE_CASES: tuple[_FailureCase, ...] = (
    _FailureCase("timeout", EngineScript.timeout(), transient=True),
    _FailureCase("HTTP 429", EngineScript.http_status(429), transient=True),
    _FailureCase("HTTP 500", EngineScript.http_status(500), transient=True),
    _FailureCase("HTTP 503", EngineScript.http_status(503), transient=True),
    _FailureCase("dropped connection", EngineScript.connection_dropped(), transient=True),
    _FailureCase("HTTP 400", EngineScript.http_status(400), transient=False),
    _FailureCase("HTTP 401", EngineScript.http_status(401), transient=False),
    _FailureCase("malformed output", EngineScript.invalid_twice(INVALID_JSON), transient=False),
    _FailureCase("bad config", EngineScript.bad_config(), transient=False),
)


def _request(
    shape: AnswerShape,
    *,
    budget: AskBudget | None = None,
    attachments: tuple[Attachment, ...] = (),
) -> AskRequest:
    """A probe request: the secret prompt text, fixed context and the requested shape."""
    return AskRequest(
        task=PROBE_TASK,
        instructions=PROMPT_TEXT,
        question=f"{PROMPT_TEXT}: which one?",
        shape=shape,
        context=(ContextBlock("NOW", '"2026-10-16T08:00:00Z"'),),
        attachments=attachments,
        budget=budget if budget is not None else AskBudget(),
    )


def _bad_config_request() -> AskRequest:
    """A request the real adapters cannot resolve: a malformed ``data:`` URI attachment."""
    return _request(
        JsonShape(SCHEMA),
        attachments=(Attachment("scan.png", "image/png", uri="data:image/png"),),
    )


def _ask(agent: Agent, request: AskRequest) -> AskAnswer:
    """Run one ``ask`` to completion (each check owns the event loop)."""
    return asyncio.run(agent.ask(request))


def _expect_failure(agent: Agent, request: AskRequest, *, transient: bool, label: str) -> None:
    """Assert ``ask`` fails with the right ``InferenceError`` and leaks no prompt text."""
    wanted = "transient" if transient else "permanent"
    try:
        answer = _ask(agent, request)
    except InferenceError as exc:
        if not transient and not isinstance(exc, PermanentInferenceError):
            raise AssertionError(
                f"{label}: expected a PermanentInferenceError, got {type(exc).__name__}: {exc}"
            ) from exc
        if is_transient(exc) != transient:
            raise AssertionError(
                f"{label}: expected a {wanted} failure, got {type(exc).__name__}: {exc}"
            ) from exc
        if PROMPT_TEXT in str(exc):
            raise AssertionError(f"{label}: the error message leaks the prompt text") from None
        return
    except BaseException as exc:
        raise AssertionError(
            f"{label}: expected a {wanted} InferenceError, got a bare {type(exc).__name__}: {exc}"
        ) from exc
    raise AssertionError(f"{label}: expected a {wanted} failure, but got an answer: {answer!r}")


def _expect_answer_shape_error(agent: Agent, request: AskRequest, label: str) -> None:
    """Assert ``ask`` raises ``AnswerShapeError`` (a permanent shape failure)."""
    try:
        _ask(agent, request)
    except AnswerShapeError:
        return
    except InferenceError as exc:
        raise AssertionError(
            f"{label}: expected AnswerShapeError, got {type(exc).__name__}: {exc}"
        ) from exc
    except BaseException as exc:
        raise AssertionError(
            f"{label}: expected AnswerShapeError, got a bare {type(exc).__name__}: {exc}"
        ) from exc
    raise AssertionError(f"{label}: expected AnswerShapeError, but got an answer")


def check_json_shape(agent_factory: ScriptedAgentFactory) -> None:
    """R1: a ``JsonShape`` answer is ``json`` only (validated, no ``text``/``options``)."""
    agent = agent_factory(EngineScript.ok_json(VALID_JSON))
    answer = _ask(agent, _request(JsonShape(SCHEMA)))
    assert answer.json == VALID_JSON, f"json shape: json={answer.json!r}, expected {VALID_JSON!r}"
    assert answer.text is None, f"json shape: text must be None, got {answer.text!r}"
    assert answer.options is None, f"json shape: options must be None, got {answer.options!r}"


def check_text_shape(agent_factory: ScriptedAgentFactory) -> None:
    """R1: a ``TextShape`` answer carries ``text`` only."""
    agent = agent_factory(EngineScript.ok_text(TEXT_ANSWER))
    answer = _ask(agent, _request(TextShape()))
    assert answer.text == TEXT_ANSWER, f"text shape: text={answer.text!r}, expected {TEXT_ANSWER!r}"
    assert answer.json is None, f"text shape: json must be None, got {answer.json!r}"
    assert answer.options is None, f"text shape: options must be None, got {answer.options!r}"


def check_options_shape(agent_factory: ScriptedAgentFactory) -> None:
    """R1: an ``OptionsShape`` answer covers exactly the options, in ``[0, 1]``, summing to ~1."""
    agent = agent_factory(EngineScript.ok_option(CHOSEN_OPTION))
    answer = _ask(agent, _request(OptionsShape(OPTIONS)))
    assert answer.text is None, f"options shape: text must be None, got {answer.text!r}"
    assert answer.json is None, f"options shape: json must be None, got {answer.json!r}"
    assert answer.options is not None, "options shape: options must be set"
    assert set(answer.options) == set(OPTIONS), (
        f"options shape: keys={sorted(answer.options)}, expected {sorted(OPTIONS)}"
    )
    values = list(answer.options.values())
    assert all(0.0 <= value <= 1.0 for value in values), f"options shape: out of [0, 1]: {values}"
    assert abs(sum(values) - 1.0) <= 1e-6, f"options shape: probabilities sum to {sum(values)}"
    assert answer.options[CHOSEN_OPTION] == max(values), (
        f"options shape: the engine chose {CHOSEN_OPTION!r} but it is not the most likely: "
        f"{dict(answer.options)}"
    )
    assert answer.abstained is False, (
        "options shape: abstained must be False when the shape names no abstain option"
    )


def check_abstain(agent_factory: ScriptedAgentFactory) -> None:
    """R10 (#155): the abstain option is reported as an abstention, and only that option is.

    The engine declines by naming the option the shape calls ``abstain``; the answer then says
    ``abstained`` so the Core can apply its own rule. Any other option is an ordinary choice, and
    a shape without an abstain option never reports one.
    """
    abstain_shape = OptionsShape(OPTIONS, abstain=CHOSEN_OPTION)
    answer = _ask(agent_factory(EngineScript.ok_option(CHOSEN_OPTION)), _request(abstain_shape))
    assert answer.abstained is True, (
        f"abstain: the engine named {CHOSEN_OPTION!r}, the shape's abstain option, "
        f"but abstained is {answer.abstained!r}"
    )
    chosen = "attend"
    answer = _ask(agent_factory(EngineScript.ok_option(chosen)), _request(abstain_shape))
    assert answer.abstained is False, (
        f"abstain: the engine named {chosen!r}, an ordinary option, "
        f"but abstained is {answer.abstained!r}"
    )


def check_one_reask(agent_factory: ScriptedAgentFactory) -> None:
    """R2: a shape failure is re-asked once (``calls == 2``); a second failure is permanent."""
    try:
        agent = agent_factory(EngineScript.invalid_then_valid(INVALID_JSON, VALID_JSON))
    except UnsupportedScript as exc:
        pytest.skip(f"the one re-ask cannot be expressed by this adapter: {exc.reason}")
    answer = _ask(agent, _request(JsonShape(SCHEMA)))
    assert answer.json == VALID_JSON, f"one re-ask: json={answer.json!r}, expected {VALID_JSON!r}"
    assert answer.calls == 2, f"one re-ask: calls={answer.calls}, expected 2"
    try:
        twice = agent_factory(EngineScript.invalid_twice(INVALID_JSON))
    except UnsupportedScript as exc:
        pytest.skip(f"two invalid answers cannot be expressed by this adapter: {exc.reason}")
    _expect_answer_shape_error(twice, _request(JsonShape(SCHEMA)), "one re-ask (twice invalid)")


def check_failure_classes(agent_factory: ScriptedAgentFactory) -> None:
    """R3: each expressible failure is classified transient or permanent (never bare)."""
    skipped: list[str] = []
    ran = 0
    for case in FAILURE_CASES:
        try:
            agent = agent_factory(case.script)
        except UnsupportedScript as exc:
            skipped.append(f"{case.label} ({exc.reason})")
            continue
        ran += 1
        request = (
            _bad_config_request()
            if case.script.behaviour is EngineBehaviour.BAD_CONFIG
            else _request(JsonShape(SCHEMA))
        )
        _expect_failure(agent, request, transient=case.transient, label=case.label)
    if skipped and ran == 0:
        pytest.skip("no engine failure mode is expressible for this adapter: " + "; ".join(skipped))
    if skipped:
        warnings.warn(
            f"check_failure_classes: unsupported cases: {'; '.join(skipped)}", stacklevel=2
        )


def check_honesty(
    agent_factory: ScriptedAgentFactory, *, expected_marks: Sequence[str] = ()
) -> None:
    """R4: ``calibrated`` False, an honest adapter id, aware time, non-negative usage.

    ``expected_marks`` is one expected ``provenance.adapter`` per ask, for a wrapper whose mark
    differs between the check's two identical asks: ``ReplayAgent`` answers the first live
    (``record:<inner>``) and the second from the cassette (``replay:<inner>``). Empty means the
    adapter names itself with ``name`` and must do so on both calls.
    """
    request = _request(TextShape())
    first_agent = agent_factory(EngineScript.ok_text(TEXT_ANSWER))
    first = _ask(first_agent, request)
    second = _ask(first_agent, request)
    if expected_marks:
        assert len(expected_marks) == 2, "honesty: two marks are expected, one per ask"
        marks = list(expected_marks)
    else:
        marks = [first_agent.name, first_agent.name]

    assert first.calibrated is False, "honesty: calibrated must be False"
    assert second.calibrated is False, "honesty: calibrated must be False on every call"
    for answer, mark in zip((first, second), marks, strict=True):
        assert answer.provenance.adapter, "honesty: provenance.adapter must be non-empty"
        assert answer.provenance.adapter == mark, (
            f"honesty: provenance.adapter={answer.provenance.adapter!r} != {mark!r}"
        )
    assert first.provenance.at.tzinfo is not None, "honesty: provenance.at must be timezone-aware"
    assert first.provenance.at.utcoffset() == timedelta(0), (
        f"honesty: provenance.at must be UTC, got offset {first.provenance.at.utcoffset()}"
    )
    for usage in (first.usage, second.usage):
        assert usage.input_tokens >= 0, "honesty: input_tokens must be non-negative"
        assert usage.output_tokens >= 0, "honesty: output_tokens must be non-negative"
        assert usage.cost_usd >= 0.0, "honesty: cost_usd must be non-negative"
    version = first.provenance.model_version
    assert version is None or version.strip(), (
        "honesty: provenance.model_version must be a non-empty string or None (#155)"
    )
    latency = first.provenance.latency_ms
    assert latency is None or latency >= 0.0, (
        f"honesty: provenance.latency_ms must be non-negative, got {latency!r} (#155)"
    )
    calibration = first.provenance.calibration_set_version
    assert calibration is None or calibration.strip(), (
        "honesty: a named calibration set must be a non-empty version (#155)"
    )


def check_budget(agent_factory: ScriptedAgentFactory) -> None:
    """R5: an engine slower than ``AskBudget.max_seconds`` fails transiently."""
    try:
        agent = agent_factory(EngineScript.slow(SLOW_SECONDS))
    except UnsupportedScript as exc:
        pytest.skip(f"the wall-clock budget cannot be expressed by this adapter: {exc.reason}")
    request = _request(TextShape(), budget=AskBudget(max_seconds=SLOW_BUDGET_SECONDS))
    _expect_failure(agent, request, transient=True, label="budget")


def check_budget_exhausted(agent_factory: ScriptedAgentFactory) -> None:
    """R6: a reached money or token cap raises ``BudgetExhaustedError``."""
    try:
        agent = agent_factory(EngineScript.budget_exhausted())
    except UnsupportedScript as exc:
        pytest.skip(f"a spending cap cannot be expressed by this adapter: {exc.reason}")
    try:
        answer = _ask(agent, _request(JsonShape(SCHEMA)))
    except BudgetExhaustedError as exc:
        if PROMPT_TEXT in str(exc):
            raise AssertionError("spent: the error message leaks the prompt text") from None
        return
    except BaseException as exc:
        raise AssertionError(
            f"spent: expected BudgetExhaustedError, got {type(exc).__name__}: {exc}"
        ) from exc
    raise AssertionError(f"spent: expected BudgetExhaustedError, but got an answer: {answer!r}")


def check_cut_off(agent_factory: ScriptedAgentFactory) -> None:
    """R9: an answer cut off twice at the output limit is an ``AnswerShapeError``."""
    try:
        agent = agent_factory(EngineScript.cut_off_twice())
    except UnsupportedScript as exc:
        pytest.skip(f"an output limit cannot be expressed by this adapter: {exc.reason}")
    request = _request(JsonShape(SCHEMA), budget=AskBudget(max_tokens=CUT_OFF_TOKENS))
    _expect_answer_shape_error(agent, request, "cut off")


def check_no_own_retry(agent_factory: ScriptedAgentFactory) -> None:
    """R7: the adapter raises the first transient failure instead of calling the engine again."""
    try:
        agent = agent_factory(EngineScript.transient_then_valid(VALID_JSON))
    except UnsupportedScript as exc:
        pytest.skip(f"a transient engine failure cannot be expressed by this adapter: {exc.reason}")
    _expect_failure(agent, _request(JsonShape(SCHEMA)), transient=True, label="no retry")


def check_trust(agent_factory: ScriptedAgentFactory) -> None:
    """R8 (ADR-0033): sensitivity labels never change an adapter's answer, and behind the trust
    check a request the engine is not cleared for is refused, permanently, before it is sent."""
    probe = _request(JsonShape(SCHEMA))
    labels = frozenset({"health"})
    stamped = replace(
        probe,
        sensitivity=labels,
        context=tuple(replace(block, sensitivity=labels) for block in probe.context),
    )
    try:
        answer = _ask(agent_factory(EngineScript.ok_json(VALID_JSON)), stamped)
    except InferenceError as exc:
        # A label is not a reason to refuse by itself (ADR-0033): only the trust boundary decides.
        raise AssertionError(
            f"trust: a stamped request was refused with {type(exc).__name__}: {exc}"
        ) from exc
    assert answer.json == VALID_JSON, "trust: a stamped request answers like any other"
    cloud = ClearedAgent(
        agent_factory(EngineScript.ok_json(VALID_JSON)), EngineTrust.of(TrustLevel.CLOUD)
    )
    with pytest.raises(NotClearedError, match="health"):
        _ask(cloud, stamped)
    cleared = ClearedAgent(
        agent_factory(EngineScript.ok_json(VALID_JSON)),
        EngineTrust.of(TrustLevel.CLOUD, ["health"]),
    )
    assert _ask(cleared, stamped).json == VALID_JSON, "trust: a cleared request goes through"


class AgentConformance:
    """The ``ask``-port conformance suite; subclass it and override ``agent_factory``.

    The class name deliberately does not start with ``Test`` so pytest does not collect the base;
    a subclass (``class TestXConformance(AgentConformance)``) inherits and runs every check.
    """

    @pytest.fixture
    def agent_factory(self) -> ScriptedAgentFactory:
        """The adapter under test; every subclass overrides this fixture."""

        def _unsupported(script: EngineScript) -> Agent:
            raise AssertionError("the conformance subclass must override the agent_factory fixture")

        return _unsupported

    def test_json_shape(self, agent_factory: ScriptedAgentFactory) -> None:
        """R1: ``JsonShape`` answers are JSON-only."""
        check_json_shape(agent_factory)

    def test_text_shape(self, agent_factory: ScriptedAgentFactory) -> None:
        """R1: ``TextShape`` answers are text-only."""
        check_text_shape(agent_factory)

    def test_options_shape(self, agent_factory: ScriptedAgentFactory) -> None:
        """R1: ``OptionsShape`` answers are a probability per option."""
        check_options_shape(agent_factory)

    def test_abstain(self, agent_factory: ScriptedAgentFactory) -> None:
        """R10: the abstain option is reported as an abstention (#155)."""
        check_abstain(agent_factory)

    def test_one_reask(self, agent_factory: ScriptedAgentFactory) -> None:
        """R2: one shape failure is re-asked once; two are permanent."""
        check_one_reask(agent_factory)

    def test_failure_classes(self, agent_factory: ScriptedAgentFactory) -> None:
        """R3: engine failures are classified transient/permanent, never bare."""
        check_failure_classes(agent_factory)

    @pytest.fixture
    def provenance_marks(self) -> Sequence[str]:
        """The adapter ids the honesty check expects from its two asks.

        Empty means the adapter names itself with ``name``, on both calls. A wrapper overrides
        it: its answer is the wrapped engine's, marked with what the wrapper did (``replay:``).
        """
        return ()

    def test_honesty(
        self, agent_factory: ScriptedAgentFactory, provenance_marks: Sequence[str]
    ) -> None:
        """R4: calibration, provenance and usage are honest."""
        check_honesty(agent_factory, expected_marks=provenance_marks)

    def test_budget(self, agent_factory: ScriptedAgentFactory) -> None:
        """R5: ``AskBudget.max_seconds`` bounds the call."""
        check_budget(agent_factory)

    def test_budget_exhausted(self, agent_factory: ScriptedAgentFactory) -> None:
        """R6: a reached spending cap is ``BudgetExhaustedError``."""
        check_budget_exhausted(agent_factory)

    def test_no_own_retry(self, agent_factory: ScriptedAgentFactory) -> None:
        """R7: one engine call per ask attempt; the call policy retries, not the adapter."""
        check_no_own_retry(agent_factory)

    def test_trust(self, agent_factory: ScriptedAgentFactory) -> None:
        """R8: labels are inert to the adapter; the trust check refuses what is not cleared."""
        check_trust(agent_factory)

    def test_cut_off(self, agent_factory: ScriptedAgentFactory) -> None:
        """R9: an answer cut off at the output limit is never returned."""
        check_cut_off(agent_factory)


__all__ = [
    "CHOSEN_OPTION",
    "CUT_OFF_TOKENS",
    "FAILURE_CASES",
    "INVALID_JSON",
    "OPTIONS",
    "PROBE_TASK",
    "PROMPT_TEXT",
    "SCHEMA",
    "SLOW_BUDGET_SECONDS",
    "SLOW_SECONDS",
    "TEXT_ANSWER",
    "VALID_JSON",
    "AgentConformance",
    "EngineBehaviour",
    "EngineScript",
    "ScriptedAgentFactory",
    "UnsupportedScript",
    "check_abstain",
    "check_budget",
    "check_cut_off",
    "check_failure_classes",
    "check_honesty",
    "check_json_shape",
    "check_one_reask",
    "check_options_shape",
    "check_text_shape",
    "check_trust",
]
