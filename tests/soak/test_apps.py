"""The stand-in apps' stream reading (#330) and the stand-in user at the inbox (#758)."""

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma_contracts.envelope import Kind, Message, Source
from tests.api import helpers
from tests.soak import apps
from tests.soak.apps import InboxUser, StandInApp, outcome_for, outcome_id


def _event() -> Message:
    return Message(
        id="01J00000000000000000000999",
        kind=Kind.EVENT,
        type="ppma.memory_updated",
        space="me",
        source=Source(app="ppma", app_version="1.0.0"),
        occurred_at=datetime(2026, 10, 13, 12, 30, tzinfo=UTC),
        payload={"view": "about_me", "version": 1, "note": "café"},
    )


def _chunked_stream(chunks: list[bytes]) -> Any:
    async def app(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        for chunk in chunks:
            await send({"type": "http.response.body", "body": chunk, "more_body": True})
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    return app


@pytest.mark.anyio
async def test_a_character_split_across_chunks_is_read_whole() -> None:
    frame = f"id: 1\nevent: event\ndata: {_event().model_dump_json()}\n\n".encode()
    split = frame.index("é".encode()) + 1  # inside the two-byte character
    stand_in = StandInApp("diet")
    await stand_in.run(_chunked_stream([frame[:split], frame[split:]]))
    assert [m.payload["note"] for m in stand_in.events] == ["café"]
    assert stand_in.problems == []


def test_an_outcome_is_fixed_by_its_command() -> None:
    command = _event().model_copy(
        update={
            "kind": Kind.COMMAND,
            "type": "ui.ask",
            "target": "diet",
            "id": "01J0000000000000000000ABCD",
        }
    )
    first, again = outcome_for(command, "diet"), outcome_for(command, "diet")
    assert first == again
    assert first.id == outcome_id(command.id)
    assert first.causation_id == command.id
    assert first.payload == {
        "status": "executed",
        "path": "asked",
        "result": {"answer": "Yes, go ahead with what you suggest."},
    }


def test_an_options_question_is_answered_with_an_option() -> None:
    """#494: a fixed "yes" picks none of the options, and PPMA would ask again."""
    command = _event().model_copy(
        update={
            "kind": Kind.COMMAND,
            "type": "ui.ask",
            "target": "mail",
            "payload": {"question": "Which Saturday?", "options": ["Sat 24 Oct", "Sat 31 Oct"]},
        }
    )
    assert outcome_for(command, "mail").payload["result"] == {
        "answer": "Sat 24 Oct",
        "option_index": 0,
    }


QUESTION = {
    "id": "01K00000000000000000000001",
    "kind": "question",
    "status": "pending",
    "options": ["Saturday", "Keep Friday"],
}


def _routes(
    monkeypatch: pytest.MonkeyPatch, feed: list[int], answers: list[int]
) -> list[dict[str, Any]]:
    """Fake feed and answer routes: each call takes the next status; the bodies posted."""
    posted: list[dict[str, Any]] = []

    async def request(app: Any, method: str, path: str, **kwargs: Any) -> helpers.Response:
        if method == "GET":
            status = feed.pop(0) if len(feed) > 1 else feed[0]
            return helpers.Response(status, [], json.dumps([QUESTION]).encode())
        posted.append(json.loads(kwargs["body"]))
        status = answers.pop(0) if len(answers) > 1 else answers[0]
        return helpers.Response(status, [], b"no")

    monkeypatch.setattr(helpers, "request", request)
    return posted


@pytest.mark.anyio
async def test_an_inbox_question_is_answered_once_with_its_first_option(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    posted = _routes(monkeypatch, [200], [202])
    user = InboxUser()
    await user.sweep(None)
    await user.sweep(None)  # still listed pending until the outcome is in: not answered again
    assert posted == [{"answer": "Saturday", "option_index": 0}]
    assert user.answers == {QUESTION["id"]: posted[0]}
    assert user.problems == []
    assert user.in_flight == 0


@pytest.mark.anyio
async def test_a_failed_answer_is_reported_once_and_tried_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    posted = _routes(monkeypatch, [200], [500, 500, 409, 202])
    user = InboxUser()
    for _ in range(5):
        await user.sweep(None)
    assert len(posted) == 4, "500, 500, 409 are tried again; the 202 is the last"
    assert user.problems == [f"inbox: answer to {QUESTION['id']} answered 500: b'no'"]
    assert QUESTION["id"] in user.answers


@pytest.mark.anyio
async def test_a_failing_feed_is_one_problem(monkeypatch: pytest.MonkeyPatch) -> None:
    _routes(monkeypatch, [503], [202])
    user = InboxUser()
    for _ in range(3):
        await user.sweep(None)
    assert user.problems == ["inbox: /_local/feed answered 503"]


@pytest.mark.anyio
async def test_a_sweep_that_hangs_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    async def hangs(app: Any, method: str, path: str, **kwargs: Any) -> helpers.Response:
        await asyncio.Event().wait()
        raise AssertionError

    monkeypatch.setattr(helpers, "request", hangs)
    monkeypatch.setattr(apps, "INBOX_TIMEOUT_S", 0.05)
    user = InboxUser()
    await user.sweep(None)
    assert user.problems == ["inbox: a feed sweep did not finish in 0.05s"]
    assert user.in_flight == 0


@pytest.mark.parametrize("status", ["rejected", "failed"])
def test_a_refusing_stand_in_answers_with_its_status_and_no_result(status: str) -> None:
    """A scenario case's ``setup.apps[].outcome`` (spec §5.2); the soak always executes."""
    command = _event().model_copy(
        update={"kind": Kind.COMMAND, "type": "diet.log", "target": "diet"}
    )
    assert outcome_for(command, "diet", status).payload == {
        "status": status,
        "path": "auto",
        "detail": f"the stand-in {status} it",
    }
    with pytest.raises(ValueError, match="not 'modified'"):
        outcome_for(command, "diet", "modified")


@pytest.mark.anyio
async def test_a_silent_user_never_touches_the_feed(monkeypatch: pytest.MonkeyPatch) -> None:
    async def request(*args: Any, **kwargs: Any) -> helpers.Response:
        raise AssertionError("a silent user read the feed")

    monkeypatch.setattr(helpers, "request", request)
    user = InboxUser(mode="silent")
    await user.sweep(None)
    assert user.answers == {}
    assert user.problems == []


@pytest.mark.anyio
async def test_a_dismissing_user_dismisses_each_question_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths: list[str] = []

    async def request(app: Any, method: str, path: str, **kwargs: Any) -> helpers.Response:
        if method == "GET":
            return helpers.Response(200, [], json.dumps([QUESTION]).encode())
        paths.append(path)
        return helpers.Response(202, [], b"{}")

    monkeypatch.setattr(helpers, "request", request)
    user = InboxUser(mode="dismiss")
    await user.sweep(None)
    await user.sweep(None)
    assert paths == [f"/_local/feed/{QUESTION['id']}/dismiss"]
