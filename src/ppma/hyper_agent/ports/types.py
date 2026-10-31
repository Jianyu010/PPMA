"""Shared value types exchanged over the south ports.

Internal to ``ppma.hyper_agent.ports`` — not part of the north contract (docs/contract.md). The
south side is structural typing (mypy), not a published schema, so these are plain frozen
dataclasses.

``EngineIdentity`` is here rather than beside the shadow pair it was written for: the pair store
that gave it a reason to live in its own port is gone (#1767 §8.3.4), while the identity is still
what says which engine a latency and a window check describe.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal


@dataclass(slots=True)
class ExecutionProgress:
    """Attempt-local observations, never prompts, reasoning, arguments, paths or output.

    Shared only in memory so an outer deadline retains progress after cancelling a CLI.
    These observations are diagnostics, never proof of capability or success.
    """

    engine: str | None = None
    phase: Literal["starting", "connected", "thinking", "assistant", "tool", "result"] | None = None
    """The last phase the engine reported. ``None``: this engine reports no phase.

    ``starting`` is an observation too: an instrumented engine whose invocation began but
    whose transcript emitted no event yet. It is distinct from ``None``, which says this
    engine reports no phase at all (review F6)."""
    tool_calls: int | None = None
    """Calls the engine reported. ``None``: this engine reports no counts, so a zero is unknown."""
    tool_results: int | None = None
    """Results the engine reported. ``None``: no instrument, so a zero is unknown."""
    tool_failures: int | None = None
    """Results the engine reported as failed. ``None``: no instrument, so a zero is unknown.

    A failed tool result is the engine's own observation that a command or a write did not
    succeed; because it is a count, the command, its output and any exit status stay out of the
    record (#1466)."""

    def observed(self) -> bool:
        """Whether the engine reported any observation at all (``None`` everywhere: it did not)."""
        return (
            self.engine is not None
            or self.phase is not None
            or self.tool_calls is not None
            or self.tool_results is not None
            or self.tool_failures is not None
        )

    def diagnostic(self) -> str:
        """Render content-free observations from the attempt that actually ran."""
        return (
            f"execution progress: engine={self.engine or 'unknown'}; "
            f"phase={_reported(self.phase)}; "
            f"tool_calls={_reported(self.tool_calls)}; "
            f"tool_results={_reported(self.tool_results)}; "
            f"tool_failures={_reported(self.tool_failures)}; "
            "observations only, not proof of completion or tool availability"
        )


def _reported(value: int | str | None) -> str:
    """An observed value, or that this engine reports none — never a borrowed default."""
    return "not reported by this engine" if value is None else str(value)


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


UNSTATED_MODEL = "unstated"
"""What an identity says instead of a model name when the build does not know one.

A word rather than an empty string, because it appears in a count beside real model names and
"unstated" reads as a missing fact while ``""`` reads as a model with no name.
"""


@dataclass(frozen=True, slots=True)
class EngineIdentity:
    """Which engine produced an answer, so what is measured about it can be attributed (#773 H10).

    A latency, a window check or a count is a statement about *a model*, not about models in
    general: when the owner swaps ``llama3.2:3b`` for ``qwen3:4b``, what was measured about the
    engine that is no longer installed stops describing the one that is. §20 E04 says a profile
    does not inherit another model's numbers, and that rule can only be applied by something able
    to tell two engines apart, which is what this value is for.

    ``provider`` is the runtime the answer came from — ``ollama`` for a local binding, the adapter
    id (``openai``, ``claude-code``, …) for the API side. ``model`` is the model name when the build
    knows one, and ``None`` when it does not, which is stated rather than guessed: an attached
    runtime the owner started themselves may answer without ever telling PPMA its model name.
    ``digest`` is the pinned manifest digest of a managed install (§8.4), and ``None`` for a model
    whose bytes PPMA did not choose — a tag can be re-pointed and this build refuses to invent the
    hash it would need to tell two builds of the same tag apart.

    Nothing here ranks the engines. Two identities are the same engine or they are not; the
    comparison is a string, which is the only thing this build is entitled to say about them.
    """

    provider: str
    model: str | None = None
    digest: str | None = None

    @property
    def key(self) -> str:
        """A short stable spelling, so counts can be grouped by engine without the values.

        Deliberately not the tuple: a card or a report shows this beside a number, and a reader
        comparing "ollama/llama3.2:3b" with "ollama/qwen3:4b" learns which sample is which without
        being handed an internal repr. The digest is truncated to twelve characters for the same
        reason the install record shows short hashes: enough to tell two builds apart, not a claim
        that the reader should compare 64 characters by eye.
        """
        model = self.model or UNSTATED_MODEL
        if self.digest:
            return f"{self.provider}/{model}@{self.digest[:12]}"
        return f"{self.provider}/{model}"
