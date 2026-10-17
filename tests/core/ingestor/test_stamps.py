"""What each Ingestor ask is stamped with (ADR-0033 decision 6, #159).

Extract sees the event alone, so it carries the event's labels; gate and jurisdiction show both
surfaces whole, so they also carry every entry's sources and the answers their open work renders
(an answering app's own information, unlabelled, so sensitive).
"""

from typing import Any

import pytest

from ppma.core.decisions import Delta
from ppma.core.records import SYSTEM_SPACE, manifest_key
from ppma.core.surface.entry import EventSource
from ppma.hyper_agent.ports import SENSITIVE
from ppma_contracts.manifest import AppManifest, EventTypeDecl
from tests.core.ingestor.helpers import (
    DECISION,
    SPACE,
    at,
    build,
    entry,
    extract,
    gate,
    jurisdiction,
    message,
    observe,
    record,
    seed,
    write,
)

MEAL = EventSource(app="diet", type="diet.meal_logged")


def _manifest() -> AppManifest:
    meal = EventTypeDecl(
        type="diet.meal_logged", description="A meal.", payload_schema={}, sensitivity="general"
    )
    return AppManifest(app="diet", version="1", display_name="Diet", emits=(meal,))


def _answered(target: str) -> Delta:
    value: dict[str, Any] = {
        "kind": "command",
        "id": "c1",
        "about": ["e-old"],
        "target": target,
        "type": f"{target}.read",
        "title": "a query",
        "issued_at": at(-2).isoformat(),
        "status": "answered",
        "answer": {"status": "executed", "result": {"bp": 150}},
        "answered_at": at(-1).isoformat(),
    }
    return Delta("surface/work/c1", value)


async def _stamps(*work: Delta) -> dict[str, frozenset[str] | None]:
    ingestor, agent, state = build(
        {
            "ingest.gate": gate("digest", ["fact"]),
            "ingest.extract": extract(record("fact", "Lunch")),
            "ingest.jurisdiction": jurisdiction(observe(0)),
        }
    )
    await write(state, SYSTEM_SPACE, [Delta(manifest_key("diet"), _manifest().model_dump())])
    await seed(state, entry("e-old").model_copy(update={"shaped_by": (MEAL,)}))
    if work:
        await write(state, SPACE, work)
    await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    return {request.task: request.sensitivity for request in agent.requests}


@pytest.mark.anyio
async def test_a_general_event_over_a_general_surface_is_general() -> None:
    stamps = await _stamps()
    assert stamps == {
        "ingest.gate": frozenset({"general"}),
        "ingest.extract": frozenset({"general"}),
        "ingest.jurisdiction": frozenset({"general"}),
    }


@pytest.mark.anyio
async def test_an_answer_the_surfaces_render_is_in_their_stamp() -> None:
    stamps = await _stamps(_answered("health"))
    assert stamps["ingest.extract"] == frozenset({"general"}), "extract shows the event alone"
    for task in ("ingest.gate", "ingest.jurisdiction"):
        stamped = stamps[task]
        assert stamped is not None
        assert stamped >= SENSITIVE, task
