"""ADR-0036 (#535): intake reads an event's own app resources before the model sees the event.

An app event naming a picture of its own app (``diet://photo/x``) gets a ``resources.read`` to
that app and an intake hold, with no model call. The answer is kept in the file store, and once
every read is in (answered, failed or silent) a resume timer runs the normal intake with the
picture attached as ``files://sha256/<hex>``. The default path with the fake agent.
"""

import base64
import hashlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from ppma.bootstrap import build
from ppma.core.facade.reads import _model_reads, _textual
from ppma.core.triggers import TimerTrigger
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.storage.adapters.sqlite import SqliteStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.envelope import ResourceRef
from ppma_contracts.manifest import AppManifest, EventTypeDecl, ResourceDecl
from tests.api import system_helpers as v0

pytestmark = pytest.mark.anyio

JPEG = b"\xff\xd8\xff\xe0" + b"\x01" * 64
PHOTO = "diet://photo/m1"


def _manifest() -> AppManifest:
    return AppManifest(
        app="diet",
        version="1.0.0",
        display_name="Diet",
        emits=(
            EventTypeDecl(
                type="diet.meal_logged",
                description="A meal was logged.",
                payload_schema={"type": "object"},
            ),
        ),
        resources=(
            ResourceDecl(
                uri_template="diet://photo/{id}",
                name="Meal photo",
                description="The photo of a logged meal.",
                mime_type="image/jpeg",
            ),
        ),
    )


def _meal(*resources: ResourceRef) -> Any:
    message = v0.event("diet.meal_logged", app="diet", payload={"meal": "dinner", "kcal_est": 640})
    return message.model_copy(update={"resources": list(resources)})


def _photo(uri: str = PHOTO, mime: str = "image/jpeg") -> ResourceRef:
    return ResourceRef(uri=uri, mime_type=mime, title="dinner photo")


def _agent() -> FakeAgent:
    return FakeAgent({"command.decide": v0.SILENT_DECIDE}, clock=v0.utcnow)


@asynccontextmanager
async def serving(data: Path, agent: FakeAgent) -> AsyncIterator[FastAPI]:
    app = build("default", data_dir=data, agent_instance=agent)
    async with app.router.lifespan_context(app):
        yield app


async def _reads(app: FastAPI) -> dict[str, dict[str, Any]]:
    commands = await v0.records(app, "commands/")
    return {key: value for key, value in commands.items() if value["type"] == "resources.read"}


def _answer(command_id: str, *, status: str = "executed", result: Any = None) -> Any:
    payload: dict[str, Any] = {"status": status, "path": "auto"}
    if result is not None:
        payload["result"] = result
    return v0.event("command.outcome", app="diet", payload=payload, causation_id=command_id)


def _read_result(data: bytes = JPEG) -> dict[str, Any]:
    return {"text": base64.b64encode(data).decode("ascii"), "mime_type": "image/jpeg"}


def _stored(data: bytes = JPEG) -> str:
    return f"files://sha256/{hashlib.sha256(data).hexdigest()}"


async def _gated(agent: FakeAgent) -> AskRequest:
    async def asked() -> list[AskRequest]:
        return v0.requests_for(agent, "ingest.gate")

    (request,) = await v0.wait_for(asked)
    assert isinstance(request, AskRequest)
    return request


async def test_a_picture_from_its_own_app_is_read_before_the_model_sees_the_event(
    tmp_path: Path,
) -> None:
    agent = _agent()
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _manifest())
        meal = _meal(_photo())
        await v0.post(app, meal)
        assert await app.state.runtime.settle(10.0)

        reads = await v0.wait_for(lambda: _reads(app))
        ((key, read),) = reads.items()
        assert (read["target"], read["args"]) == ("diet", {"uri": PHOTO})
        assert not v0.requests_for(agent, "ingest.gate"), "no model before the picture is in"
        hold = await v0.state_of(app).get(v0.SPACE, f"intake/held/{meal.id}")
        assert hold is not None

        command_id = key.removeprefix("commands/")
        await v0.post(app, _answer(command_id, result=_read_result()))
        gate = await _gated(agent)
        assert await app.state.runtime.settle(10.0)

        (attachment,) = gate.attachments
        assert attachment.uri == _stored()
        assert attachment.mime_type == "image/jpeg"
        assert PHOTO in attachment.name
        blob = tmp_path / "data" / "files" / "sha256" / hashlib.sha256(JPEG).hexdigest()
        assert blob.read_bytes() == JPEG
        assert await v0.state_of(app).get(v0.SPACE, f"intake/held/{meal.id}") is None
        # the read's answer and the hold never woke the Commander on their own
        assert len(v0.requests_for(agent, "ingest.extract")) == 1


