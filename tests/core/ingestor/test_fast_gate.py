"""The gate checkpoint and the fast stop of ``Ingestor.ingest`` (#405 §1, §2).

A gate verdict that says the user is waiting stops the run there when the setting is on: the
proposal carries the verdict and owes the extract, and the continuation that finishes the event
resumes from the checkpoint instead of asking the gate a second time. Off (the default), the same
verdict is a digest verdict like any other.
"""

from typing import Any

import pytest

from ppma.core.ingestor import progress as ingest_progress
from ppma.hyper_agent.adapters.agents.fake import block_value
from ppma.hyper_agent.ports.ask import AskRequest
from tests.core.ingestor.helpers import (
    DECISION,
    EVENT,
    SPACE,
    build,
    extract,
    gate,
    jurisdiction,
    message,
    observe,
    record,
    tasks,
)

pytestmark = pytest.mark.anyio

FAST_GATE = gate("digest", ["episode"], "the user just logged a meal", fast=True)


def _offered(request: AskRequest) -> list[str]:
    """The category names an extract ask was offered."""
    value = block_value(request, "CATEGORIES")
    assert isinstance(value, list)
    return [str(item["name"]) for item in value]


def _checkpoint(**override: Any) -> ingest_progress.GateCheckpoint:
    value: dict[str, Any] = {
        "verdict": "digest",
        "categories": ("episode",),
        "reason": "the user just logged a meal",
    }
    value.update(override)
    return ingest_progress.GateCheckpoint(**value)


async def test_a_waiting_user_stops_the_run_at_the_gate_and_owes_the_rest() -> None:
    ingestor, agent, _ = build(
        {
            "ingest.gate": FAST_GATE,
            "ingest.extract": extract(record("episode", "Lunch of 1200 kcal", kcal=1200)),
            "ingest.jurisdiction": jurisdiction(observe(0)),
        }
    )
    proposal = await ingestor.ingest(
        SPACE, message(), skip_gate=False, decision_id=DECISION, fast=True
    )

    assert tasks(agent) == ["ingest.gate"], "the content is not read before the early wake"
    assert proposal.skipped is None
    assert proposal.fast is True
    checkpoint = proposal.gate
    assert checkpoint is not None
    assert (checkpoint.verdict, checkpoint.categories, checkpoint.reason) == (
        "digest",
        ("episode",),
        "the user just logged a meal",
    )
    wake = proposal.wake
    assert wake is not None
    assert wake.kinds == (ingest_progress.FAST_WAKE,)
    assert wake.events == (EVENT,), "the receipts need the event, not a fuzzy ref (#405 §3)"
    assert proposal.changed == (), "nothing reaches the surface before the content is read"


async def test_the_same_verdict_is_an_ordinary_digest_when_the_setting_is_off() -> None:
    ingestor, agent, _ = build(
        {
            "ingest.gate": FAST_GATE,
            "ingest.extract": extract(record("episode", "Lunch of 1200 kcal", kcal=1200)),
            "ingest.jurisdiction": jurisdiction(observe(0)),
        }
    )
    proposal = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)

    assert tasks(agent) == ["ingest.gate", "ingest.extract", "ingest.jurisdiction"]
    assert proposal.fast is False
    # ADR-0042: the verdict rides on the proposal for the filter tally; it is not a fast stop.
    assert proposal.gate is not None
    assert proposal.gate.verdict == "digest"
    assert proposal.wake is not None
    assert ingest_progress.FAST_WAKE not in proposal.wake.kinds


async def test_a_continuation_resumes_from_the_checkpoint_and_never_asks_the_gate() -> None:
    ingestor, agent, _ = build(
        {
            "ingest.extract": extract(record("episode", "Lunch of 1200 kcal", kcal=1200)),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.8)),
        }
    )
    proposal = await ingestor.ingest(
        SPACE,
        message(),
        skip_gate=False,
        decision_id=DECISION,
        gate=_checkpoint(),
        fast=True,
    )

    assert tasks(agent) == ["ingest.extract", "ingest.jurisdiction"]
    assert proposal.fast is False, "a continuation that stopped fast would owe itself forever"
    assert proposal.skipped is None
    assert proposal.changed == ("e0001",)
    assert _offered(agent.requests[0]) == ["episode"], "the checkpoint's categories, not the gate's"
    wake = proposal.wake
    assert wake is not None
    assert ingest_progress.FAST_WAKE not in wake.kinds


async def test_a_checkpoint_category_that_is_gone_is_noted_and_never_offered() -> None:
    ingestor, agent, _ = build(
        {
            "ingest.extract": extract(record("fact", "Lunch of 1200 kcal")),
            "ingest.jurisdiction": jurisdiction(observe(0)),
        }
    )
    checkpoint = _checkpoint(categories=("a-plugin-that-was-unregistered",))
    proposal = await ingestor.ingest(
        SPACE, message(), skip_gate=False, decision_id=DECISION, gate=checkpoint
    )

    offered = _offered(agent.requests[0])
    assert "a-plugin-that-was-unregistered" not in offered
    assert offered, "a checkpoint whose categories are all gone offers every registered one"
    assert "no longer registered" in proposal.rationale
    assert proposal.skipped is None
