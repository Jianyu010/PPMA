"""One bounded chat-completions call per dispatch at the ``Harness`` port (PPMA#79).

``LLMHarness`` asks the configured model for one JSON answer shaped like the Core's dispatch
review, then returns a ``DispatchResult`` — still a PROPOSAL the Epistemic Core reviews before any
effect (AGENTS.md invariant 4). It never executes a tool and never writes a file: ``artifacts`` is
always empty and ``max_wall_seconds`` is the HTTP timeout. A model answer that does not validate is
retried once, then reported as ``failed`` without raising.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ppma.hyper_agent.adapters.models._llm_prompts import framing_for
from ppma.hyper_agent.adapters.models.llm import Completion, LLMClient, LLMError
from ppma.hyper_agent.ports import (
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
    ModelProvenance,
    Usage,
)


class _HarnessAnswer(BaseModel):
    """The JSON answer schema the model must satisfy (a proposal, not state)."""

    model_config = ConfigDict(extra="ignore")
    outcome: Literal["completed", "failed", "stopped"]
    report: str = ""
    evidence: list[str] = Field(default_factory=list)
    proposed_delta: dict[str, Any] | None = None


def _add_usage(total: Usage, extra: Usage) -> Usage:
    """Sum two calls' usage so a retried dispatch still reports its true budget spend."""
    return Usage(
        input_tokens=total.input_tokens + extra.input_tokens,
        output_tokens=total.output_tokens + extra.output_tokens,
        cost_usd=total.cost_usd + extra.cost_usd,
    )


class LLMHarness:
    """A ``Harness`` backed by one JSON-mode chat-completion per envelope."""

    def __init__(self, client: LLMClient, *, clock: Callable[[], datetime]) -> None:
        self._client = client
        self._clock = clock

    @property
    def name(self) -> str:
        """The adapter id recorded in provenance."""
        return "llm"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        """Ask the model for a bounded proposal; never execute a tool or write a file."""
        if envelope.budget.max_wall_seconds <= 0:
            return self._result(envelope, DispatchOutcome.TIMED_OUT, "dispatch budget is spent")
        prompt = {
            "goal": envelope.goal,
            "completion_criteria": list(envelope.completion_criteria),
            "context": {item.ref: item.content for item in envelope.context},
            "tool_scope": list(envelope.tool_scope),
            "stop_conditions": list(envelope.stop_conditions),
        }
        messages: list[dict[str, str]] = [
            {"role": "system", "content": framing_for("dispatch.run")},
            {"role": "user", "content": json.dumps(prompt, sort_keys=True)},
        ]
        timeout = float(envelope.budget.max_wall_seconds)
        completion = None
        answer = None
        usage = Usage()
        budget_tokens = envelope.budget.max_tokens
        for attempt in (0, 1):
            # Enforce the token budget before each call and cap the call's output to what is left.
            remaining: int | None = None
            if budget_tokens is not None:
                remaining = budget_tokens - usage.input_tokens - usage.output_tokens
                if remaining <= 0:
                    return self._result(
                        envelope,
                        DispatchOutcome.BUDGET_EXCEEDED,
                        f"token budget spent ({budget_tokens} tokens)",
                        usage=usage,
                        completion=completion,
                    )
            try:
                completion = await self._client.complete(
                    "dispatch.run",
                    messages,
                    json_mode=True,
                    timeout=timeout,
                    max_tokens=remaining,
                )
                usage = _add_usage(usage, completion.usage)
                answer = _HarnessAnswer.model_validate_json(completion.text)
                break
            except ValidationError as exc:
                if attempt == 0:
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                f"Your previous answer was invalid: {exc}\n"
                                "Reply again with only valid JSON matching the schema."
                            ),
                        }
                    )
                    continue
                return self._result(
                    envelope,
                    DispatchOutcome.FAILED,
                    f"llm harness returned invalid JSON: {exc}",
                    usage=usage,
                    completion=completion,
                )
            except LLMError as exc:
                return self._result(envelope, DispatchOutcome.FAILED, str(exc), usage=usage)
        assert completion is not None
        assert answer is not None
        return self._result(
            envelope,
            DispatchOutcome(answer.outcome),
            answer.report,
            evidence=tuple(answer.evidence),
            proposed_delta=answer.proposed_delta,
            usage=usage,
            completion=completion,
        )

    def _result(
        self,
        envelope: DispatchEnvelope,
        outcome: DispatchOutcome,
        report: str,
        *,
        evidence: tuple[str, ...] = (),
        proposed_delta: dict[str, Any] | None = None,
        usage: Usage | None = None,
        completion: Completion | None = None,
    ) -> DispatchResult:
        return DispatchResult(
            dispatch_id=envelope.dispatch_id,
            outcome=outcome,
            report=report,
            evidence=evidence,
            artifacts=(),
            log="",
            proposed_delta=proposed_delta,
            usage=usage if usage is not None else Usage(),
            provenance=ModelProvenance(
                adapter=self.name,
                model=completion.model if completion is not None else None,
                at=self._clock(),
                request_id=completion.request_id if completion is not None else None,
            ),
        )
