"""``Ingestor.ingest_chunk``: batch intake of one chunk, no gate, evidence per event."""

from datetime import timedelta
from typing import Any

import pytest

from ppma.core.ingestor import prompts
from ppma.core.ingestor.jurisdiction import chunk_summary_block
from ppma.core.surface.chunking import chunk, render_event
from ppma.core.surface.entry import Origin
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.hyper_agent.ports.errors import PermanentInferenceError
from ppma_contracts.envelope import ResourceRef
from tests.core.ingestor.helpers import (
    DECISION,
    EVENT,
    EVENT2,
    EVENT3,
    NOW,
    SPACE,
    build,
    delta,
    entries_of,
    entry,
    keys,
    message,
    seed,
    tasks,
)

pytestmark = pytest.mark.anyio

IMPORT = "01J0000000000000000000IM01"


def _history() -> list[Any]:
    day1 = NOW - timedelta(days=2)
    day2 = NOW - timedelta(days=1)
    return [
        message(message_id=EVENT2, occurred_at=day2, payload={"kcal": 900, "meal": "lunch"}),
        message(message_id=EVENT, occurred_at=day1, payload={"kcal": 1200, "meal": "lunch"}),
        message(
            message_id=EVENT3,
            kind="workout.session_logged",
            app="workout",
            occurred_at=day1 + timedelta(hours=10),
            payload={"minutes": 30},
        ),
    ]


def test_batch_jurisdiction_names_no_media_where_batch_extract_carries_it() -> None:
    """#601: batch extract carries the chunk's bytes; the jurisdiction ask over the same import
    gets ``chunk_summary_block``, which names no resources, so nothing claims a picture came."""
    photo = "data:image/png;base64,iVBORw0KGgo="
    events = [message(resources=[ResourceRef(uri=photo, mime_type="image/png")])]
    assert "data:image/png (8 bytes, attached)" in prompts.chunk_block(events).content
    summary = chunk_summary_block(events)
    assert "data:" not in summary.content
    assert '"resources"' not in summary.content


def _batch_extract(request: AskRequest) -> dict[str, Any]:
    return {
        "records": [
            {"event_id": EVENT, "category": "episode", "text": "Lunch of 1200 kcal", "data": {}},
            {"event_id": EVENT3, "category": "episode", "text": "A 30 min run", "data": {}},
            {"event_id": EVENT2, "category": "episode", "text": "Lunch of 900 kcal", "data": {}},
            {"event_id": "01J0000000000000000000ZZ99", "category": "fact", "text": "?", "data": {}},
        ]
    }


def _batch_jurisdiction(request: AskRequest) -> dict[str, Any]:
    return {
        "apply": [
            {"verb": "observe", "args": {"record": 0, "confidence": 0.9}, "reason": "lunch"},
            {
                "verb": "observe",
                "args": {
                    "record": 1,
                    "confidence": 0.6,
                    "category": "pattern",
                    "text": "Runs after lunch",
                },
                "reason": "a pattern across the days",
            },
            {"verb": "reinforce", "args": {"entry": "e0001", "record": 2}, "reason": "again"},
        ],
        "deviations": ["no breakfast logged on either day"],
    }


async def test_two_days_become_two_chunks_through_the_batch_prompts() -> None:
    history = _history()
    day1 = sum(len(render_event(m)) + 1 for m in history if m.id in (EVENT, EVENT3))
    chunks = chunk(history, target_chars=day1 + 1)
    assert len(chunks) == 2
    assert [m.id for m in chunks[0]] == [EVENT, EVENT3]

    ingestor, agent, _ = build(
        {"ingest.batch_extract": _batch_extract, "ingest.batch_jurisdiction": _batch_jurisdiction}
    )
    proposal = await ingestor.ingest_chunk(
        SPACE, chunks[0] + chunks[1], import_id=IMPORT, decision_id=DECISION
    )
    assert tasks(agent) == ["ingest.batch_extract", "ingest.batch_jurisdiction"]
    labels = [block.label for block in agent.requests[0].context]
    assert labels == ["CATEGORIES", "CHUNK", "NOW"]
    assert "These are past events" in agent.requests[0].instructions
    assert "history being imported" in agent.requests[1].instructions
    # #677: both batch asks name their effort, never the engine's default.
    assert agent.requests[0].budget == prompts.BATCH_BUDGET
    assert agent.requests[1].budget == prompts.BATCH_BUDGET
    labels = [block.label for block in agent.requests[1].context]
    assert labels == [
        "CATEGORIES",
        "VERBS",
        "SURFACE_EXTERNAL",
        "SURFACE_INTERNAL",
        "CHUNK",
        "RECORDS",
        "NOW",
    ]
    assert '"kcal"' not in agent.requests[1].context[4].content  # summary only

    created = entries_of(proposal)
    lunch, run = created["e0001"], created["e0002"]
    assert [r.event_id for r in lunch.evidence] == [EVENT, EVENT2]
    assert [r.event_id for r in run.evidence] == [EVENT3]
    assert run.category == "pattern"
    assert run.origin is Origin.EXTRACTED
    assert proposal.wake is None
    assert keys(proposal, "surface/wake/") == []
    assert len(keys(proposal, "skeleton/nodes/")) == 3 + 2 + 1  # events, entries, decision
    assert delta(proposal, f"skeleton/nodes/{EVENT3}")["summary"].endswith(f"(import {IMPORT})")
    decision = delta(proposal, f"skeleton/nodes/{DECISION}")
    assert {"kind": "caused", "to": f"import:{IMPORT}"} in decision["links"]
    refs = [(ref.kind, ref.ref) for ref in proposal.basis]
    assert ("import", IMPORT) in refs
    assert {ref for kind, ref in refs if kind == "event"} == {EVENT, EVENT2, EVENT3}
    assert "dropped record of an event not in the chunk" in proposal.rationale
    assert "deviation: no breakfast logged" in proposal.rationale


