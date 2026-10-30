"""``AskHarness``: a mission is one ``mission.run`` ask; failures are proposals, not exceptions."""

import asyncio
import json
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ppma.core.mission_control.framing import MISSION_ANSWER_SCHEMA, MISSION_FRAMING
from ppma.hyper_agent.adapters.agents._render import render_body, shape_instruction
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.adapters.harnesses.ask import AskHarness
from ppma.hyper_agent.ports import (
    Budget,
    ContextItem,
    DispatchEnvelope,
    DispatchOutcome,
    EngineTrust,
    HistoryMessage,
    MissionAnswer,
    MoneyPolicy,
    TrustLevel,
    Usage,
)
from ppma.hyper_agent.ports.ask import JsonShape
from ppma.hyper_agent.ports.errors import (
    BudgetExhaustedError,
    InferenceError,
    NotClearedError,
    PermanentInferenceError,
    TransientInferenceError,
    UnverifiableBudgetError,
)
from ppma.missions.worker import run_dispatch

NOW = datetime(2026, 10, 16, 9, 0, tzinfo=UTC)


def _clock() -> datetime:
    return NOW


def _envelope(tmp_path: Path, seconds: int = 60) -> DispatchEnvelope:
    return DispatchEnvelope(
        dispatch_id="d-1",
        goal="Find out whether the night's heart rate is a concern",
        completion_criteria=("a verdict",),
        context=(ContextItem(ref="context", content="HR 110 at 02:14"),),
        tool_scope=("health.schedule_ecg",),
        budget=Budget(max_wall_seconds=seconds, max_tokens=5000),
        deadline=NOW,
        stop_conditions=(),
        workspace=tmp_path,
        instructions=MISSION_FRAMING,
        answer_schema=MISSION_ANSWER_SCHEMA,
    )


def test_mission_answer_becomes_a_proposal(tmp_path: Path) -> None:
    agent = FakeAgent(
        {
            "mission.run": {
                "outcome": "completed",
                "report": "Likely benign; monitor for 3 days.",
                "evidence": ["one reading"],
                "proposed": {
                    "commands": [
                        {"target": "health", "type": "health.schedule_ecg", "args": {"n": 3}}
                    ],
                    "plan": {"ends": "2026-10-19T09:00:00+00:00", "steps": []},
                },
            }
        },
        clock=_clock,
    )
    result = asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path)))

    assert result.outcome is DispatchOutcome.COMPLETED
    assert result.report.startswith("Likely benign")
    assert result.evidence == ("one reading",)
    assert result.proposed_delta is not None
    assert result.proposed_delta["commands"][0]["type"] == "health.schedule_ecg"
    assert result.provenance.adapter == "ask:fake"
    request = agent.requests[-1]
    assert request.task == "mission.run"
    assert [block.label for block in request.context] == [
        "NOW",
        "GOAL",
        "CONTEXT",
        "COMPLETION",
        "DEADLINE",
        "EFFECTS",
    ]
    assert request.budget.max_seconds == 60.0
    assert request.budget.max_tokens == 5000


def test_the_core_supplies_the_framing_and_the_harness_renders_it_verbatim(
    tmp_path: Path,
) -> None:
    """ADR-0028 decision 4 (#763): the adapter holds no task text of its own."""
    agent = FakeAgent({"mission.run": {"outcome": "completed", "report": "ok"}}, clock=_clock)
    envelope = replace(_envelope(tmp_path), instructions="CORE-FRAMING-MARKER")
    asyncio.run(AskHarness(agent, clock=_clock).run(envelope))

    (request,) = agent.requests
    assert request.instructions == "CORE-FRAMING-MARKER"


def test_the_core_supplies_the_answer_schema_and_the_harness_advertises_it(
    tmp_path: Path,
) -> None:
    """ADR-0028 decision 4 (#763): the Core's answer contract, not the adapter's, is asked for."""
    schema = {
        "type": "object",
        "properties": {"outcome": {"enum": ["completed", "failed", "stopped"]}},
        "required": ["outcome"],
    }
    agent = FakeAgent({"mission.run": {"outcome": "completed", "report": "ok"}}, clock=_clock)
    envelope = replace(_envelope(tmp_path), answer_schema=schema)
    asyncio.run(AskHarness(agent, clock=_clock).run(envelope))

    (request,) = agent.requests
    assert isinstance(request.shape, JsonShape)
    assert request.shape.schema == schema


