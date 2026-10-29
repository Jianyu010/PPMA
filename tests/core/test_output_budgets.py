"""#688, #858: ``ingest.extract``, ``ingest.jurisdiction``, ``ingest.intake`` and
``command.decide`` ask with their output budgets, and an answer cut off at the budget is applied
nowhere. #677: ``ingest.gate``, ``ingest.trim`` and ``command.exit_check`` name an effort too, so
none runs at the engine's own default (``xhigh`` in an owner's Codex config)."""

import pytest

from ppma.core.commander import prompts as commander_prompts
from ppma.core.ingestor import prompts as ingestor_prompts
from ppma.core.ingestor import trim_slices
from ppma.core.ingestor.surfaces import load as load_surfaces
from ppma.core.surface.render import DEFAULT_THRESHOLD
from ppma.hyper_agent.adapters.agents._render import TRUNCATED
from ppma.hyper_agent.ports.ask import AskBudget
from ppma.hyper_agent.ports.errors import AnswerShapeError
from tests.core.commander.helpers import decide
from tests.core.commander.test_exit_check import _check
from tests.core.commander.test_wake import _wake
from tests.core.ingestor.helpers import (
    DECISION,
    SPACE,
    at,
    build,
    entry,
    extract,
    gate,
    intake,
    jurisdiction,
    message,
    observe,
    record,
    seed,
    user_request,
)

pytestmark = pytest.mark.anyio


def test_the_budgets_bound_output_and_effort() -> None:
    for budget in (
        ingestor_prompts.EXTRACT_BUDGET,
        ingestor_prompts.JURISDICTION_BUDGET,
        ingestor_prompts.INTAKE_BUDGET,
        commander_prompts.DECIDE_BUDGET,
    ):
        assert budget.max_tokens is not None
        assert budget.max_seconds == AskBudget().max_seconds
    assert ingestor_prompts.EXTRACT_BUDGET.effort == "low"
    assert ingestor_prompts.JURISDICTION_BUDGET.effort == "low"
    assert ingestor_prompts.INTAKE_BUDGET.effort == "low"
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


async def test_extract_jurisdiction_and_intake_ask_with_their_budgets() -> None:
    ingestor, agent, _ = build(
        {"ingest.extract": extract(record()), "ingest.jurisdiction": jurisdiction(observe())}
    )
    await ingestor.ingest(
        SPACE, message(kind="command.outcome"), skip_gate=True, decision_id=DECISION
    )
    budgets = {request.task: request.budget for request in agent.requests}
    assert budgets["ingest.jurisdiction"] == ingestor_prompts.JURISDICTION_BUDGET
    assert budgets["ingest.extract"] == ingestor_prompts.EXTRACT_BUDGET

    ingestor, agent, _ = build({"ingest.intake": intake(record(), apply=(observe(),))})
    await ingestor.ingest(SPACE, user_request(), skip_gate=True, decision_id=DECISION)
    assert agent.requests[0].budget == ingestor_prompts.INTAKE_BUDGET


def test_every_core_budget_names_an_effort() -> None:
    # #677: an ask with no effort ran at the engine's default, xhigh on the owner's Codex install.
    assert ingestor_prompts.GATE_BUDGET.effort == "low"
    assert ingestor_prompts.GATE_BUDGET.max_tokens is not None
    assert ingestor_prompts.TRIM_BUDGET.effort == "low"
    assert ingestor_prompts.TRIM_BUDGET.max_tokens is None  # a trim's answer is long by design
    assert commander_prompts.EXIT_BUDGET.effort == "low"
    assert commander_prompts.EXIT_BUDGET.max_tokens is not None
    assert ingestor_prompts.BATCH_BUDGET.effort == "low"
    assert ingestor_prompts.BATCH_BUDGET.max_tokens is None  # one answer covers a whole chunk


async def test_gate_and_trim_ask_with_their_budgets() -> None:
    ingestor, agent, _ = build(
        {
            "ingest.gate": gate(),
            "ingest.extract": extract(record()),
            "ingest.jurisdiction": jurisdiction(observe()),
        }
    )
    await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    budgets = {request.task: request.budget for request in agent.requests}
    assert budgets["ingest.gate"] == ingestor_prompts.GATE_BUDGET

    ingestor, agent, state = build({"ingest.trim": jurisdiction()})
    await seed(state, entry("s1", until=at(5)))
    # #1279 F5: a surface above its trigger, so the trim asks rather than only running its rules.
    measured = (await load_surfaces(state, SPACE, thresholds={}, default=DEFAULT_THRESHOLD)).size()
    await ingestor.trim(SPACE, measured=measured, threshold=measured - 1, decision_id=DECISION)
    assert agent.requests[0].task == "ingest.trim"
    # The trim's own budget, its wall time bounded by what is left of the pass (#1148 F1); the
    # pass, not a constant, is the bound, since ``TRIM_BUDGET`` names none (#564).
    trim_budget = agent.requests[0].budget
    assert (trim_budget.effort, trim_budget.max_tokens) == ("low", None)
    assert trim_budget.max_seconds is not None
    assert 0 < trim_budget.max_seconds <= trim_slices.TRIM_PASS_SECONDS


async def test_exit_check_asks_with_its_budget() -> None:
    _, agent = await _check({"verdict": "let_go", "reason": "done"})
    assert agent.requests[0].budget == commander_prompts.EXIT_BUDGET


async def test_decide_asks_with_its_budget() -> None:
    _, agent = await _wake(decide())
    assert agent.requests[0].budget == commander_prompts.DECIDE_BUDGET


async def test_a_cut_off_intake_applies_no_verb_and_is_recorded() -> None:
    cut = AnswerShapeError(f"task=ingest.intake: broke its shape twice: $: {TRUNCATED}")
    ingestor, _, _ = build({"ingest.intake": cut})
    proposal = await ingestor.ingest(SPACE, user_request(), skip_gate=True, decision_id=DECISION)
    failures = [ref for ref in proposal.basis if ref.kind == "failure"]
    assert [(ref.ref, TRUNCATED in (ref.note or "")) for ref in failures] == [
        ("ingest.intake", True)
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
