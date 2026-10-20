"""Tests for ``FakeAgent`` in ``ppma.hyper_agent.adapters.agents.fake``."""

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent, default_answer, minimal_instance
from ppma.hyper_agent.ports import (
    AnswerShapeError,
    AskAnswer,
    AskRequest,
    ContextBlock,
    JsonShape,
    ModelProvenance,
    OptionsShape,
    TextShape,
    TransientInferenceError,
    Usage,
)

FIXED_TIME = datetime(2026, 10, 16, 8, 0, 0, tzinfo=UTC)


def _fixed_clock() -> datetime:
    return FIXED_TIME


GATE_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"enum": ["digest", "noise"]},
        "categories": {"type": "array", "items": {"type": "string"}},
        "reason": {"type": "string"},
    },
    "required": ["verdict", "categories", "reason"],
    "additionalProperties": False,
}
EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "records": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "category": {"type": "string"},
                    "text": {"type": "string"},
                    "data": {"type": "object"},
                    "event_id": {"type": "string"},
                },
                "required": ["category", "text"],
            },
        },
        "other_categories": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["records", "other_categories"],
}
APPLY_SCHEMA = {
    "type": "object",
    "properties": {"apply": {"type": "array"}, "deviations": {"type": "array"}},
    "required": ["apply", "deviations"],
}
INTAKE_SCHEMA = {
    "type": "object",
    "properties": {
        "records": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "category": {"type": "string"},
                    "text": {"type": "string"},
                    "data": {"type": "object"},
                },
                "required": ["category", "text"],
            },
        },
        "other_categories": {"type": "array", "items": {"type": "string"}},
        "apply": {"type": "array"},
        "deviations": {"type": "array"},
    },
    "required": ["records", "other_categories", "apply", "deviations"],
}
CATEGORIES = json.dumps([{"name": "fact", "description": "a fact"}, {"name": "goal"}])


def _request(
    task: str = "ingest.gate",
    shape: TextShape | JsonShape | OptionsShape | None = None,
    context: tuple[ContextBlock, ...] = (),
) -> AskRequest:
    return AskRequest(
        task=task,
        instructions="i",
        question="q",
        shape=shape if shape is not None else JsonShape(GATE_SCHEMA),
        context=context,
    )


def _ask(agent: FakeAgent, request: AskRequest) -> AskAnswer:
    return asyncio.run(agent.ask(request))


# ---------------------------------------------------------------- defaults


def test_default_gate_digests_into_first_offered_category() -> None:
    agent = FakeAgent(clock=_fixed_clock)
    answer = _ask(agent, _request(context=(ContextBlock("CATEGORIES", CATEGORIES),)))
    assert answer.json == {
        "verdict": "digest",
        "categories": ["fact"],
        "reason": "fake agent: digest into the first offered category",
    }
    assert answer.provenance.adapter == "fake"
    assert answer.provenance.at == FIXED_TIME
    assert answer.calibrated is False
    assert answer.calls == 1
    assert answer.usage == Usage()
    assert agent.name == "fake"


def test_default_gate_without_categories_offers_none() -> None:
    answer = _ask(FakeAgent(), _request())
    assert answer.json is not None
    assert answer.json["categories"] == []


def test_default_extract_one_record_per_category_with_event_type() -> None:
    context = (
        ContextBlock("EVENT", '{"type": "diet.meal_logged", "message_id": "m1"}'),
        ContextBlock("CATEGORIES", CATEGORIES),
    )
    answer = _ask(FakeAgent(), _request("ingest.extract", JsonShape(EXTRACT_SCHEMA), context))
    assert answer.json == {
        "records": [
            {"category": "fact", "text": "diet.meal_logged", "data": {}},
            {"category": "goal", "text": "diet.meal_logged", "data": {}},
        ],
        "other_categories": [],
    }