def test_the_advertised_schema_is_a_copy_no_one_can_corrupt(tmp_path: Path) -> None:
    """#763 review F1: the Core's schema is process-wide, so a harness extends a copy of it.

    A harness or engine adapter that adds a field or rewrites one in the advertised schema must
    not change what the Core publishes, nor what the next mission is asked for.
    """
    agent = FakeAgent({"mission.run": {"outcome": "completed", "report": "ok"}}, clock=_clock)

    def run_once() -> Mapping[str, Any]:
        envelope = _envelope(tmp_path)
        asyncio.run(AskHarness(agent, clock=_clock).run(envelope))
        (request,) = agent.requests[-1:]
        assert isinstance(request.shape, JsonShape)
        return request.shape.schema

    advertised = run_once()
    properties = advertised["properties"]
    assert isinstance(properties, dict)
    properties["injected"] = {"type": "string"}
    nested = properties["outcome"]
    assert isinstance(nested, dict)
    nested["type"] = "string"

    assert "injected" not in MISSION_ANSWER_SCHEMA["properties"]
    assert "injected" not in run_once()["properties"]


def test_a_mission_without_the_cores_framing_fails_closed(tmp_path: Path) -> None:
    """A harness never invents the task text the Core owns: an unframed mission is a failure."""
    agent = FakeAgent({"mission.run": {"outcome": "completed", "report": "ok"}}, clock=_clock)
    envelope = replace(_envelope(tmp_path), instructions="  ")
    result = asyncio.run(AskHarness(agent, clock=_clock).run(envelope))

    assert result.outcome is DispatchOutcome.FAILED
    assert "no instructions" in result.log
    assert agent.requests == []


def test_stop_conditions_reach_the_request_as_advice(tmp_path: Path) -> None:
    """#763: a non-empty stop condition is rendered, not silently dropped.

    It is advisory text: the deadline and the budget remain the enforced controls.
    """
    agent = FakeAgent({"mission.run": {"outcome": "completed", "report": "ok"}}, clock=_clock)
    envelope = replace(_envelope(tmp_path), stop_conditions=("the sensor is unreachable",))
    asyncio.run(AskHarness(agent, clock=_clock).run(envelope))

    request = agent.requests[-1]
    labels = [block.label for block in request.context]
    assert labels.index("STOP") == labels.index("COMPLETION") + 1
    stop = next(block for block in request.context if block.label == "STOP")
    assert json.loads(stop.content) == ["the sensor is unreachable"]
    assert request.deadline is not None


def test_app_tools_are_effects_to_propose_never_callable_tools(tmp_path: Path) -> None:
    """#693: a mission cannot call an app's tools (invariant 4); it proposes them as commands.

    Offering them as ``tools`` made the agent look for functions it did not have and report
    ``failed`` over a finished deliverable.
    """
    agent = FakeAgent({"mission.run": {"outcome": "completed", "report": "ok"}}, clock=_clock)
    asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path)))

    request = agent.requests[-1]
    assert request.tools == ()
    effects = next(block for block in request.context if block.label == "EFFECTS")
    assert json.loads(effects.content) == ["health.schedule_ecg"]
    assert "not functions you can call" in request.instructions
    assert "proposed.commands" in request.instructions
    assert '"completed"' in request.instructions


def test_no_tool_scope_means_no_effects_block(tmp_path: Path) -> None:
    agent = FakeAgent({"mission.run": {"outcome": "completed", "report": "ok"}}, clock=_clock)
    envelope = replace(_envelope(tmp_path), tool_scope=())
    asyncio.run(AskHarness(agent, clock=_clock).run(envelope))

    assert "EFFECTS" not in [block.label for block in agent.requests[-1].context]


