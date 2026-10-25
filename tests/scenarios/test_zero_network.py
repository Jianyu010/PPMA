"""No model, GitHub, HTTP or socket access from PR-CI evidence primitives."""

import socket
import urllib.request
from typing import NoReturn

import pytest

from tests.scenarios.judge import (
    PROMPT_VERSION,
    RUBRIC_VERSION,
    Rubric,
    build_request,
    verify_response,
)
from tests.scenarios.report import render_scenario, triage_templates
from tests.scenarios.test_vote import PIN, TODAY, case
from tests.scenarios.vote import DEFAULT_HARD_INVARIANTS, vote_case, vote_scenario


def test_every_offline_quality_primitive_is_zero_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Network functions explode even for valid judge/vote/report flows."""

    def network_forbidden(*args: object, **kwargs: object) -> NoReturn:
        raise AssertionError("CI quality proof attempted to access the network")

    with monkeypatch.context() as patch:
        patch.setattr(socket, "socket", network_forbidden)
        patch.setattr(socket, "create_connection", network_forbidden)
        patch.setattr(urllib.request, "urlopen", network_forbidden)

        rubric = Rubric(("Saturday 10:00",), ("court booked",), 0.8)
        request = build_request(rubric, "Saturday 10:00", model="judge-pinned")
        assert request["model"] == "judge-pinned"
        judged = verify_response(
            rubric,
            "Saturday 10:00",
            model="judge-pinned",
            response={
                "model": "judge-pinned",
                "rubric_version": RUBRIC_VERSION,
                "prompt_version": PROMPT_VERSION,
                "score": 0.95,
                "present_facts": ["Saturday 10:00"],
                "missing_facts": [],
                "forbidden_found": [],
                "ambiguous": False,
            },
        )
        assert judged.passed

        original = case("safe", (True, True, True))
        result = vote_case(original, PIN, tier="weekly", today=TODAY)
        summary = vote_scenario((result,), tier="weekly", expected_case_ids=(original.id,))
        report = render_scenario(
            summary,
            (original,),
            PIN,
            run_id="offline",
            expected_case_ids=(original.id,),
            required_invariants=DEFAULT_HARD_INVARIANTS,
            assessed_on=TODAY,
            tier="weekly",
        )
        assert report["verdict"] == "PASS"
        assert triage_templates("offline", summary) == []
