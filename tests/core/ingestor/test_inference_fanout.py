"""#677: pin the exact offline model-call budget of each ordinary intake route.

These are the reference trajectories for future call consolidation. A change
that removes an ask must deliberately update this matrix and preserve the
privacy/context and unplaced-response tests, not just reduce raw call count.
"""

from collections.abc import Mapping
from typing import Any

import pytest

from ppma.core.facade.events import skip_gate as route_skip_gate
from tests.core.ingestor.helpers import (
    DECISION,
    SPACE,
    build,
    extract,
    gate,
    intake,
    jurisdiction,
    message,
    record,
    tasks,
    user_request,
)

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    ("route", "answers", "skip_gate", "command", "expected"),
    [
        (
            "noise",
            {"ingest.gate": gate("noise", [], "a heartbeat")},
            False,
            None,
            ("ingest.gate",),
        ),
        (
            "ordinary event",
            {
                "ingest.gate": gate("digest", ["fact"]),
                "ingest.extract": extract(record("fact", "a fact")),
                "ingest.jurisdiction": jurisdiction(),
            },
            False,
            None,
            ("ingest.gate", "ingest.extract", "ingest.jurisdiction"),
        ),
        (
            "second category pass",
            {
                "ingest.gate": gate("digest", ["fact"]),
                "ingest.extract": [
                    extract(record("fact", "one"), other=["goal"]),
                    extract(record("goal", "two")),
                ],
                "ingest.jurisdiction": jurisdiction(),
            },
            False,
            None,
            ("ingest.gate", "ingest.extract", "ingest.extract", "ingest.jurisdiction"),
        ),
        (
            "command outcome with no new evidence",
            {"ingest.extract": extract()},
            True,
            {"type": "resources.read"},
            ("ingest.extract",),
        ),
        (
            "answer to a user question with no records",
            {"ingest.extract": extract(), "ingest.jurisdiction": jurisdiction()},
            True,
            {"type": "ui.ask"},
            ("ingest.extract", "ingest.jurisdiction"),
        ),
        (
            "empty extracted records but possible unplaced action",
            {
                "ingest.gate": gate("digest", ["fact"]),
                "ingest.extract": extract(),
                "ingest.jurisdiction": {
                    "apply": [],
                    "deviations": ["an unexpected reply"],
                    "unplaced": ["an earlier invitation"],
                },
            },
            False,
            None,
            ("ingest.gate", "ingest.extract", "ingest.jurisdiction"),
        ),
    ],
)
async def test_single_event_fanout_budget(
    route: str,
    answers: Mapping[str, Any],
    skip_gate: bool,
    command: Mapping[str, Any] | None,
    expected: tuple[str, ...],
) -> None:
    ingestor, agent, _ = build(answers)
    proposal = await ingestor.ingest(
        SPACE,
        message(kind="command.outcome") if command is not None else message(),
        skip_gate=skip_gate,
        command=command,
        decision_id=DECISION,
    )
    assert proposal.skipped is None, route
    assert tasks(agent) == list(expected), route
    assert proposal.cost.calls == len(expected), route
    assert sum(request.task == "ingest.extract" for request in agent.requests) <= 2
    cost = [ref.ref for ref in proposal.basis if ref.kind == "cost"]
    assert cost == [f"calls={len(expected)} in=0 out=0"], route
    if route == "empty extracted records but possible unplaced action":
        assert "unplaced: an earlier invitation" in proposal.rationale
        assert "deviation: an unexpected reply" in proposal.rationale


async def test_user_request_skips_gate_and_takes_one_intake_ask() -> None:
    """#858: a user request never reaches the gate, and its content is asked for once — the one
    ``ingest.intake`` ask does extract's and jurisdiction's jobs together."""
    ingestor, agent, _ = build({"ingest.intake": intake()})
    user = user_request()
    assert route_skip_gate(user) is True
    assert route_skip_gate(message()) is False
    proposal = await ingestor.ingest(
        SPACE, user, skip_gate=route_skip_gate(user), decision_id=DECISION
    )
    assert tasks(agent) == ["ingest.intake"]
    assert proposal.cost.calls == 1
    assert proposal.skipped is None
    assert proposal.wake is not None, "user request fallback must still surface"


async def test_event_extract_does_not_receive_surface_context() -> None:
    """Gate and jurisdiction see surfaces; the event-only extract must not."""
    ingestor, agent, _ = build(
        {
            "ingest.gate": gate("digest", ["fact"]),
            "ingest.extract": extract(record("fact", "an ordinary fact")),
            "ingest.jurisdiction": jurisdiction(),
        }
    )
    await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    requests = agent.requests
    for index, should_see_surface in [(0, True), (1, False), (2, True)]:
        names = {block.label for block in requests[index].context}
        assert ("SURFACE_EXTERNAL" in names) is should_see_surface
        assert ("SURFACE_INTERNAL" in names) is should_see_surface
    assert "EVENT" in {block.label for block in requests[1].context}