def test_permanent_failure_is_a_failed_proposal(tmp_path: Path) -> None:
    agent = FakeAgent({"mission.run": PermanentInferenceError("boom")}, clock=_clock)
    result = asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path)))
    assert result.outcome is DispatchOutcome.FAILED
    assert "boom" in result.log
    assert result.proposed_delta is None


@pytest.mark.parametrize(
    ("outcome", "error"),
    [
        (DispatchOutcome.FAILED, PermanentInferenceError("boom")),
        (DispatchOutcome.BUDGET_EXCEEDED, BudgetExhaustedError("spent")),
    ],
)
def test_a_failed_ask_keeps_the_usage_the_engine_reported(
    tmp_path: Path, outcome: DispatchOutcome, error: InferenceError
) -> None:
    """#2115: tokens a failed ask spent are the result's, not silently zero.

    Every engine failure this harness turns into a proposal carries what the engine said it spent
    before it failed. Dropping it made a dispatch that burned several attempts inside its wall
    budget read as free to per-dispatch accounting, while the money ledger — which settles at the
    engine edge — disagreed. An error whose ``calls == 0`` never reached an engine, so it is not
    one of these: a figure on it would be a claim about a send that never happened (#2118 F2).
    """
    error.usage = Usage(input_tokens=120, output_tokens=30)
    agent = FakeAgent({"mission.run": error}, clock=_clock)
    result = asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path)))

    assert result.outcome is outcome
    assert (result.usage.input_tokens, result.usage.output_tokens) == (120, 30)
    assert "120 input and 30 output tokens before the failure" in result.log
    assert result.provenance.model is None, "a failure names no engine identity (#2115)"


def test_a_failure_whose_engine_reported_no_usage_says_so(tmp_path: Path) -> None:
    """``Usage()`` is the port's "nobody said", never a measured zero (#2115)."""
    agent = FakeAgent({"mission.run": PermanentInferenceError("boom")}, clock=_clock)
    result = asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path)))

    assert result.usage == Usage()
    assert result.usage.cost_known is False
    assert "the engine reported no usage for this failure" in result.log


def test_a_refusal_before_egress_adds_no_usage_note(tmp_path: Path) -> None:
    """A trust refusal asked nothing, so the log must not say an engine reported a figure.

    ``calls == 0`` is the port's "nothing was sent" (a trust refusal, an unverifiable cap, a
    preflight budget). Saying "the engine reported no usage" beside it tells an operator the
    opposite of what happened (#2118 review F2).
    """
    refusal = NotClearedError(
        "the engine is not cleared for personal",
        engine="cloud",
        level="cloud",
        missing=frozenset({"personal"}),
        task="mission.run",
    )
    agent = FakeAgent({"mission.run": refusal}, clock=_clock)
    result = asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path)))

    assert result.outcome is DispatchOutcome.FAILED
    assert result.usage == Usage()
    assert result.log == f"NotClearedError: {refusal}"
    assert "usage" not in result.log


def test_a_failure_whose_usage_is_the_unknown_zero_says_no_usage(tmp_path: Path) -> None:
    """``Usage()`` on the error is still "nobody said", never a measured zero (#2118 review F2)."""
    error = PermanentInferenceError("boom")
    error.usage = Usage()
    agent = FakeAgent({"mission.run": error}, clock=_clock)
    result = asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path)))

    assert result.usage == Usage()
    assert "the engine reported no usage for this failure" in result.log
    assert "0 input and 0 output tokens" not in result.log


def test_a_failure_that_never_asked_adds_no_usage_note(tmp_path: Path) -> None:
    """A spent wall budget asks nothing, so no figure is missing and the log says nothing."""
    agent = FakeAgent(clock=_clock)
    result = asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path, seconds=0)))
    assert result.log == "dispatch budget is spent"
    assert result.usage == Usage()


