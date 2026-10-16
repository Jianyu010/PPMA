"""Tests for the ask task registry and the routing-key check (#333)."""

import re
from pathlib import Path

import pytest

from ppma.hyper_agent.adapters.agents._media import media_class
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.routing import RoutingAgent
from ppma.hyper_agent.ports import AskRequest, Attachment, Task, TextShape
from ppma.hyper_agent.ports.tasks import MEDIA_CLASSES, check_route_key
from ppma_contracts.converse import ConverseRequest
from tests.api import helpers
from tests.api import system_helpers as v0
from tests.api.system_helpers import AUTH, JSON, SPACE


def _request(*attachments: Attachment) -> AskRequest:
    return AskRequest(
        task=Task.INGEST_GATE,
        instructions="i",
        question="q",
        shape=TextShape(),
        attachments=attachments,
    )


def test_check_route_key_accepts_every_task_value() -> None:
    for task in Task:
        check_route_key(task.value)


def test_check_route_key_accepts_prefixes_and_media() -> None:
    for key in (
        "ingest",
        "ingest.",
        "ingest.gate@image",
        "ingest.gate@pdf",
        "ingest.gate@text",
        "command",
        "converse.",
        "mission.run@text",
    ):
        check_route_key(key)


def test_check_route_key_rejects_unknown_task_and_media() -> None:
    for key in (
        "ingest.gaet",
        "foo",
        "default",
        "converse.turn",
        "ingest.gate@video",
        "ingest@image",
        "ingest.@image",
    ):
        with pytest.raises(ValueError, match=re.escape(key)):
            check_route_key(key)


def test_media_classes_match_what_the_adapter_can_return() -> None:
    requests = (
        _request(),
        _request(Attachment("scan.png", "image/png", data=b"\x89PNG")),
        _request(Attachment("doc.pdf", "application/pdf", data=b"%PDF")),
        _request(Attachment("note.txt", "text/plain", data=b"hi")),
    )
    produced = {media_class(request) for request in requests}
    assert produced - {None} == set(MEDIA_CLASSES)


def test_a_misspelt_routing_key_fails_construction() -> None:
    default = FakeAgent()
    with pytest.raises(ValueError, match=re.escape("ingest.gaet")):
        RoutingAgent({"ingest.gaet": FakeAgent()}, default=default)
    with pytest.raises(ValueError, match=re.escape("video")):
        RoutingAgent({"ingest.gate@video": FakeAgent()}, default=default)


@pytest.mark.anyio
async def test_every_task_the_core_asks_is_in_the_registry(tmp_path: Path) -> None:
    agent = FakeAgent(
        {"ingest.extract": v0.extract_title, "command.decide": v0.SILENT_DECIDE},
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "A page"}))
        await v0.wait_for(lambda: len(v0.requests_for(agent, "command.decide")) >= 1)
        await helpers.read_sse(
            app,
            "POST",
            f"/v0/spaces/{SPACE}/converse",
            headers={**AUTH, **JSON},
            body=helpers.json_body(ConverseRequest(app="notes", text="what do you know?")),
        )

    asked = {request.task for request in agent.requests}
    assert {"ingest.gate", "command.decide", "converse.reply"} <= asked
    assert asked
    assert asked <= {task.value for task in Task}
