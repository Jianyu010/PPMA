"""PPMA#110: the core answers user corrections and requests even when the adapter ignores them.

The fixture pack here is a catch-all: for every port and task it proposes an empty intake plan and
an empty action plan. The core's two product guarantees must still hold end to end through the
real API, gate and commit path.
"""

import json
from pathlib import Path
from typing import Any

import anyio
import pytest

from ppma.epistemic.pipeline import CORE_REQUEST_FALLBACK
from tests.api.test_demo import DEMO, _ingest, running_demo
from tests.api.test_demo_scenarios import event, register

PROVENANCE = {"adapter": "fixture:ignoring", "model": "hand-written", "at": "@today"}


def ignoring_fixtures(tmp_path: Path) -> Path:
    """A fixture pack whose adapter answers nothing for any request."""
    pack: dict[str, Any] = {
        "version": 1,
        "fixtures": [
            {
                "id": "ignoring.intake",
                "beat": "ignoring",
                "port": "extract",
                "task": "memory.interpret",
                "trigger": {},
                "inputs": {},
                "response": {
                    "value": {"operations": [], "rationale": "Nothing proposed"},
                    "confidence": None,
                    "calibrated": False,
                    "provenance": PROVENANCE,
                },
                "schema_name": "IntakePlan",
                "scenario": "ignoring",
            },
            {
                "id": "ignoring.action",
                "beat": "ignoring",
                "port": "generate",
                "task": "surface.action",
                "trigger": {},
                "inputs": {},
                "response": {
                    "usage": {},
                    "provenance": PROVENANCE,
                    "text_json": {"commands": []},
                },
                "method": "generate",
                "scenario": "ignoring",
            },
            {
                "id": "ignoring.action-plan",
                "beat": "ignoring",
                "port": "extract",
                "task": "surface.action_plan",
                "trigger": {},
                "inputs": {},
                "response": {
                    "value": {"commands": "${inputs.commands}"},
                    "confidence": None,
                    "calibrated": False,
                    "provenance": PROVENANCE,
                },
                "schema_name": "ActionPlan",
                "scenario": "ignoring",
            },
            {
                "id": "ignoring.command",
                "beat": "ignoring",
                "port": "decide",
                "task": "surface.command",
                "trigger": {},
                "inputs": {},
                "response": {
                    "value": "issue",
                    "probabilities": {"issue": 0.97, "withhold": 0.03},
                    "calibrated": True,
                    "provenance": PROVENANCE,
                },
                "scenario": "ignoring",
            },
        ],
    }
    path = tmp_path / "ignoring-fixtures.json"
    path.write_text(json.dumps(pack))
    return path


async def _wait_memory(app: Any, event_id: str) -> list[dict[str, Any]]:
    state = app.state.demo.current.views._state
    with anyio.fail_after(5.0):
        while True:
            records = await state.list(DEMO, prefix="memory/items/")
            items = [
                dict(record.value)
                for record in records
                if any(replica["event_id"] == event_id for replica in record.value["replicas"])
            ]
            if items:
                return items
            await anyio.sleep(0.02)


async def _wait_commands(app: Any, effect_key: str) -> list[dict[str, Any]]:
    state = app.state.demo.current.views._state
    with anyio.fail_after(5.0):
        while True:
            commands = await state.list(DEMO, prefix="commands/")
            acks = [
                dict(record.value)
                for record in commands
                if record.value.get("effect_key") == effect_key
            ]
            if acks:
                return acks
            await anyio.sleep(0.02)


@pytest.mark.anyio
async def test_core_pins_corrections_and_surfaces_requests_with_an_ignoring_adapter(
    tmp_path: Path,
) -> None:
    fixtures = ignoring_fixtures(tmp_path)
    async with running_demo(tmp_path / "take", fixtures=fixtures) as app:
        await register(app)

        correction = event(
            "megaentrance", "user.correction", "2026-10-13T06:00:00Z", {"text": "No nuts"}
        )
        assert (await _ingest(app, DEMO, correction)).status == 202
        items = await _wait_memory(app, correction.id)
        assert len(items) == 1
        assert items[0]["pinned"] is True
        assert items[0]["origin"] == "user"
        assert items[0]["claim"]["text"] == "No nuts"

        request = event(
            "megaentrance", "user.request", "2026-10-13T06:00:00Z", {"text": "Remind me"}
        )
        assert (await _ingest(app, DEMO, request)).status == 202
        acks = await _wait_commands(app, f"request:{request.id}")
        assert len(acks) == 1
        assert acks[0]["type"] == "ui.notify"
        assert acks[0]["target"] == "megaentrance"
        assert acks[0]["rationale"] == CORE_REQUEST_FALLBACK
        assert acks[0]["args"]["body"] == "Remind me"

        # Settle, then confirm the request was acknowledged exactly once.
        await anyio.sleep(0.2)
        state = app.state.demo.current.views._state
        commands = await state.list(DEMO, prefix="commands/")
        assert (
            sum(record.value.get("effect_key") == f"request:{request.id}" for record in commands)
            == 1
        )


async def _wait_notifies(app: Any) -> list[dict[str, Any]]:
    state = app.state.demo.current.views._state
    with anyio.fail_after(5.0):
        while True:
            commands = await state.list(DEMO, prefix="commands/")
            notifies = [
                dict(record.value) for record in commands if record.value.get("type") == "ui.notify"
            ]
            if notifies:
                return notifies
            await anyio.sleep(0.02)


@pytest.mark.anyio
async def test_ignoring_adapter_does_not_add_a_second_acknowledgement_on_the_demo_path(
    tmp_path: Path,
) -> None:
    """The built-in demo already answers a request; the core fallback must not fire there."""
    async with running_demo(tmp_path) as app:
        await register(app)
        request = event(
            "megaentrance", "user.request", "2026-10-13T06:00:00Z", {"text": "Remind me"}
        )
        assert (await _ingest(app, DEMO, request)).status == 202
        notifies = await _wait_notifies(app)
        await anyio.sleep(0.2)
        state = app.state.demo.current.views._state
        commands = await state.list(DEMO, prefix="commands/")
        notifies = [
            dict(record.value) for record in commands if record.value.get("type") == "ui.notify"
        ]
        assert len(notifies) == 1
        assert notifies[0]["effect_key"] == f"request:{request.id}"
        assert notifies[0]["rationale"] != CORE_REQUEST_FALLBACK