@pytest.mark.parametrize("calls", [0, 1])
def test_explicit_budget_refusal_is_not_a_generic_failure(tmp_path: Path, calls: int) -> None:
    """Preflight and post-egress budget refusals need one outcome for the Core."""
    error = BudgetExhaustedError("ask cost budget exhausted")
    error.calls = calls
    agent = FakeAgent({"mission.run": error}, clock=_clock)
    result = asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path)))

    assert result.outcome is DispatchOutcome.BUDGET_EXCEEDED
    assert "BudgetExhaustedError: ask cost budget exhausted" in result.log
    assert result.proposed_delta is None
    assert result.report == ""
    assert result.evidence == ()
    assert result.artifacts == ()
    assert agent.requests[-1].task == "mission.run"


def test_unverifiable_hard_cap_is_failed_not_budget_exceeded(tmp_path: Path) -> None:
    """F3: unsupported hard-money capability never masquerades as exhausted spend."""
    error = UnverifiableBudgetError("cannot verify provider cap; nothing was sent")
    agent = FakeAgent({"mission.run": error}, clock=_clock)
    envelope = replace(
        _envelope(tmp_path),
        deadline=None,  # Run the refusal path, not the fixed-date timeout path.
        budget=Budget(max_wall_seconds=60, max_cost_usd=0.01),
    )
    result = asyncio.run(run_dispatch(AskHarness(agent, clock=_clock), envelope))
    assert error.calls == 0
    assert result.outcome is DispatchOutcome.FAILED
    assert "UnverifiableBudgetError" in result.log
    assert "nothing was sent" in result.log
    assert result.proposed_delta is None
    assert result.artifacts == ()


def test_budget_refusal_survives_the_dispatch_worker(tmp_path: Path) -> None:
    """The worker must not turn a typed budget refusal back into FAILED/TIMED_OUT."""
    agent = FakeAgent({"mission.run": BudgetExhaustedError("max tokens reached")}, clock=_clock)
    harness = AskHarness(agent, clock=_clock)
    envelope = replace(_envelope(tmp_path), deadline=None)
    result = asyncio.run(run_dispatch(harness, envelope))

    assert result.outcome is DispatchOutcome.BUDGET_EXCEEDED
    assert "max tokens reached" in result.log
    assert result.proposed_delta is None
    assert result.artifacts == ()


def test_answer_that_does_not_fit_is_failed(tmp_path: Path) -> None:
    agent = FakeAgent({"mission.run": lambda request: {"outcome": "done"}}, clock=_clock)
    result = asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path)))
    assert result.outcome is DispatchOutcome.FAILED


def test_transient_failure_propagates(tmp_path: Path) -> None:
    agent = FakeAgent({"mission.run": TransientInferenceError("429")}, clock=_clock)
    with pytest.raises(TransientInferenceError):
        asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path)))


def test_spent_budget_times_out_without_asking(tmp_path: Path) -> None:
    agent = FakeAgent(clock=_clock)
    result = asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path, seconds=0)))
    assert result.outcome is DispatchOutcome.TIMED_OUT
    assert agent.requests == []


def test_an_envelope_its_engine_is_not_cleared_for_fails_unsent(tmp_path: Path) -> None:
    """ADR-0033: the mission ask carries the envelope's labels; a cloud engine cleared for none
    refuses it, and the refusal comes back as a failed proposal naming it."""
    engine = FakeAgent(clock=_clock)
    agent = ClearedAgent(engine, EngineTrust.of(TrustLevel.CLOUD))
    envelope = replace(_envelope(tmp_path), sensitivity=frozenset({"health"}))
    result = asyncio.run(AskHarness(agent, clock=_clock).run(envelope))
    assert result.outcome is DispatchOutcome.FAILED
    assert "NotClearedError" in result.log
    assert "not cleared for health" in result.log
    assert engine.requests == []
    cleared = ClearedAgent(engine, EngineTrust.of(TrustLevel.CLOUD, ["health"]))
    asyncio.run(AskHarness(cleared, clock=_clock).run(envelope))
    assert engine.requests[0].sensitivity == frozenset({"health"})


# ------------------------------------------------------- transcript (#913, ADR-0041 point 9)


def test_without_a_transcript_the_request_is_the_fresh_missions(tmp_path: Path) -> None:
    agent = FakeAgent()
    asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path)))
    (request,) = agent.requests
    assert request.history == ()
    assert [block.label for block in request.context] == [
        "NOW",
        "GOAL",
        "CONTEXT",
        "COMPLETION",
        "DEADLINE",
        "EFFECTS",
    ]
    assert "### EFFECTS" not in request.instructions