async def test_an_application_without_a_record_has_no_app_authority() -> None:
    def jurisdiction(request: AskRequest) -> dict[str, Any]:
        return {
            "apply": [
                {"verb": "observe", "args": {"record": 0, "confidence": 0.9}, "reason": "lunch"},
                {"verb": "deactivate", "args": {"entry": "g1", "reason": "x"}, "reason": "x"},
            ],
            "deviations": [],
        }

    ingestor, _, state = build(
        {"ingest.batch_extract": _batch_extract, "ingest.batch_jurisdiction": jurisdiction}
    )
    await seed(state, entry("g1", category="goal", origin=Origin.APP, source_app="health"))
    proposal = await ingestor.ingest_chunk(
        SPACE, _history(), import_id=IMPORT, decision_id=DECISION
    )
    assert proposal.changed == ("e0001",)
    assert "dropped deactivate" in proposal.rationale
    assert "health" in proposal.rationale


async def test_a_failed_chunk_stage_is_skipped() -> None:
    ingestor, _, _ = build({"ingest.batch_extract": PermanentInferenceError("boom")})
    proposal = await ingestor.ingest_chunk(
        SPACE, _history(), import_id=IMPORT, decision_id=DECISION
    )
    assert proposal.skipped == "ingest.batch_extract: boom"
    assert proposal.deltas == ()


@pytest.mark.parametrize(
    ("records", "discarded"),
    [
        ([], None),
        (
            [{"event_id": EVENT, "category": "unknown-category", "text": "no", "data": {}}],
            "dropped record of unknown category",
        ),
        (
            [
                {
                    "event_id": "01J0000000000000000000ZZ99",
                    "category": "fact",
                    "text": "wrong event",
                    "data": {},
                }
            ],
            "dropped record of an event not in the chunk",
        ),
    ],
)
async def test_empty_valid_batch_extract_avoids_jurisdiction_ask(
    records: list[dict[str, Any]], discarded: str | None
) -> None:
    """#677: no retained batch evidence needs no second model call."""
    ingestor, agent, _ = build(
        {
            "ingest.batch_extract": {"records": records},
            "ingest.batch_jurisdiction": PermanentInferenceError(
                "jurisdiction must not be invoked"
            ),
        }
    )
    proposal = await ingestor.ingest_chunk(
        SPACE, _history(), import_id=IMPORT, decision_id=DECISION
    )

    assert tasks(agent) == ["ingest.batch_extract"]
    assert proposal.cost.calls == 1  # Before: 2 calls even with zero valid records.
    assert proposal.skipped is None
    assert proposal.changed == ()
    assert proposal.wake is None
    assert keys(proposal, "surface/entries/") == []
    assert keys(proposal, "surface/wake/") == []
    assert len(keys(proposal, "skeleton/nodes/")) == 4  # 3 events + 1 decision.
    assert (
        "batch jurisdiction omitted: no valid extracted records; no deviations inferred"
        in proposal.rationale
    )
    assert discarded is None or discarded in proposal.rationale
    assert ("import", IMPORT) in {(ref.kind, ref.ref) for ref in proposal.basis}


async def test_a_batch_with_recognized_evidence_keeps_both_model_stages() -> None:
    """#677: the shortcut cannot drop jurisdiction for genuine records."""
    ingestor, agent, _ = build(
        {
            "ingest.batch_extract": {
                "records": [{"event_id": EVENT, "category": "fact", "text": "a fact", "data": {}}]
            },
            "ingest.batch_jurisdiction": {"apply": []},
        }
    )
    proposal = await ingestor.ingest_chunk(
        SPACE, _history(), import_id=IMPORT, decision_id=DECISION
    )
    assert tasks(agent) == ["ingest.batch_extract", "ingest.batch_jurisdiction"]
    assert proposal.cost.calls == 2
    assert proposal.skipped is None
