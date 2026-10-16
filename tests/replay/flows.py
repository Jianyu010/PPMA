"""The system flows of ``tests/live``, played on the demo profile with fixed inputs (PPMA#324).

A replay matches each model question byte for byte (``ask_request_key``), and a recorded answer
names entry ids, so a take is only replayable when everything the questions carry is the same
in the recording and the replay: the demo clock (not the wall clock), the demo's sequential ids
(not random ULIDs), and app messages with fixed ids and times. These flows are the live system
tests' (a meal over target becomes an entry and a decision; a user request is answered) with
exactly that, so one driver runs them live, records them and replays them.

``play`` runs every flow on a fresh take (``/_demo/reset`` between flows) and returns, per flow,
the take's ``inference`` tally from ``/_demo/status``. Assertions check function, not a script.
"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, cast

import anyio

from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.explain import Explanation
from ppma_contracts.ingest import MessageBatch
from ppma_contracts.manifest import AppManifest, ToolDecl
from ppma_contracts.memory import MemoryView
from tests.api import helpers

SPACE = "demo"
NOON = "2026-10-13T12:35:00+00:00"
"""Where the flows set the demo clock first (the epoch day; the demo starts at 06:00)."""

Flow = Callable[[Any, float], Awaitable[None]]


def _event(message_id: str, type_: str, payload: dict[str, Any], at: str) -> Message:
    return Message(
        id=message_id,
        kind=Kind.EVENT,
        type=type_,
        space=SPACE,
        source=Source(app="diet", app_version="1.0.0"),
        occurred_at=datetime.fromisoformat(at).astimezone(UTC),
        payload=payload,
    )


MEAL = _event(
    "01M4SY00000000000000000001",
    "diet.meal_logged",
    {
        "meal": "lunch",
        "kcal": 1450,
        "daily_target_kcal": 1900,
        "logged_at": "2026-10-13T12:30:00+00:00",
        "items": ["cheeseburger", "fries", "cola"],
    },
    "2026-10-13T12:30:00+00:00",
)
REQUEST = _event(
    "01M4SY00000000000000000002",
    "user.request",
    {"text": "Suggest something light for dinner, I had a heavy lunch."},
    "2026-10-13T12:31:00+00:00",
)


def manifest() -> AppManifest:
    """The diet app of the live system tests: one tool."""
    return AppManifest(
        app="diet",
        version="1.0.0",
        display_name="Diet",
        tools=(
            ToolDecl(
                name="diet.suggest_meal",
                description="Suggest the next meal within the day's remaining energy budget.",
                input_schema={
                    "type": "object",
                    "properties": {"max_kcal": {"type": "integer"}},
                    "required": ["max_kcal"],
                },
                effect="create",
                reversible=True,
            ),
        ),
    )


async def _call(app: Any, method: str, path: str, body: Any = None) -> Any:
    response = await helpers.request(
        app,
        method,
        path,
        headers={**helpers.AUTH, **helpers.JSON_HEADERS},
        body=helpers.json_body(body) if body is not None else b"",
    )
    assert response.status < 300, (method, path, response.status, response.body)
    return response


async def _settled(app: Any, timeout: float) -> None:
    """Wait until the take holds no inbound and no work is outstanding (live asks included)."""
    generation = app.state.demo.current
    with anyio.fail_after(timeout):
        while generation.runtime.busy(generation.clock.parked):
            await anyio.sleep(0.05)


async def _status(app: Any) -> dict[str, Any]:
    return cast(dict[str, Any], (await _call(app, "GET", f"/_demo/status?space={SPACE}")).json())


async def _ledger(app: Any) -> list[dict[str, Any]]:
    response = await _call(app, "GET", f"/_demo/ledger?space={SPACE}&limit=10000")
    return cast(list[dict[str, Any]], response.json()["entries"])


async def _start(app: Any, message: Message, timeout: float) -> None:
    await _call(app, "POST", "/_demo/clock", {"now": NOON})
    await _call(app, "PUT", "/v0/apps/diet/manifest", manifest())
    await _call(app, "POST", f"/v0/spaces/{SPACE}/messages", MessageBatch(messages=[message]))
    await _settled(app, timeout)


async def meal_over_target(app: Any, timeout: float) -> None:
    """A meal over the day's target becomes an entry, and the Commander decides on it."""
    await _start(app, MEAL, timeout)
    view = await _call(app, "GET", f"/v0/spaces/{SPACE}/memory/views/about_me")
    assert MemoryView.model_validate_json(view.body).statements, "the meal made no entry"
    tasks = (await _status(app))["inference"]["tasks"]
    for task in ("ingest.gate", "ingest.extract", "ingest.jurisdiction", "command.decide"):
        assert task in tasks, (task, tasks)
    decisions = await app.state.views._state.list(SPACE, prefix="decisions/")
    assert decisions
    for record in decisions:
        kinds = {item["kind"] for item in record.value["basis"]}
        assert "cost" in kinds or record.value["kind"] == "noop", record.value
    last = decisions[-1].key.removeprefix("decisions/")
    explained = await _call(app, "GET", f"/v0/spaces/{SPACE}/decisions/{last}/explain")
    assert Explanation.model_validate_json(explained.body).summary


async def user_request(app: Any, timeout: float) -> None:
    """A user request skips the gate and is answered with a command to the asking app."""
    await _start(app, REQUEST, timeout)
    commands = [entry for entry in await _ledger(app) if entry["kind"] == "command"]
    assert commands, "the request was not answered"
    assert any(entry.get("target") == "diet" for entry in commands), commands
    assert "ingest.gate" not in (await _status(app))["inference"]["tasks"]


FLOWS: tuple[Flow, ...] = (meal_over_target, user_request)


async def play(app: Any, *, timeout: float) -> dict[str, dict[str, Any]]:
    """Run every flow on its own take; each flow's ``inference`` tally, by flow name."""
    tallies: dict[str, dict[str, Any]] = {}
    for index, flow in enumerate(FLOWS):
        if index:
            await _call(app, "POST", "/_demo/reset")
        await flow(app, timeout)
        tallies[flow.__name__] = (await _status(app))["inference"]
    return tallies


def summary(tallies: dict[str, dict[str, Any]]) -> str:
    """One line per flow: live calls and hits with their tokens and cost, misses."""
    lines = []
    for name, tally in tallies.items():
        live, hits = tally["live"], tally["hits"]
        lines.append(
            f"[{tally['mode']}] {name}: live asks={live['asks']} calls={live['calls']} "
            f"in={live['input_tokens']} out={live['output_tokens']} usd={live['cost_usd']:.4f}; "
            f"hits={hits['asks']} (usd {hits['cost_usd']:.4f} saved); misses={tally['misses']}"
        )
    return "\n".join(lines)