def test_a_transcript_replays_after_the_framing_with_now_last(tmp_path: Path) -> None:
    transcript = (
        HistoryMessage("user", "base", sensitivity=frozenset({"general"})),
        HistoryMessage("assistant", "report", sensitivity=frozenset({"general"})),
        HistoryMessage("user", "verdict: accepted", sensitivity=frozenset({"general"})),
    )
    agent = FakeAgent()
    envelope = replace(_envelope(tmp_path), transcript=transcript)
    asyncio.run(AskHarness(agent, clock=_clock).run(envelope))
    (request,) = agent.requests
    assert request.history == transcript
    assert '### EFFECTS\n["health.schedule_ecg"]' in request.instructions
    assert request.instructions.endswith(shape_instruction(request))
    assert [block.label for block in request.context] == [
        "GOAL",
        "CONTEXT",
        "COMPLETION",
        "DEADLINE",
        "NOW",
    ]


def test_with_a_transcript_the_answer_schema_rides_in_the_instructions(tmp_path: Path) -> None:
    """#1009: the schema is identical for every mission, so with a transcript it joins EFFECTS
    in the stable instructions and the kept input is only the mission's own sections."""
    agent = FakeAgent({"mission.run": {"outcome": "completed", "report": "ok"}}, clock=_clock)
    envelope = replace(_envelope(tmp_path), transcript=(HistoryMessage("user", "base"),))
    result = asyncio.run(AskHarness(agent, clock=_clock).run(envelope))
    (request,) = agent.requests
    assert request.shape_in_instructions is True
    assert '"report_for_worker"' in request.instructions
    assert result.sent_input is not None
    assert '"report_for_worker"' not in result.sent_input
    assert result.sent_input.endswith(
        "Answer with JSON matching the schema in the instructions, and nothing else."
    )
    assert len(result.sent_input) < 1000


def test_without_a_transcript_the_schema_stays_in_the_body(tmp_path: Path) -> None:
    """A fresh mission renders exactly as before: the schema in the body, the flag off."""
    agent = FakeAgent({"mission.run": {"outcome": "completed", "report": "ok"}}, clock=_clock)
    result = asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path)))
    (request,) = agent.requests
    assert request.shape_in_instructions is False
    assert '"report_for_worker"' not in request.instructions
    assert result.sent_input is not None
    assert '"report_for_worker"' in result.sent_input


def test_the_stable_prefix_does_not_depend_on_the_newest_input(tmp_path: Path) -> None:
    """The instructions and the replayed transcript are byte-identical across inputs."""
    agent = FakeAgent()
    harness = AskHarness(agent, clock=_clock)
    first = replace(_envelope(tmp_path), transcript=(HistoryMessage("user", "base"),))
    second = replace(
        first,
        goal="Another input",
        transcript=(*first.transcript, HistoryMessage("assistant", "report")),
    )
    asyncio.run(harness.run(first))
    asyncio.run(harness.run(second))
    one, two = agent.requests
    assert one.instructions == two.instructions
    assert two.history[: len(one.history)] == one.history


# ---------------------------------------------------- the input kept (#1009, ADR-0041 A.1)


def test_the_result_carries_the_body_the_agent_was_sent(tmp_path: Path) -> None:
    """#1009: ``sent_input`` is the exact text of the request's last user message — the
    rendered body, ``NOW`` included — so a Worker keeps it verbatim and the next mission's
    request extends this one."""
    agent = FakeAgent({"mission.run": {"outcome": "completed", "report": "ok"}}, clock=_clock)
    result = asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path)))
    (request,) = agent.requests
    assert result.sent_input == render_body(request)
    assert "### NOW" in result.sent_input
    assert "### QUESTION" in result.sent_input


