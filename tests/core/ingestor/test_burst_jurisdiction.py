"""#859: one jurisdiction ask over a burst of app events that arrived together.

``Ingestor.prepare`` runs an app event's gate and extract before the ingest lock;
``Ingestor.judge`` then asks jurisdiction once over every prepared event of the burst. A burst
of one must ask exactly what today's ``ingest`` asks (the requests compared byte for byte), and
a burst of more asks ``ingest.burst_jurisdiction``: the single-event framing plus the burst
addition, an ``EVENTS`` block like a chunk's plus each gate's summary, the records of the whole
burst indexed across it (each naming its ``event_id``), and one output budget. Applications act
as the event of the record they bind, else as the first event's; ``unplaced`` is per event.
"""

import base64
from collections.abc import Mapping
from typing import Any

import pytest

from ppma.core.ingestor import prompts
from ppma.core.ingestor.ingestor import Prepared
from ppma.core.ingestor.proposal import SurfaceProposal
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.fake import block_value as _block_value
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.hyper_agent.ports.errors import PermanentInferenceError
from ppma_contracts.envelope import ResourceRef
from tests.core.ingestor.helpers import (
    DECISION,
    EVENT,
    EVENT2,
    SPACE,
    build,
    entries_of,
    entry,
    extract,
    gate,
    jurisdiction,
    message,
    observe,
    record,
    seed,
    tasks,
)

pytestmark = pytest.mark.anyio

GATE = gate("digest", ["fact"], "a logged meal")
EXTRACT = extract(record("fact", "Lunch of 1200 kcal"))
JURISDICTION = jurisdiction(observe(0, 0.7))


def burst(
    *apply: Mapping[str, Any], unplaced: list[dict[str, str]] | None = None
) -> dict[str, Any]:
    """One ``ingest.burst_jurisdiction`` answer."""
    answer: dict[str, Any] = {"apply": list(apply), "deviations": []}
    if unplaced is not None:
        answer["unplaced"] = unplaced
    return answer


def _block(request: AskRequest, label: str) -> Any:
    """A parsed JSON context block of ``request`` (never ``None`` in these tests)."""
    value = _block_value(request, label)
    assert value is not None
    return value


def _of(agent: FakeAgent, task: str) -> list[AskRequest]:
    return [request for request in agent.requests if request.task == task]


async def test_a_burst_of_one_asks_exactly_what_ingest_asks_today() -> None:
    """The new path's jurisdiction request equals today's byte for byte: same task, framing,
    question, context blocks, budget and attachments."""
    old, old_agent, _ = build(
        {"ingest.gate": GATE, "ingest.extract": EXTRACT, "ingest.jurisdiction": JURISDICTION}
    )
    new, new_agent, _ = build(
        {"ingest.gate": GATE, "ingest.extract": EXTRACT, "ingest.jurisdiction": JURISDICTION}
    )
    event = message()
    await old.ingest(SPACE, event, skip_gate=False, decision_id=DECISION)

    prepared = await new.prepare(SPACE, event, decision_id=DECISION)
    assert isinstance(prepared, Prepared)
    await new.judge(SPACE, (prepared,), decision_id=DECISION)

    (old_asked,) = _of(old_agent, "ingest.jurisdiction")
    (new_asked,) = _of(new_agent, "ingest.jurisdiction")
    assert new_asked == old_asked
    assert tasks(new_agent) == tasks(old_agent)


async def test_a_permanent_extract_failure_prepares_the_skip_ingest_returns_today() -> None:
    script: dict[str, Any] = {
        "ingest.gate": GATE,
        "ingest.extract": PermanentInferenceError("replay miss"),
    }
    old, _, _ = build(script)
    new, _, _ = build(script)
    event = message()
    today = await old.ingest(SPACE, event, skip_gate=False, decision_id=DECISION)

    outcome = await new.prepare(SPACE, event, decision_id=DECISION)

    assert isinstance(outcome, SurfaceProposal)
    assert outcome.skipped == today.skipped == "ingest.extract: replay miss"
    assert outcome.rationale == today.rationale
    assert outcome.deltas == today.deltas == ()


async def test_one_burst_ask_carries_every_event_and_record() -> None:
    ingestor, agent, _ = build(
        {
            "ingest.gate": GATE,
            "ingest.extract": EXTRACT,
            "ingest.burst_jurisdiction": burst(observe(0, 0.7), observe(1, 0.7)),
        }
    )
    first = await ingestor.prepare(SPACE, message(message_id=EVENT), decision_id=DECISION)
    second = await ingestor.prepare(
        SPACE,
        message(message_id=EVENT2, kind="workout.session_done", app="workout"),
        decision_id=DECISION,
    )
    assert isinstance(first, Prepared)
    assert isinstance(second, Prepared)
    proposal = await ingestor.judge(SPACE, (first, second), decision_id=DECISION)

    (asked,) = _of(agent, "ingest.burst_jurisdiction")
    assert prompts.BURST_JURISDICTION_FRAMING.strip() in asked.instructions
    assert prompts.BURST_ADDITION.strip() in asked.instructions
    assert prompts.RESPONDS_ADDITION.strip() in asked.instructions
    assert asked.question == prompts.JURISDICTION_QUESTION
    assert [block.label for block in asked.context] == [
        "CATEGORIES",
        "VERBS",
        "SURFACE_EXTERNAL",
        "SURFACE_INTERNAL",
        "EVENTS",
        "RECORDS",
        "NOW",
    ]
    events_block = _block(asked, "EVENTS")
    assert [item["id"] for item in events_block] == [EVENT, EVENT2]
    assert [item["summary"] for item in events_block] == ["a logged meal", "a logged meal"]
    assert [item["source"] for item in events_block] == ["diet", "workout"]
    records_block = _block(asked, "RECORDS")
    assert [item["index"] for item in records_block] == [0, 1]
    assert [item["event_id"] for item in records_block] == [EVENT, EVENT2]
    assert asked.budget.max_tokens == 8192
    assert asked.budget.effort == "low"
    assert proposal.cost.calls == 5, "two gates, two extracts, one burst jurisdiction"