def test_default_batch_extract_tags_event_ids() -> None:
    context = (
        ContextBlock("CHUNK", '[{"type": "a.x", "message_id": "m1"}, {"type": "b.y", "id": "m2"}]'),
        ContextBlock("CATEGORIES", '["fact"]'),
    )
    answer = _ask(FakeAgent(), _request("ingest.batch_extract", JsonShape(EXTRACT_SCHEMA), context))
    assert answer.json is not None
    assert [r["event_id"] for r in answer.json["records"]] == ["m1", "m2"]
    assert [r["text"] for r in answer.json["records"]] == ["a.x", "b.y"]


def test_default_intake_records_each_category_and_observes_it() -> None:
    """#858: the one user-event ask defaults to records like extract's plus observes like
    jurisdiction's."""
    context = (
        ContextBlock("EVENT", '{"type": "user.request", "message_id": "m1"}'),
        ContextBlock("CATEGORIES", CATEGORIES),
    )
    answer = _ask(FakeAgent(), _request("ingest.intake", JsonShape(INTAKE_SCHEMA), context))
    assert answer.json == {
        "records": [
            {"category": "fact", "text": "user.request", "data": {}},
            {"category": "goal", "text": "user.request", "data": {}},
        ],
        "other_categories": [],
        "apply": [
            {
                "verb": "observe",
                "args": {"record": 0, "confidence": 0.6},
                "reason": "fake agent: observe each record",
            },
            {
                "verb": "observe",
                "args": {"record": 1, "confidence": 0.6},
                "reason": "fake agent: observe each record",
            },
        ],
        "deviations": [],
    }


def test_default_jurisdiction_observes_each_record() -> None:
    context = (ContextBlock("RECORDS", '[{"category": "fact"}, {"category": "goal"}]'),)
    expected = {
        "apply": [
            {
                "verb": "observe",
                "args": {"record": 0, "confidence": 0.6},
                "reason": "fake agent: observe each record",
            },
            {
                "verb": "observe",
                "args": {"record": 1, "confidence": 0.6},
                "reason": "fake agent: observe each record",
            },
        ],
        "deviations": [],
        "unplaced": [],
    }
    answer = _ask(FakeAgent(), _request("ingest.jurisdiction", JsonShape(APPLY_SCHEMA), context))
    assert answer.json == expected
    burst = _ask(
        FakeAgent(), _request("ingest.burst_jurisdiction", JsonShape(APPLY_SCHEMA), context)
    )
    assert burst.json == expected, "a burst's default answer observes each record too (#859)"


def test_default_trim_commander_exit_check_and_mission() -> None:
    assert default_answer(_request("ingest.trim")) == {"apply": [], "deviations": []}
    commander = default_answer(_request("command.decide"))
    assert commander["commands"] == []
    assert commander["dispatch"] is None
    assert commander["silence"]
    assert default_answer(_request("command.exit_check"))["verdict"] == "let_go"
    mission = default_answer(_request("mission.run"))
    assert mission["outcome"] == "completed"
    assert mission["report"]


def test_default_text_and_options_shapes() -> None:
    assert _ask(FakeAgent(), _request("converse.reply", TextShape())).text == "ok"
    answer = _ask(FakeAgent(), _request("runtime.triage", OptionsShape(("attend", "ignore"))))
    assert answer.options == {"attend": 1.0, "ignore": 0.0}


def test_default_unknown_json_task_gets_a_minimal_instance() -> None:
    schema = {
        "$defs": {"Inner": {"type": "object", "properties": {"n": {"type": "integer"}}}},
        "type": "object",
        "properties": {
            "kind": {"enum": ["x", "y"]},
            "items": {"type": "array", "items": {"type": "string"}},
            "inner": {"$ref": "#/$defs/Inner"},
            "maybe": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "flag": {"type": "boolean"},
            "optional": {"type": "string"},
        },
        "required": ["kind", "items", "inner", "maybe", "flag"],
    }
    assert minimal_instance(schema) == {
        "kind": "x",
        "items": [],
        "inner": {},
        "maybe": "ok",
        "flag": False,
    }
    answer = _ask(FakeAgent(), _request("other.task", JsonShape(schema)))
    assert answer.json == minimal_instance(schema)


def test_custom_default_is_used() -> None:
    agent = FakeAgent(default=lambda request: {"verdict": "noise", "categories": [], "reason": "r"})
    assert _ask(agent, _request()).json == {"verdict": "noise", "categories": [], "reason": "r"}


