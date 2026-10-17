"""The stand-in apps' stream reading (#330)."""

from datetime import UTC, datetime
from typing import Any

import pytest

from ppma_contracts.envelope import Kind, Message, Source
from tests.soak.apps import StandInApp, outcome_for, outcome_id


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
