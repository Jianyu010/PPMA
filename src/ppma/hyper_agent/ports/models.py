"""Model capability ports: one ``typing.Protocol`` per capability (ARCHITECTURE.md §3).

Interfaces only — implementations live in ``ppma.hyper_agent.adapters.models`` and never leak vendor
SDKs into core code (AGENTS.md invariants 5, 6; ADR-0008). Every result carries ``provenance``
(invariant 9) and, where a confidence or probability is exposed, a ``calibrated`` flag (invariant
10): raw self-reported confidence is ``calibrated=False``, and the Epistemic Core calibrates it
before anything reaches an app (docs/contract.md §6).
"""

from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

from pydantic import BaseModel

from ppma.hyper_agent.ports.types import ModelProvenance, Usage


@dataclass(frozen=True, slots=True)
class DecideRequest:
    """A typed choice for the System-1 router (``decide``).

    ``state`` is the unstructured state text; ``question`` is the decision being made;
    ``options`` are the allowed answers (>= 2, unique); ``task`` is the routing key (e.g.
    ``"runtime.triage"``) that bootstrap uses to pick an adapter.
    """

    state: str
    question: str
    options: tuple[str, ...]
    task: str

    def __post_init__(self) -> None:
        if len(self.options) < 2:
            raise ValueError("DecideRequest.options must contain at least two options")
        if len(set(self.options)) != len(self.options):
            raise ValueError("DecideRequest.options must be unique")


@dataclass(frozen=True, slots=True)
class Decision:
    """Outcome of ``decide``: a value chosen from the requested options.

    ``probabilities`` covers every option and sums to ~1. ``calibrated`` follows invariant 10.
    """

    value: str
    probabilities: Mapping[str, float]
    calibrated: bool
    provenance: ModelProvenance
    usage: Usage = field(default_factory=Usage)


class Decider(Protocol):
    """System-1 typed-decision port (JEV-class): state + typed choice in, a typed decision out.

    No free text — this is fast gating, not reasoning (ARCHITECTURE.md §2, System-1 router).
    """

    async def decide(self, request: DecideRequest) -> Decision: ...


@dataclass(frozen=True, slots=True)
class Extraction[T]:
    """A typed object extracted from unstructured content.

    ``confidence`` is the model's raw self-reported confidence, if any; ``calibrated`` follows
    invariant 10.
    """

    value: T
    confidence: float | None
    calibrated: bool
    provenance: ModelProvenance
    usage: Usage = field(default_factory=Usage)


class Extractor(Protocol):
    """Structured-extraction port: content + a Pydantic schema → a typed object.

    Deterministic parsing runs first; this port is for unstructured content
    (ARCHITECTURE.md §2, input interpretation).
    """

    async def extract[T: BaseModel](
        self, content: str, schema: type[T], *, task: str
    ) -> Extraction[T]: ...


@dataclass(frozen=True, slots=True)
class MediaInput:
    """An image/PDF/audio to perceive: inline bytes or a URL, never both.

    Exactly one of ``data`` / ``url`` must be set.
    """

    mime_type: str
    data: bytes | None = None
    url: str | None = None

    def __post_init__(self) -> None:
        if (self.data is None) == (self.url is None):
            raise ValueError("MediaInput requires exactly one of data or url")


@dataclass(frozen=True, slots=True)
class Perception:
    """Perceived content as markdown text (transcription / structured description)."""

    text: str
    confidence: float | None
    calibrated: bool
    provenance: ModelProvenance


class Perceiver(Protocol):
    """Perception port: image/PDF/audio → structured markdown content (vision-language models)."""

    async def perceive(self, media: MediaInput, *, task: str) -> Perception: ...


@dataclass(frozen=True, slots=True)
class ChatMessage:
    """A single message in a generation prompt."""

    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True, slots=True)
class GenerateRequest:
    """A text-generation request: a message sequence plus a routing ``task``."""

    messages: tuple[ChatMessage, ...]
    task: str
    max_tokens: int | None = None
    temperature: float | None = None


@dataclass(frozen=True, slots=True)
class Generation:
    """Text produced by ``generate``, with usage and provenance."""

    text: str
    usage: Usage
    provenance: ModelProvenance


class Generator(Protocol):
    """Text-generation port (Claude, OpenAI, ...). ``stream`` yields text deltas."""

    async def generate(self, request: GenerateRequest) -> Generation: ...

    def stream(self, request: GenerateRequest) -> AsyncIterator[str]: ...


@dataclass(frozen=True, slots=True)
class Embeddings:
    """Vectors for the requested texts, in order."""

    vectors: tuple[tuple[float, ...], ...]
    provenance: ModelProvenance


class Embedder(Protocol):
    """Embedding port: texts → vectors. ``dimensions`` is the model's fixed vector width."""

    @property
    def dimensions(self) -> int: ...

    async def embed(self, texts: Sequence[str], *, task: str) -> Embeddings: ...