# ---------------------------------------------------------------- scripts


def test_script_value_is_validated_and_requests_are_logged() -> None:
    agent = FakeAgent({"ingest.gate": {"verdict": "noise", "categories": [], "reason": "r"}})
    request = _request()
    answer = _ask(agent, request)
    assert answer.json == {"verdict": "noise", "categories": [], "reason": "r"}
    assert agent.requests == [request]


def test_script_bad_value_raises_answer_shape_error() -> None:
    agent = FakeAgent({"ingest.gate": {"verdict": "maybe"}})
    with pytest.raises(AnswerShapeError, match=r"\$\.verdict"):
        _ask(agent, _request())
    assert len(agent.requests) == 1


def test_script_str_is_parsed_per_shape() -> None:
    agent = FakeAgent(
        {
            "ingest.gate": '{"verdict": "noise", "categories": [], "reason": "r"}',
            "runtime.triage": " Ignore ",
            "converse.reply": "hello",
        }
    )
    assert _ask(agent, _request()).json == {"verdict": "noise", "categories": [], "reason": "r"}
    options = _ask(agent, _request("runtime.triage", OptionsShape(("attend", "ignore")))).options
    assert options == {"attend": 0.0, "ignore": 1.0}
    assert _ask(agent, _request("converse.reply", TextShape())).text == "hello"


def test_script_options_probabilities_mapping() -> None:
    agent = FakeAgent({"runtime.triage": {"attend": 3, "ignore": 1}})
    answer = _ask(agent, _request("runtime.triage", OptionsShape(("attend", "ignore"))))
    assert answer.options == {"attend": 0.75, "ignore": 0.25}
    bad = FakeAgent({"runtime.triage": {"other": 1}})
    with pytest.raises(AnswerShapeError, match="unknown option"):
        _ask(bad, _request("runtime.triage", OptionsShape(("attend", "ignore"))))


def test_script_ask_answer_is_returned_as_is() -> None:
    canned = AskAnswer(
        text="x",
        json=None,
        options=None,
        calibrated=True,
        provenance=ModelProvenance(adapter="canned", model=None, at=FIXED_TIME),
        usage=Usage(1, 1, 0.1),
        calls=3,
    )
    assert _ask(FakeAgent({"ingest.gate": canned}), _request()) is canned


def test_script_exception_instance_and_class_are_raised() -> None:
    agent = FakeAgent(
        {"ingest.gate": TransientInferenceError("boom"), "ingest.extract": AnswerShapeError}
    )
    with pytest.raises(TransientInferenceError, match="boom"):
        _ask(agent, _request())
    with pytest.raises(AnswerShapeError):
        _ask(agent, _request("ingest.extract"))


def test_script_callable_sees_the_request() -> None:
    def answer(request: AskRequest) -> dict[str, Any]:
        return {"verdict": "noise", "categories": [], "reason": request.question}

    assert _ask(FakeAgent({"ingest.gate": answer}), _request()).json == {
        "verdict": "noise",
        "categories": [],
        "reason": "q",
    }


def test_script_list_is_consumed_in_order_and_last_repeats() -> None:
    first = {"verdict": "noise", "categories": [], "reason": "1"}
    second = {"verdict": "digest", "categories": ["fact"], "reason": "2"}
    agent = FakeAgent({"ingest.gate": [first, second]})
    reasons = [_ask(agent, _request()).json["reason"] for _ in range(3)]  # type: ignore[index]
    assert reasons == ["1", "2", "2"]


def test_script_prefix_key_matches_dotted_tasks() -> None:
    agent = FakeAgent(
        {
            "ingest.": {"verdict": "noise", "categories": [], "reason": "prefix"},
            "ingest.gate": {"verdict": "noise", "categories": [], "reason": "exact"},
        }
    )
    assert _ask(agent, _request("ingest.gate")).json["reason"] == "exact"  # type: ignore[index]
    assert _ask(agent, _request("ingest.other")).json["reason"] == "prefix"  # type: ignore[index]
    assert _ask(agent, _request("command.decide", TextShape())).text == "ok"