async def test_a_failed_read_resumes_with_the_reference_as_before(tmp_path: Path) -> None:
    agent = _agent()
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _manifest())
        await v0.post(app, _meal(_photo()))
        ((key, _),) = (await v0.wait_for(lambda: _reads(app))).items()
        await v0.post(app, _answer(key.removeprefix("commands/"), status="failed"))

        gate = await _gated(agent)
        (attachment,) = gate.attachments
        assert attachment.uri == PHOTO


async def test_a_silent_read_resumes_at_its_expiry(tmp_path: Path) -> None:
    agent = _agent()
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _manifest())
        await v0.post(app, _meal(_photo()))
        ((key, read),) = (await v0.wait_for(lambda: _reads(app))).items()
        command_id = key.removeprefix("commands/")
        timer_key = f"scheduler/timers/expiry:{command_id}"
        timer = await v0.state_of(app).get(v0.SPACE, timer_key)
        assert timer is not None
        # an intake read waits minutes, never the 24 h default deadline
        assert read["expires_at"] < timer.value["due_at"]

        # Fired through the Runtime's lane as the scheduler would, so it arms the resume timer.
        app.state.runtime._submit_timer_trigger(
            TimerTrigger(
                v0.SPACE,
                timer_id=timer.value["timer_id"],
                fired_at=v0.utcnow(),
                payload={
                    **timer.value["payload"],
                    "timer_key": timer_key,
                    "timer_version": timer.version,
                },
            )
        )
        gate = await _gated(agent)
        (attachment,) = gate.attachments
        assert attachment.uri == PHOTO
        label = await v0.state_of(app).get(v0.SPACE, f"calibration/labels/{command_id}")
        assert label is not None
        assert label.value["status"] == "no_outcome"


async def test_a_restart_between_the_read_and_its_answer_loses_nothing(tmp_path: Path) -> None:
    data = tmp_path / "data"
    first = _agent()
    async with serving(data, first) as app:
        await v0.register(app, _manifest())
        meal = _meal(_photo())
        await v0.post(app, meal)
        ((key, _),) = (await v0.wait_for(lambda: _reads(app))).items()
        assert await app.state.runtime.settle(10.0)
    assert not v0.requests_for(first, "ingest.gate")

    second = _agent()
    async with serving(data, second) as app:
        await v0.post(app, _answer(key.removeprefix("commands/"), result=_read_result()))
        gate = await _gated(second)
        assert gate.attachments[0].uri == _stored()


@pytest.mark.parametrize(
    "resource",
    [
        _photo(uri="mail://photo/m1"),  # another app's resource
        _photo(mime="text/plain"),  # nothing a model reads as a picture
    ],
)
async def test_other_resources_go_straight_to_intake(tmp_path: Path, resource: ResourceRef) -> None:
    agent = _agent()
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _manifest())
        await v0.post(app, _meal(resource))
        gate = await _gated(agent)
        assert gate.attachments[0].uri == resource.uri
        assert await _reads(app) == {}


async def test_a_read_whose_deadline_passed_while_down_resumes_on_start(tmp_path: Path) -> None:
    """The start-up catch-up records the read's silence and resumes the held event; it does not
    wake the Commander for the read (ADR-0036 decision 3)."""
    data = tmp_path / "data"
    async with serving(data, _agent()) as app:
        await v0.register(app, _manifest())
        meal = _meal(_photo())
        await v0.post(app, meal)
        ((key, _),) = (await v0.wait_for(lambda: _reads(app))).items()
        assert await app.state.runtime.settle(10.0)
    command_id = key.removeprefix("commands/")

    state = SqliteStateStore(data / "ppma.sqlite")
    timer_key = f"scheduler/timers/expiry:{command_id}"
    timer = await state.get(v0.SPACE, timer_key)
    assert timer is not None
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    await state.commit(
        v0.SPACE,
        [StateChange(key=timer_key, value={**timer.value, "due_at": past})],
        CommitProvenance(
            actor="test", trigger="test", decision_id=None, basis=(), at=datetime.now(UTC)
        ),
    )
    await state.close()

    agent = _agent()
    async with serving(data, agent) as app:
        gate = await _gated(agent)
        assert gate.attachments[0].uri == PHOTO
        # Seeing the gate call is not proof that resumed intake has committed.
        assert await app.state.runtime.settle(10.0)
        label = await v0.state_of(app).get(v0.SPACE, f"calibration/labels/{command_id}")
        assert label is not None
        assert label.value["status"] == "no_outcome"
        assert await v0.state_of(app).get(v0.SPACE, f"intake/held/{meal.id}") is None