def test_the_sent_input_is_the_body_with_a_transcript_too(tmp_path: Path) -> None:
    """With a transcript the body is the same text, ``NOW`` last; the field still carries it."""
    agent = FakeAgent({"mission.run": {"outcome": "completed", "report": "ok"}}, clock=_clock)
    envelope = replace(_envelope(tmp_path), transcript=(HistoryMessage("user", "base"),))
    result = asyncio.run(AskHarness(agent, clock=_clock).run(envelope))
    (request,) = agent.requests
    assert result.sent_input == render_body(request)
    assert result.sent_input.index("### NOW") > result.sent_input.index("### GOAL")


def test_a_spent_budget_before_any_request_has_no_sent_input(tmp_path: Path) -> None:
    agent = FakeAgent(clock=_clock)
    result = asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path, seconds=0)))
    assert result.outcome is DispatchOutcome.TIMED_OUT
    assert result.sent_input is None


def test_a_failure_after_the_request_keeps_the_sent_input(tmp_path: Path) -> None:
    agent = FakeAgent({"mission.run": PermanentInferenceError("boom")}, clock=_clock)
    result = asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path)))
    assert result.outcome is DispatchOutcome.FAILED
    (request,) = agent.requests
    assert result.sent_input == render_body(request)


def test_a_budget_refusal_before_egress_has_no_sent_input(tmp_path: Path) -> None:
    error = BudgetExhaustedError("preflight: nothing was sent")
    error.calls = 0
    agent = FakeAgent({"mission.run": error}, clock=_clock)
    result = asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path)))
    assert result.outcome is DispatchOutcome.BUDGET_EXCEEDED
    assert result.sent_input is None


def test_a_transcript_the_engine_is_not_cleared_for_fails_unsent(tmp_path: Path) -> None:
    engine = FakeAgent()
    agent = ClearedAgent(engine, EngineTrust.of(TrustLevel.APPROVED_CLOUD))
    envelope = replace(
        _envelope(tmp_path),
        sensitivity=frozenset({"personal"}),
        transcript=(HistoryMessage("user", "BP 150/95", sensitivity=frozenset({"health"})),),
    )
    result = asyncio.run(AskHarness(agent, clock=_clock).run(envelope))
    assert result.outcome is DispatchOutcome.FAILED
    assert "NotClearedError" in result.log
    assert engine.requests == []
    assert result.sent_input is None, "a refused request was never sent (#1020 F1)"


def test_the_worker_fields_reach_the_result(tmp_path: Path) -> None:
    """ADR-0041 point 2 (#914): the framing asks for the report, the note and whether earlier
    work applied, and the result carries them as proposals."""
    agent = FakeAgent(
        {
            "mission.run": {
                "outcome": "completed",
                "report": "Likely benign.",
                "report_for_worker": " Read one reading; benign. ",
                "handoff_note": "Recheck on Friday.",
                "handoff_applied": False,
            }
        },
        clock=_clock,
    )
    result = asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path)))
    assert result.report_for_worker == "Read one reading; benign."
    assert result.handoff_note == "Recheck on Friday."
    assert result.handoff_applied is False
    request = agent.requests[-1]
    assert isinstance(request.shape, JsonShape)
    for field in ("report_for_worker", "handoff_note", "handoff_applied"):
        assert field in request.instructions
        assert field in json.dumps(request.shape.schema)


def test_an_answer_without_the_worker_fields_still_fits(tmp_path: Path) -> None:
    agent = FakeAgent(
        {"mission.run": {"outcome": "completed", "report": "Done.", "handoff_note": "  "}},
        clock=_clock,
    )
    result = asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path)))
    assert result.outcome is DispatchOutcome.COMPLETED
    assert result.report_for_worker is None
    assert result.handoff_note is None
    assert result.handoff_applied is None


@pytest.mark.parametrize(
    ("given", "applied"),
    [("true", True), (" False ", False), ("null", None), ("unknown", None)],
)
def test_an_unreadable_worker_field_never_fails_the_answer(
    tmp_path: Path, given: object, applied: bool | None
) -> None:
    """#914 F1: the Worker fields read as not given rather than failing a good mission."""
    agent = FakeAgent(
        {
            "mission.run": {
                "outcome": "completed",
                "report": "Done.",
                "handoff_applied": given,
            }
        },
        clock=_clock,
    )
    result = asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path)))
    assert result.outcome is DispatchOutcome.COMPLETED
    assert result.report == "Done."
    assert result.handoff_applied is applied


