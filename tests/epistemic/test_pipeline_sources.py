"""Item-grain command provenance: proposed memory sources become ``memory`` basis refs."""

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel

from ppma.adapters.storage.memory import InMemoryStateStore
from ppma.epistemic._pipeline_plans import ActionPlan, DispatchCandidate, ToolCandidate
from ppma.epistemic.pipeline import Pipeline
from ppma.epistemic.triggers import BACKGROUND, SurfaceChangedTrigger
from ppma.gateway import (
    DecideRequest,
    Decision,
    Extraction,
    GenerateRequest,
    Generation,
    ModelProvenance,
    Usage,
)
from ppma.persistence.read import CommitProvenance
from ppma.persistence.write import StateChange

NOW = datetime(2026, 10, 13, 6, tzinfo=UTC)
PROVENANCE = ModelProvenance(adapter="stub", model="stub", at=NOW)
COMMIT = CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW)


class StubGenerator:
    """Return a fixed action plan as generated JSON."""

    def __init__(self, plan: ActionPlan) -> None:
        self._plan = plan

    async def generate(self, request: GenerateRequest) -> Generation:
        return Generation(text=self._plan.model_dump_json(), usage=Usage(), provenance=PROVENANCE)

    async def stream(self, request: GenerateRequest) -> Any:
        yield self._plan.model_dump_json()


class StubExtractor:
    """Parse the generated JSON back into the requested schema."""

    async def extract[T: BaseModel](
        self, content: str, schema: type[T], *, task: str
    ) -> Extraction[T]:
        return Extraction(
            value=schema.model_validate_json(content),
            confidence=None,
            calibrated=False,
            provenance=PROVENANCE,
        )


class StubDecider:
    """Always issue, with a calibrated probability."""

    async def decide(self, request: DecideRequest) -> Decision:
        return Decision(
            value="issue",
            probabilities={option: 0.9 if option == "issue" else 0.1 for option in request.options},
            calibrated=True,
            provenance=PROVENANCE,
        )


async def state_with_statement(*statement_ids: str) -> InMemoryStateStore:
    state = InMemoryStateStore(clock=lambda: NOW)
    changes = [
        StateChange(
            key=f"memory/about_me/statements/{statement_id}",
            value={"text": statement_id, "confidence": 1.0, "origin": "user", "editable": True},
        )
        for statement_id in statement_ids
    ]
    await state.commit("demo", tuple(changes), COMMIT)
    return state


async def run_action(state: InMemoryStateStore, plan: ActionPlan) -> Any:
    pipeline = Pipeline(
        state, StubExtractor(), StubGenerator(plan), StubDecider(), clock=lambda: NOW
    )
    trigger = SurfaceChangedTrigger(
        space="demo",
        diff=("surface/hubs/h1",),
        at=NOW,
        version=await state.version("demo"),
    )
    return await pipeline.run(trigger, BACKGROUND)


@pytest.mark.anyio
async def test_memory_sources_become_basis_refs_right_after_the_state_refs() -> None:
    state = await state_with_statement("item-1")
    plan = ActionPlan(
        commands=[
            ToolCandidate(
                target="calendar",
                type="calendar.add_block",
                args={},
                rationale="usual weekly tennis",
                sources=["item-1", "item-1"],
            )
        ]
    )
    decision = await run_action(state, plan)
    assert decision is not None
    kinds = [ref.kind for ref in decision.basis]
    assert kinds[:2] == ["state", "memory"]
    assert [ref.ref for ref in decision.basis if ref.kind == "memory"] == ["item-1"]
    assert len(decision.commands) == 1


@pytest.mark.anyio
async def test_an_unknown_source_is_dropped_and_the_command_still_issues() -> None:
    state = await state_with_statement("item-1")
    plan = ActionPlan(
        commands=[
            ToolCandidate(
                target="calendar",
                type="calendar.add_block",
                args={},
                rationale="ghost proposal",
                sources=["ghost"],
            )
        ]
    )
    decision = await run_action(state, plan)
    assert decision is not None
    assert not [ref for ref in decision.basis if ref.kind == "memory"]
    assert len(decision.commands) == 1


@pytest.mark.anyio
async def test_a_dispatch_proposal_records_its_memory_sources() -> None:
    state = await state_with_statement("item-2")
    plan = ActionPlan(
        dispatch=DispatchCandidate(
            title="Review",
            goal="Review",
            completion_criteria=["criterion"],
            return_to="megaentrance",
            sources=["item-2"],
        )
    )
    decision = await run_action(state, plan)
    assert decision is not None
    assert [ref.ref for ref in decision.basis if ref.kind == "memory"] == ["item-2"]