async def test_a_burst_ask_carries_no_attachments_even_when_its_events_have_pictures() -> None:
    """#601, §13.3: the burst reads the records extract wrote, so the photos stop at extract."""
    ingestor, agent, _ = build(
        {
            "ingest.gate": GATE,
            "ingest.extract": EXTRACT,
            "ingest.burst_jurisdiction": burst(observe(0, 0.7), observe(1, 0.7)),
        }
    )
    photo = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8" + b"x" * 16).decode()
    resource = ResourceRef(uri=photo, mime_type="image/jpeg", title="lunch.jpg")
    first = await ingestor.prepare(
        SPACE, message(message_id=EVENT, resources=[resource]), decision_id=DECISION
    )
    second = await ingestor.prepare(
        SPACE,
        message(
            message_id=EVENT2,
            kind="workout.session_done",
            app="workout",
            resources=[resource],
        ),
        decision_id=DECISION,
    )
    assert isinstance(first, Prepared)
    assert isinstance(second, Prepared)
    await ingestor.judge(SPACE, (first, second), decision_id=DECISION)

    assert [len(request.attachments) for request in _of(agent, "ingest.gate")] == [1, 1]
    assert [len(request.attachments) for request in _of(agent, "ingest.extract")] == [1, 1]
    (asked,) = _of(agent, "ingest.burst_jurisdiction")
    assert asked.attachments == ()
    assert asked.budget.max_seconds is None  # the deployment's per-ask limit decides (#564)


async def test_an_application_acts_as_the_event_of_the_record_it_binds() -> None:
    """A record-bound application acts as that record's event's app; one without a record acts
    as the first event's — the burst's counterpart of a chunk's actor rules."""
    ingestor, _, state = build(
        {
            "ingest.gate": GATE,
            "ingest.extract": EXTRACT,
            "ingest.burst_jurisdiction": burst(
                observe(1, 0.7),
                {"verb": "reinforce", "args": {"entry": "s1"}, "reason": "no record bound"},
            ),
        }
    )
    await seed(state, entry("s1", until=None))
    first = await ingestor.prepare(SPACE, message(message_id=EVENT), decision_id=DECISION)
    second = await ingestor.prepare(
        SPACE,
        message(message_id=EVENT2, kind="workout.session_done", app="workout"),
        decision_id=DECISION,
    )
    assert isinstance(first, Prepared)
    assert isinstance(second, Prepared)
    proposal = await ingestor.judge(SPACE, (first, second), decision_id=DECISION)

    entries = entries_of(proposal)
    (created,) = (item for item in entries.values() if item.entry_id != "s1")
    assert [replica.event_id for replica in created.evidence] == [EVENT2], (
        "the bound record's event"
    )
    assert [replica.event_id for replica in entries["s1"].evidence] == [EVENT], "the first event's"


async def test_an_unplaced_item_is_attached_to_its_own_event() -> None:
    ingestor, _, _ = build(
        {
            "ingest.gate": GATE,
            "ingest.extract": EXTRACT,
            "ingest.burst_jurisdiction": burst(
                observe(0, 0.7),
                observe(1, 0.7),
                unplaced=[{"event_id": EVENT2, "what": "an invitation PPMA sent"}],
            ),
        }
    )
    first = await ingestor.prepare(SPACE, message(message_id=EVENT), decision_id=DECISION)
    second = await ingestor.prepare(
        SPACE,
        message(message_id=EVENT2, kind="workout.session_done", app="workout"),
        decision_id=DECISION,
    )
    assert isinstance(first, Prepared)
    assert isinstance(second, Prepared)
    proposal = await ingestor.judge(SPACE, (first, second), decision_id=DECISION)

    entries = entries_of(proposal)
    marked = [item for item in entries.values() if item.unplaced is not None]
    (only,) = marked
    assert [replica.event_id for replica in only.evidence] == [EVENT2], "event B's entries, not A's"
    assert only.unplaced is not None
    assert only.unplaced.presupposes == "an invitation PPMA sent"
    assert only.unplaced.app == "workout"
    assert proposal.wake is not None
    assert "unplaced" in proposal.wake.kinds
    assert f"unplaced:{only.entry_id}" in proposal.wake.refs


def test_the_burst_budget_grows_with_the_burst_up_to_its_cap() -> None:
    """Review F4: a fixed cap cut larger bursts off, so the budget is one jurisdiction cap per
    event, up to ``BURST_JURISDICTION_CAP``."""
    from ppma.core.ingestor import prompts

    assert prompts.burst_jurisdiction_budget(2).max_tokens == 8192
    assert prompts.burst_jurisdiction_budget(3).max_tokens == 12288
    assert prompts.burst_jurisdiction_budget(8).max_tokens == prompts.BURST_JURISDICTION_CAP
    assert prompts.burst_jurisdiction_budget(3).effort == "low"