def test_a_worker_field_of_the_wrong_type_reads_as_not_given() -> None:
    parsed = MissionAnswer.model_validate(
        {
            "outcome": "completed",
            "report_for_worker": 42,
            "handoff_note": ["a", "list"],
            "handoff_applied": 1,
        }
    )
    assert parsed.report_for_worker is None
    assert parsed.handoff_note is None
    assert parsed.handoff_applied is None


def test_a_long_handoff_is_cut_to_two_hundred_words(tmp_path: Path) -> None:
    """#914 F2: a Worker replays the note into every later mission, so its bound is enforced."""
    long = " ".join(f"w{i}" for i in range(500))
    agent = FakeAgent(
        {"mission.run": {"outcome": "completed", "report": "Done.", "handoff_note": long}},
        clock=_clock,
    )
    result = asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path)))
    assert result.handoff_note is not None
    words = result.handoff_note.split()
    assert words[:200] == long.split()[:200]
    assert words[200:] == ["…"]


def test_a_long_unspaced_handoff_is_cut_by_characters(tmp_path: Path) -> None:
    """#945 F3: one whitespace-free run is one word; the character cap still bounds it."""
    blob = "x" * 10_000
    agent = FakeAgent(
        {"mission.run": {"outcome": "completed", "report": "Done.", "report_for_worker": blob}},
        clock=_clock,
    )
    result = asyncio.run(AskHarness(agent, clock=_clock).run(_envelope(tmp_path)))
    assert result.report_for_worker == "x" * 2000 + " …"


# ------------------------------------------------------- the dispatch's money (#157 B2/B4)

POLICY = MoneyPolicy(daily_ceiling_micro_usd=2_000_000, attempt_ceiling_micro_usd=20_000)


def _paid(tmp_path: Path) -> DispatchEnvelope:
    """The envelope a paid dispatch runs under: the Core's Space, and its own cost cap."""
    return replace(
        _envelope(tmp_path),
        space="owner-space",
        budget=Budget(max_wall_seconds=60, max_tokens=5000, max_cost_usd=0.25),
    )


def test_a_harness_with_the_owner_s_policy_stamps_the_dispatch_s_terms(tmp_path: Path) -> None:
    """The Core's Space and Dispatch are the ledger's keys, its cap the dispatch ceiling."""
    agent = FakeAgent({"mission.run": {"outcome": "completed", "report": "ok"}}, clock=_clock)
    asyncio.run(AskHarness(agent, clock=_clock, money=POLICY).run(_paid(tmp_path)))
    (request,) = agent.requests
    assert request.money is not None, "a paid mission must carry its admission (#157 B3)"
    assert (request.money.space, request.money.dispatch_id) == ("owner-space", "d-1")
    assert request.money.daily_ceiling_micro_usd == 2_000_000
    assert request.money.dispatch_ceiling_micro_usd == 250_000, "the Core's own cap, in micro-USD"
    assert request.money.attempt_prefix == "owner-space:d-1"


def test_a_harness_without_a_policy_stamps_no_money(tmp_path: Path) -> None:
    """An unconfigured deployment reserves nothing; the capped ask is still refused at egress."""
    agent = FakeAgent({"mission.run": {"outcome": "completed", "report": "ok"}}, clock=_clock)
    asyncio.run(AskHarness(agent, clock=_clock).run(_paid(tmp_path)))
    (request,) = agent.requests
    assert request.money is None


def test_a_dispatch_that_names_no_space_is_admitted_by_nothing(tmp_path: Path) -> None:
    """A ledger key nobody holds would be a charge the owner cannot find, so it is not minted."""
    agent = FakeAgent({"mission.run": {"outcome": "completed", "report": "ok"}}, clock=_clock)
    asyncio.run(AskHarness(agent, clock=_clock, money=POLICY).run(_envelope(tmp_path)))
    (request,) = agent.requests
    assert request.money is None, "the default envelope names no Space"
