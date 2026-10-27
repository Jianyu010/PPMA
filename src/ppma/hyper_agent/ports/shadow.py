"""Shadow runs: a sampled System-1 question also asked of a System-2 engine (#160).

System-1 engines get better with labels, and a System-2 answer to the same question — followed
by the outcome that actually came of it — is one. A shadow run never influences a decision: the
live answer is returned before (and regardless of) the shadow ask, and a shadow failure is a
record, not an error the Core can see. The record joins the S1 answer, the S2 answer and, when
it arrives, the outcome under one stable question id, which is the dataset ADR-0006's
calibration and any later S1 training read.

The rules the port exists to keep (issue #160):

- **a sample rate and a cost cap of its own**: shadow spend is bounded by a policy, never by the
  live ask's budget, and an unknown-cost shadow is charged its ceiling rather than nothing;
- **engine trust levels**: the shadow ask is the same ``AskRequest`` with its ``sensitivity``
  untouched, so the S2 engine's own clearance refuses it when it is not cleared; a refusal is
  recorded, never retried around;
- **off unless asked for**: a deployment with no shadow policy runs no shadow at all.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from ppma.hyper_agent.ports.ask import AskAnswer
from ppma.hyper_agent.ports.types import Usage


@dataclass(frozen=True, slots=True)
class ShadowPolicy:
    """Which asks are shadowed, how often, and what the shadows may cost (#160).

    ``tasks`` is the closed set of Core tasks the owner opted in for (``ingest.gate``,
    ``command.exit_check``): the issue's scope, not every ask. ``sample_rate`` is the fraction of
    eligible asks that are shadowed, decided deterministically by the question's own content, so
    a replayed take shadows the same questions. ``daily_cap_usd`` bounds the shadow's spend; a
    shadow whose cost the engine did not report is charged ``per_ask_usd``, the most one shadow
    may cost, so an unreported cost can never make the cap look cheaper than it is.
    """

    tasks: frozenset[str]
    sample_rate: float = 1.0
    daily_cap_usd: float = 0.0
    """The shadow's own cap over a UTC day; it must be positive, so a policy shadows something.
    Shadowing is off when the deployment has no policy at all, not by a zero here."""
    per_ask_usd: float = 0.05
    """What one shadow may cost; also what an unreported cost is charged against the cap."""
    ask_seconds: float = 120.0
    max_tokens: int | None = None
    concurrency: int = 2
    """How many shadows may be in flight at once; the rest are skipped, never queued."""

    def __post_init__(self) -> None:
        """Refuse a policy that cannot mean what it says."""
        if not self.tasks:
            raise ValueError("a shadow policy needs at least one task")
        if not 0.0 <= self.sample_rate <= 1.0:
            raise ValueError("sample_rate must be between 0 and 1")
        for field in ("daily_cap_usd", "per_ask_usd", "ask_seconds"):
            value = getattr(self, field)
            if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
                raise ValueError(f"{field} must be a positive number")
        if self.max_tokens is not None and (
            isinstance(self.max_tokens, bool)
            or not isinstance(self.max_tokens, int)
            or self.max_tokens <= 0
        ):
            raise ValueError("max_tokens must be a positive integer")
        if isinstance(self.concurrency, bool) or not isinstance(self.concurrency, int):
            raise ValueError("concurrency must be a positive integer")
        if self.concurrency <= 0:
            raise ValueError("concurrency must be a positive integer")

    @property
    def enabled(self) -> bool:
        """Whether this policy shadows anything at all."""
        return self.daily_cap_usd > 0 and bool(self.tasks)

    def shadows(self, task: str) -> bool:
        """Whether ``task`` is one the owner opted in for."""
        return task in self.tasks


@dataclass(frozen=True, slots=True)
class ShadowedAnswer:
    """One side of a shadow record: what an engine answered, or why it did not.

    ``failure`` is the failure class's name (``TransientInferenceError``, ``ReplayMiss``, ...)
    rather than a message: the record is a dataset entry, not a log, and a provider's prose is
    neither stable nor safe to keep. Everything else is the answer as the engine gave it.
    """

    adapter: str
    at: datetime
    text: str | None = None
    json: Any = None
    options: Mapping[str, float] | None = None
    calibrated: bool = False
    abstained: bool = False
    calls: int = 0
    usage: Usage | None = None
    failure: str | None = None

    @classmethod
    def of(cls, answer: AskAnswer) -> "ShadowedAnswer":
        """The record of a real answer, provenance and usage included."""
        return cls(
            adapter=answer.provenance.adapter,
            at=answer.provenance.at,
            text=answer.text,
            json=answer.json,
            options=answer.options,
            calibrated=answer.calibrated,
            abstained=answer.abstained,
            calls=answer.calls,
            usage=answer.usage,
        )

    @classmethod
    def failed(cls, *, adapter: str, at: datetime, error: BaseException) -> "ShadowedAnswer":
        """The record of an ask that answered nothing, named by its failure class."""
        return cls(adapter=adapter, at=at, failure=type(error).__name__)


@dataclass(frozen=True, slots=True)
class ShadowRecord:
    """One question's S1 answer, its sampled S2 answer and, later, the outcome (#160).

    ``id`` is stable for a question: the same task, instructions, question, context and
    attachments hash to the same id, so a replayed take re-records the same question rather than
    a near-duplicate, and the outcome can be attached to it afterwards.
    """

    id: str
    task: str
    at: datetime
    s1: ShadowedAnswer | None = None
    s2: ShadowedAnswer | None = None
    outcome: Mapping[str, Any] | None = None


class ShadowLog(Protocol):
    """Where shadow records live: their own store, never the ledger (#160).

    ``append`` replaces the record with the same id, so a re-run rewrites its question instead of
    duplicating it. ``attach_outcome`` returns whether a record matched: an outcome without a
    shadowed question is not an error, it is simply not part of the dataset yet.
    """

    async def append(self, record: ShadowRecord) -> None:
        """Store ``record``, replacing a record with the same id."""
        ...

    async def attach_outcome(self, record_id: str, outcome: Mapping[str, Any]) -> bool:
        """Join ``outcome`` to the record ``record_id``; ``False`` when there is none."""
        ...

    async def recent(self, limit: int = 20) -> tuple[ShadowRecord, ...]:
        """The newest records, newest first — what a settings page or a test reads."""
        ...
