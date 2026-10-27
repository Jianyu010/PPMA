"""The Core's mission framing and answer shape (#763, ADR-0028 decision 4)."""

import json

from ppma.core.mission_control.framing import MISSION_ANSWER_SCHEMA, MISSION_FRAMING
from ppma.hyper_agent.ports import MissionAnswer


def test_the_mission_framing_is_the_prompts_docs_text() -> None:
    """The framing is the Core's, and it says the two things a mission must know."""
    assert MISSION_FRAMING.strip()
    assert "proposal PPMA will review" in MISSION_FRAMING
    assert "Answer only with JSON in the requested shape." in MISSION_FRAMING


def test_the_answer_schema_is_the_shared_mission_answer_shape() -> None:
    """One contract: the Core advertises exactly the model every harness validates against."""
    assert MissionAnswer.model_json_schema() == MISSION_ANSWER_SCHEMA
    assert MISSION_ANSWER_SCHEMA["required"] == ["outcome"]
    assert set(MISSION_ANSWER_SCHEMA["properties"]) == {
        "outcome",
        "report",
        "evidence",
        "proposed",
        "report_for_worker",
        "handoff_note",
        "handoff_applied",
    }


def test_the_schema_is_plain_json() -> None:
    """It travels on the envelope and into a prompt, so it must survive a JSON round trip."""
    assert json.loads(json.dumps(MISSION_ANSWER_SCHEMA)) == MISSION_ANSWER_SCHEMA