async def test_a_late_answer_to_an_intake_read_never_reaches_the_model(tmp_path: Path) -> None:
    """Review F1: after the read went silent and the event resumed, its hold is gone; the app's
    late answer is kept on record only, never ingested as a belief."""
    agent = _agent()
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _manifest())
        await v0.post(app, _meal(_photo()))
        ((key, _),) = (await v0.wait_for(lambda: _reads(app))).items()
        command_id = key.removeprefix("commands/")
        timer_key = f"scheduler/timers/expiry:{command_id}"
        timer = await v0.state_of(app).get(v0.SPACE, timer_key)
        assert timer is not None
        app.state.runtime._submit_timer_trigger(
            TimerTrigger(
                v0.SPACE,
                timer_id=timer.value["timer_id"],
                fired_at=v0.utcnow(),
                payload={
                    **timer.value["payload"],
                    "timer_key": timer_key,
                    "timer_version": timer.version,
                },
            )
        )
        await _gated(agent)
        assert await app.state.runtime.settle(10.0)
        extracts = len(v0.requests_for(agent, "ingest.extract"))

        await v0.post(app, _answer(command_id, result=_read_result()))
        assert await app.state.runtime.settle(10.0)
        assert len(v0.requests_for(agent, "ingest.extract")) == extracts
        assert len(v0.requests_for(agent, "ingest.gate")) == 1


async def test_line_wrapped_base64_is_still_the_picture(tmp_path: Path) -> None:
    """Review F6: an app that wraps its base64 (MIME style) still gets its picture through."""
    agent = _agent()
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _manifest())
        await v0.post(app, _meal(_photo()))
        ((key, _),) = (await v0.wait_for(lambda: _reads(app))).items()
        wrapped = base64.encodebytes(JPEG).decode("ascii")  # a newline every 76 characters
        assert "\n" in wrapped
        result = {"text": wrapped, "mime_type": "image/jpeg"}
        await v0.post(app, _answer(key.removeprefix("commands/"), result=result))
        gate = await _gated(agent)
        assert gate.attachments[0].uri == _stored()


async def test_a_replayed_event_keeps_its_hold_and_resume_waits_for_it(tmp_path: Path) -> None:
    """Review F8: a replay of the held event (recovery is at-least-once) neither re-reads nor
    replaces its hold, and a resume that fires before every read is in does nothing."""
    agent = _agent()
    async with serving(tmp_path / "data", agent) as app:
        await v0.register(app, _manifest())
        meal = _meal(_photo())
        await v0.post(app, meal)
        reads = await v0.wait_for(lambda: _reads(app))
        assert await app.state.runtime.settle(10.0)
        hold = await v0.state_of(app).get(v0.SPACE, f"intake/held/{meal.id}")
        assert hold is not None

        core = app.state.core
        async with core._ingest_lock(v0.SPACE).hold():
            await core._events.ingest(v0.SPACE, meal)
        assert await _reads(app) == reads, "no second read"
        again = await v0.state_of(app).get(v0.SPACE, f"intake/held/{meal.id}")
        assert again is not None
        assert again.value == hold.value, "the hold is not replaced"

        app.state.runtime._submit_timer_trigger(
            TimerTrigger(
                v0.SPACE,
                timer_id=f"intake_resume:{meal.id}",
                fired_at=v0.utcnow(),
                payload={"kind": "intake_resume", "event_id": meal.id},
            )
        )
        assert await app.state.runtime.settle(10.0)
        assert not v0.requests_for(agent, "ingest.gate"), "an incomplete hold does not resume"
        assert await v0.state_of(app).get(v0.SPACE, f"intake/held/{meal.id}") is not None


@pytest.mark.parametrize(
    ("media", "textual"),
    [
        ("text/plain", True),
        ("application/json; charset=utf-8", True),
        ("Application/Problem+JSON", True),
        ("image/jpeg", False),
        ("application/pdf", False),
    ],
)
def test_textual_media_types_ignore_parameters_and_case(media: str, textual: bool) -> None:
    """Review F10: ``; charset=…`` and case never turn JSON into base64."""
    assert _textual(media) is textual


@pytest.mark.parametrize(
    "media", ["Image/JPEG", "image/png; q=1", "APPLICATION/PDF", "application/pdf; charset=binary"]
)
def test_pictures_are_read_whatever_the_case_or_parameters(media: str) -> None:
    """Review F12: the media type a model reads is matched like ``_textual``."""
    assert _model_reads(media)
