"""#688: ``ingest.extract``, ``ingest.jurisdiction`` and ``command.decide`` ask with their output
budgets, and an answer cut off at the budget is applied nowhere."""

import pytest

from ppma.core.commander import prompts as commander_prompts
from ppma.core.ingestor import prompts as ingestor_prompts
from ppma.hyper_agent.adapters.agents._render import TRUNCATED
from ppma.hyper_agent.ports.ask import AskBudget
from ppma.hyper_agent.ports.errors import AnswerShapeError
from tests.core.commander.helpers import decide
from tests.core.commander.test_wake import _wake
from tests.core.ingestor.helpers import (
    DECISION,
    SPACE,
    build,
    extract,
    jurisdiction,
    observe,
    record,
    user_request,
)

pytestmark = pytest.mark.anyio


def test_the_budgets_bound_output_and_effort() -> None:
    for budget in (
        ingestor_prompts.EXTRACT_BUDGET,
        ingestor_prompts.JURISDICTION_BUDGET,
        commander_prompts.DECIDE_BUDGET,
    ):
        assert budget.max_tokens is not None
        assert budget.max_seconds == AskBudget().max_seconds
    assert ingestor_prompts.EXTRACT_BUDGET.effort == "low"
    assert ingestor_prompts.JURISDICTION_BUDGET.effort == "low"
    assert commander_prompts.DECIDE_BUDGET.effort == "medium"


def test_the_framings_ask_for_an_answer_without_deliberation() -> None:
    # #688: the long tail was reasoning weighing alternatives and re-checking dates.
    for framing in (ingestor_prompts.JURISDICTION_FRAMING, commander_prompts.DECIDE_FRAMING):
        flat = " ".join(framing.split())
        assert "Decide without deliberating" in flat
        assert "re-check dates, weekdays or arithmetic" in flat
    for framing in (
        ingestor_prompts.EXTRACT_FRAMING,
        ingestor_prompts.EXTRACT_OUTCOME_FRAMING,
        ingestor_prompts.EXTRACT_ASK_ANSWER_FRAMING,
    ):
        flat = " ".join(framing.split())
        assert "Extract without deliberating" in flat
        assert "re-check dates, weekdays or arithmetic" in flat


async def test_extract_and_jurisdiction_ask_with_their_budgets() -> None:
    ingestor, agent, _ = build(
        {"ingest.extract": extract(record()), "ingest.jurisdiction": jurisdiction(observe())}
    )
    await ingestor.ingest(SPACE, user_request(), skip_gate=True, decision_id=DECISION)
    budgets = {request.task: request.budget for request in agent.requests}
    assert budgets["ingest.jurisdiction"] == ingestor_prompts.JURISDICTION_BUDGET
    assert budgets["ingest.extract"] == ingestor_prompts.EXTRACT_BUDGET


async def test_decide_asks_with_its_budget() -> None:
    _, agent = await _wake(decide())
    assert agent.requests[0].budget == commander_prompts.DECIDE_BUDGET


async def test_a_cut_off_jurisdiction_applies_no_verb_and_is_recorded() -> None:
    cut = AnswerShapeError(f"task=ingest.jurisdiction: broke its shape twice: $: {TRUNCATED}")
    ingestor, _, _ = build({"ingest.extract": extract(record()), "ingest.jurisdiction": cut})
    proposal = await ingestor.ingest(SPACE, user_request(), skip_gate=True, decision_id=DECISION)
    failures = [ref for ref in proposal.basis if ref.kind == "failure"]
    assert [(ref.ref, TRUNCATED in (ref.note or "")) for ref in failures] == [
        ("ingest.jurisdiction", True)
    ]
    # Only the Core's own fallback for the request (rule 2) is written, no model verb.
    assert "surfaces by the core rule" in proposal.rationale


async def test_a_cut_off_decide_is_skipped_and_issues_nothing() -> None:
    cut = AnswerShapeError(f"task=command.decide: answer broke its shape twice: $: {TRUNCATED}")
    proposal, _ = await _wake(cut)
    assert proposal.skipped is not None
    assert TRUNCATED in proposal.skipped
    assert proposal.commands == ()
    assert proposal.dispatch is None
    assert proposal.plans == ()
