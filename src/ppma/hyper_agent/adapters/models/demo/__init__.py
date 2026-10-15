"""Hand-written south-port inference over actual demo facts and committed context.

These fixtures are explicitly attributed, deterministic inference substitutes. They consume
state and guide data; no director beat or event id selects an app-facing command.
"""

import json
from collections.abc import AsyncIterator, Callable
from datetime import datetime
from typing import Any

from pydantic import BaseModel

from ppma.hyper_agent.adapters.models.demo.actions import propose
from ppma.hyper_agent.adapters.models.demo.intake import interpret
from ppma.hyper_agent.ports import (
    DecideRequest,
    Decision,
    Extraction,
    GenerateRequest,
    Generation,
    ModelProvenance,
    Usage,
)

BUILTIN_DEMO = "builtin:demo-health"
"""Provenance label of PPMA's built-in hand-written health inference (not a suite-authored pack)."""


class DemoInference:
    """Extractor, generator and calibrated fixture decider wired at the south boundary."""

    def __init__(self, *, clock: Callable[[], datetime]) -> None:
        self._clock = clock

    def _provenance(self) -> ModelProvenance:
        return ModelProvenance(adapter=BUILTIN_DEMO, model="hand-written", at=self._clock())

    async def extract[T: BaseModel](
        self, content: str, schema: type[T], *, task: str
    ) -> Extraction[T]:
        context = json.loads(content)
        if task == "surface.action_plan" and "review" in context:
            context = json.loads(context["review"])
        value = interpret(context) if task == "memory.interpret" else context
        return Extraction(
            value=schema.model_validate(value),
            confidence=None,
            calibrated=False,
            provenance=self._provenance(),
        )

    async def generate(self, request: GenerateRequest) -> Generation:
        context: dict[str, Any] = json.loads(request.messages[-1].content)
        value = (
            propose(context) if request.task == "surface.action" else {"rationale": "No fixture"}
        )
        return Generation(text=json.dumps(value), usage=Usage(), provenance=self._provenance())

    async def stream(self, request: GenerateRequest) -> AsyncIterator[str]:
        yield (await self.generate(request)).text

    async def decide(self, request: DecideRequest) -> Decision:
        chosen = "attend" if request.task == "runtime.triage" else "issue"
        if chosen not in request.options:
            chosen = request.options[0]
        probability = 0.97 if request.task == "surface.command" else 0.9
        others = len(request.options) - 1
        return Decision(
            value=chosen,
            probabilities={
                option: probability if option == chosen else (1 - probability) / others
                for option in request.options
            },
            calibrated=True,
            provenance=self._provenance(),
        )
