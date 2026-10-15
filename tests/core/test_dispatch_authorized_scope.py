"""A plan's dispatch must carry an authorized scope before it may propose effects (PPMA#244)."""

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel

from ppma.core.pipeline import Pipeline
from ppma.core.pipeline.dispatch_scope import scope_problems
from ppma.core.pipeline.plans import ActionPlan, DispatchCandidate
from ppma.core.triggers import BACKGROUND, SurfaceChangedTrigger
from ppma.hyper_agent.ports import (
    DecideRequest,
    Decision,
    Extraction,
    GenerateRequest,
    Generation,
    ModelProvenance,
    Usage,
)
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange

NOW = datetime(2026, 10, 17, 8, tzinfo=UTC)
PROVENANCE = ModelProvenance(adapter="stub", model="stub", at=NOW)
COMMIT = CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW)

SCOPE: dict[str, Any] = {
    "max_commands": 1,
    "rules": [
        {"path": "commands.*.target", "equals": "mail"},
        {"path": "commands.*.type", "equals": "mail.send"},
    ],
}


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
        payload = json.loads(content)
        if isinstance(payload, dict) and "review" in payload:
            content = str(payload["review"])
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


async def state_with_manifest() -> InMemoryStateStore:
    """A state whose mail manifest declares ``mail.send`` as an effect tool."""
    state = InMemoryStateStore(clock=lambda: NOW)
    await state.commit(
        "_ppma",
        (
            StateChange(
                key="apps/mail/manifest",
                value={
                    "app": "mail",
                    "version": "1",
                    "display_name": "Mail",
                    "tools": [{"name": "mail.send", "effect": "external"}],
                },
            ),
        ),
        COMMIT,
    )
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


def dispatch(*, tool_scope: list[str], scope: dict[str, Any] | None) -> DispatchCandidate:
    return DispatchCandidate(
        title="Draft",
        goal="Draft",
        completion_criteria=["criterion"],
        tool_scope=tool_scope,
        return_to="megaentrance",
        authorized_scope=scope,
    )


@pytest.mark.anyio
async def test_a_valid_scope_is_added_to_the_dispatch_context() -> None:
    state = await state_with_manifest()
    decision = await run_action(
        state, ActionPlan(dispatch=dispatch(tool_scope=["mail.send"], scope=SCOPE))
    )

    assert decision is not None
    assert decision.dispatch is not None
    context = {item.ref: item.content for item in decision.dispatch.context}
    assert context["authorized_scope"] == json.dumps(SCOPE, sort_keys=True)


@pytest.mark.anyio
async def test_a_missing_scope_for_an_effect_tool_is_not_queued() -> None:
    state = await state_with_manifest()
    decision = await run_action(
        state, ActionPlan(dispatch=dispatch(tool_scope=["mail.send"], scope=None))
    )

    assert decision is not None
    assert decision.dispatch is None
    assert "authorized_scope" in decision.rationale


@pytest.mark.anyio
async def test_an_invalid_scope_for_an_effect_tool_is_not_queued() -> None:
    state = await state_with_manifest()
    decision = await run_action(
        state,
        ActionPlan(dispatch=dispatch(tool_scope=["mail.send"], scope={"max_commands": 0})),
    )

    assert decision is not None
    assert decision.dispatch is None
    assert "invalid" in decision.rationale


@pytest.mark.anyio
async def test_a_read_only_tool_needs_no_scope() -> None:
    state = await state_with_manifest()
    await state.commit(
        "_ppma",
        (
            StateChange(
                key="apps/mail/manifest",
                value={
                    "app": "mail",
                    "version": "1",
                    "display_name": "Mail",
                    "tools": [
                        {"name": "mail.send", "effect": "external"},
                        {"name": "mail.read", "effect": "none"},
                    ],
                },
            ),
        ),
        COMMIT,
    )
    decision = await run_action(
        state, ActionPlan(dispatch=dispatch(tool_scope=["mail.read"], scope=None))
    )

    assert decision is not None
    assert decision.dispatch is not None


@pytest.mark.anyio
async def test_an_unknown_return_to_is_noted_but_still_queued() -> None:
    # A model may set return_to to a non-app ("user"); the dispatch still runs, and the rationale
    # records why no report can be delivered back (PPMA#248).
    state = await state_with_manifest()
    decision = await run_action(
        state, ActionPlan(dispatch=dispatch(tool_scope=["mail.send"], scope=SCOPE))
    )

    assert decision is not None
    assert decision.dispatch is not None
    assert "dispatch return_to 'megaentrance' is not an app" in decision.rationale


def test_scope_problems_accepts_the_documented_shapes() -> None:
    assert scope_problems(SCOPE) == []
    assert scope_problems({"max_commands": 2, "unique_paths": ["commands.*.args.to"]}) == []
    correlated = {
        "max_commands": 1,
        "rules": [
            {
                "path": "commands.*",
                "by": "args.to",
                "text": "args.body",
                "contains": {"alex@example.com": ["14:00"]},
            }
        ],
    }
    assert scope_problems(correlated) == []


def test_scope_problems_rejects_a_malformed_scope() -> None:
    assert scope_problems("nope") == ["scope must be an object"]
    assert scope_problems({}) == ["max_commands must be an integer >= 1"]
    assert scope_problems({"max_commands": 1, "rules": [{"path": 3}]})
    assert scope_problems({"max_commands": 1, "rules": [{"path": "a.b"}]})
