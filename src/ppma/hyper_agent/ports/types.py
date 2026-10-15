"""Shared value types exchanged over the south ports.

Internal to ``ppma.hyper_agent.ports`` — not part of the north contract (docs/contract.md). The
south side is structural typing (mypy), not a published schema, so these are plain frozen
dataclasses.
"""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class ModelProvenance:
    """Who produced a result and when (AGENTS.md invariant 9: always recorded).

    ``adapter`` is the adapter id (e.g. ``"fake"``, ``"anthropic"``); ``model`` is the
    underlying model name if known. ``at`` is timezone-aware UTC.
    """

    adapter: str
    model: str | None
    at: datetime
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class Usage:
    """Resource usage for one model or harness call."""

    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    reasoning_tokens: int | None = None
    calls: int = 0
    reported_calls: int = 0
    wall_seconds: float = 0.0

    def __add__(self, other: "Usage") -> "Usage":
        """Sum billed calls; missing reasoning usage stays unknown (never inferred as zero)."""
        reasoning = None
        if self.calls == 0:
            reasoning = other.reasoning_tokens
        elif other.calls == 0:
            reasoning = self.reasoning_tokens
        elif self.reasoning_tokens is not None and other.reasoning_tokens is not None:
            reasoning = self.reasoning_tokens + other.reasoning_tokens
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cost_usd=self.cost_usd + other.cost_usd,
            reasoning_tokens=reasoning,
            calls=self.calls + other.calls,
            reported_calls=self.reported_calls + other.reported_calls,
            wall_seconds=self.wall_seconds + other.wall_seconds,
        )
