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
    underlying model name if known. ``at`` is timezone-aware UTC. ``opened`` names the
    attachments the agent is known to have opened, in request order (``()``: none), or is
    ``None`` when the adapter cannot tell (#370).
    """

    adapter: str
    model: str | None
    at: datetime
    request_id: str | None = None
    opened: tuple[str, ...] | None = None
    model_version: str | None = None
    """The model version the engine reported (#155): an OpenAI-compatible response's ``model``
    id, say, which names a pinned build where the configured name is an alias. ``None``: the
    engine reports none, so the answer carries the configured ``model`` only."""
    latency_ms: float | None = None
    """The ask's wall-clock latency, measured by the adapter around its engine call (#155).
    ``None``: not measured — a replay carries the recorded answer's own measurement."""
    calibration_set_version: str | None = None
    """The calibration set an answer's ``calibrated`` flag rests on (#155, ADR-0006). ``None``
    for every engine that is not calibrated — which is every engine today: a calibrated flag
    without a named set could not be checked, so an adapter sets it only together with a real
    calibration (ADR-0028 §7)."""


@dataclass(frozen=True, slots=True)
class Usage:
    """Resource usage for one call.

    cost_known marks a provider-reported amount, including explicit zero.
    False means unknown, not free. The numeric default is kept for legacy
    counters, never as proof of a hard pre-egress cost ceiling or a bill.

    ``input_tokens`` counts every prompt token, prompt-cache reads and writes included.
    ``cache_read_tokens`` and ``cache_write_tokens`` are the parts of it the provider reports as
    read from or written to its prompt cache; ``None`` means not reported, not zero (#776).
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    cost_known: bool = False
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
