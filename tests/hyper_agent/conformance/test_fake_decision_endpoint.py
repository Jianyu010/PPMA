"""The fake engine's typed-decision route, offline and loopback-only (#161).

A typed decision is one option out of the request's own list, never free text. These tests check
the fixture's contract on a real socket: a scripted option must be offered, a reply that names
none or names an option the request did not offer is refused, and a malformed probe consumes no
scripted reply.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

import pytest

from tests.hyper_agent.conformance.fake_http_engine import EngineReply, fake_http_engine

OPTIONS = ["attend", "ignore"]


def _post(base_url: str, path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """POST one JSON body to the loopback server and return ``(status, body)``."""
    request = urllib.request.Request(
        f"{base_url}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        try:
            return error.code, {"code": error.code}
        finally:
            error.close()


def _decision_payload(options: list[str] | None = OPTIONS) -> dict[str, Any]:
    payload: dict[str, Any] = {"question": "which one?", "context": []}
    if options is not None:
        payload["options"] = options
    return payload


def test_a_scripted_option_answers_the_decision() -> None:
    """The offered option comes back typed, uncalibrated, with the engine's identity."""
    with fake_http_engine([EngineReply(option="attend")]) as engine:
        status, body = _post(engine.base_url, "/decide", _decision_payload())
        assert status == 200
        assert body["option"] == "attend"
        assert body["calibrated"] is False
        assert body["model"] == "fake-conformance-model"
        assert engine.calls == 1
        assert len(engine.requests) == 1


def test_every_offered_option_can_be_answered() -> None:
    """The fixture is not biased to one option: the script decides."""
    with fake_http_engine([EngineReply(option="attend"), EngineReply(option="ignore")]) as engine:
        first = _post(engine.base_url, "/decide", _decision_payload())
        second = _post(engine.base_url, "/decide", _decision_payload())
        assert (first[0], first[1]["option"]) == (200, "attend")
        assert (second[0], second[1]["option"]) == (200, "ignore")
        assert engine.calls == 2


def test_an_option_the_request_did_not_offer_is_refused() -> None:
    """A decision can only name an option the caller offered; anything else is not typed."""
    with fake_http_engine([EngineReply(option="sleep")]) as engine:
        status, _ = _post(engine.base_url, "/decide", _decision_payload())
        assert status == 422
        assert engine.calls == 1


def test_a_reply_without_an_option_cannot_answer_a_decision() -> None:
    """A chat-shaped reply is not a decision, even when the request offered options."""
    with fake_http_engine([EngineReply()]) as engine:
        status, _ = _post(engine.base_url, "/decide", _decision_payload())
        assert status == 422
        assert engine.calls == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"question": "which one?"},
        {"question": "which one?", "options": "attend"},
        {"question": "which one?", "options": [1, 2]},
        {"question": "which one?", "options": []},
    ],
    ids=["missing", "not-a-list", "not-strings", "empty"],
)
def test_a_request_without_offered_options_consumes_no_reply(payload: dict[str, Any]) -> None:
    """A malformed decision proves nothing, so it is refused before the script advances.

    It is still a physical request: a probe can see that the adapter sent it, and the scripted
    reply stays available for the next, well-formed ask.
    """
    with fake_http_engine([EngineReply(option="attend")]) as engine:
        status, _ = _post(engine.base_url, "/decide", payload)
        assert status == 400
        assert engine.calls == 1
        assert engine.requests == [payload]

        status, body = _post(engine.base_url, "/decide", _decision_payload())
        assert (status, body["option"]) == (200, "attend")
        assert engine.calls == 2


def test_an_unscripted_decision_is_not_answered() -> None:
    """The script is a budget: a decision beyond it is refused, never fabricated."""
    with fake_http_engine([EngineReply(option="attend")]) as engine:
        assert _post(engine.base_url, "/decide", _decision_payload())[0] == 200
        assert _post(engine.base_url, "/decide", _decision_payload())[0] == 503
        assert engine.calls == 2


def test_the_chat_route_keeps_answering_alongside_the_decision_route() -> None:
    """Both routes share one script, in order."""
    with fake_http_engine(
        [EngineReply(content='{"verdict":"digest"}'), EngineReply(option="ignore")]
    ) as engine:
        chat = _post(
            engine.base_url,
            "/chat/completions",
            {"model": "fake-conformance-model", "messages": []},
        )
        decision = _post(engine.base_url, "/decide", _decision_payload())
        assert chat[0] == 200
        assert chat[1]["choices"][0]["message"]["content"] == '{"verdict":"digest"}'
        assert (decision[0], decision[1]["option"]) == (200, "ignore")
