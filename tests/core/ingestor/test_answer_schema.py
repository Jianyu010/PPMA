"""Binding errors are observable shape failures before Core commit (#1672)."""

import json
from typing import Any

import jsonschema
import pytest

from ppma.core.asking import Asks
from ppma.core.ingestor.answer_schema import schema
from ppma.core.ingestor.answers import IntakeAnswer, JurisdictionAnswer
from ppma.core.surface.builtin_verbs import BUILTIN_VERBS
from ppma.hyper_agent.adapters.agents.llm_client import LLMClient
from ppma.hyper_agent.adapters.agents.openai_compat import OpenAIAgent
from tests.hyper_agent.adapters.agents.test_local_router import NOW, _router, _view


@pytest.mark.parametrize(
    "application",
    [
        {"verb": "observe", "args": {"confidence": 1}},
        {"verb": "observe", "args": {"record": True, "confidence": 1}},
        {"verb": "observe", "args": {"record": 2, "confidence": 1}},
        {"verb": "observe", "args": {"record": 0, "confidence": 1, "tier": "fact"}},
    ],
)
def test_unbound_or_out_of_range_applications_do_not_satisfy_the_ask(
    application: dict[str, Any],
) -> None:
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(
            {"apply": [application]}, schema(JurisdictionAnswer, BUILTIN_VERBS, records=2)
        )


def test_a_valid_binding_preserves_the_original_answer_and_carries_no_private_ids() -> None:
    shape = schema(JurisdictionAnswer, BUILTIN_VERBS, records=2)
    answer = {"apply": [{"verb": "observe", "args": {"record": 1, "confidence": 1}}]}
    jsonschema.validate(answer, shape)
    assert JurisdictionAnswer.model_validate(answer).apply[0].args["record"] == 1
    assert "entry_id" not in json.dumps(shape)  # no private entry-enumeration in fixed material


@pytest.mark.anyio
async def test_two_local_binding_failures_use_one_api_backup_before_any_commit() -> None:
    sends = {"local": 0, "api": 0}
    bad = {"apply": [{"verb": "observe", "args": {"confidence": 1}}]}
    good = {
        "records": [{"category": "fact", "text": "Synthetic fact.", "data": {}, "asserted": True}],
        "apply": [{"verb": "observe", "args": {"record": 0, "confidence": 1}}],
    }

    def agent(name: str, answer: dict[str, Any]) -> OpenAIAgent:
        def post(*_args: Any) -> dict[str, Any]:
            sends[name] += 1
            return {
                "model": name,
                "choices": [{"message": {"content": json.dumps(answer)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            }

        return OpenAIAgent(
            LLMClient(base_url="http://fake.invalid/v1", model=name, post=post), clock=lambda: NOW
        )

    router = _router(agent("api", good), agent("local", bad), _view(enabled=True, window=40960))
    parsed, raw = await Asks(router, clock=lambda: NOW).json(
        "ingest.intake",
        "Bind only offered verbs.",
        "Bind record 0.",
        IntakeAnswer,
        schema=schema(IntakeAnswer, BUILTIN_VERBS, records=1),
    )
    assert parsed.apply[0].args["record"] == 0
    assert sends == {"local": 2, "api": 1}
    assert raw.calls == 3


def test_unknown_applications_keep_the_tolerant_shape_for_isolated_core_rejection() -> None:
    jsonschema.validate({"apply": [{"verb": "unknown"}]}, schema(IntakeAnswer, BUILTIN_VERBS))


def test_claimed_authority_metadata_still_reaches_the_core_for_event_owned_provenance() -> None:
    jsonschema.validate(
        {
            "apply": [
                {
                    "verb": "observe",
                    "args": {"record": 0, "confidence": 1, "origin": "user", "source_app": "notes"},
                }
            ]
        },
        schema(IntakeAnswer, BUILTIN_VERBS),
    )
