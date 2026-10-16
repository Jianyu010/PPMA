"""Deterministic ``fake`` adapters for the model capability ports (ARCHITECTURE.md §3).

Offline, deterministic, no randomness: anything that must look derived is computed from the
sha256 of its inputs, so the same input always yields the same output. These adapters back the
test suite and the ``ppma serve --profile fake`` mock backend that app repositories develop
against (AGENTS.md §8).
"""

import hashlib
import math
import re
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from pydantic import BaseModel, ValidationError

from ppma.hyper_agent.ports import (
    DecideRequest,
    Decision,
    Embeddings,
    Extraction,
    GenerateRequest,
    Generation,
    MediaInput,
    ModelProvenance,
    Perception,
    Usage,
)

if TYPE_CHECKING:
    from ppma.hyper_agent.ports import Decider, Embedder, Extractor, Generator, Perceiver


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _provenance(model: str, clock: Callable[[], datetime]) -> ModelProvenance:
    return ModelProvenance(adapter="fake", model=model, at=clock())


class FakeDecider:
    """Rule-based ``decide``: pick a configured option for a task, else the first.

    Probabilities are fixed and deterministic: the chosen option is 0.9 and the remaining 0.1 is
    split evenly over the other options. The rules are known-correct, so ``calibrated`` defaults
    to ``True`` (invariant 10).
    """

    def __init__(
        self,
        *,
        calibrated: bool = True,
        rules: Mapping[str, str] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._calibrated = calibrated
        self._rules = dict(rules) if rules is not None else {}
        self._clock = clock if clock is not None else _utcnow

    async def decide(self, request: DecideRequest) -> Decision:
        chosen = self._rules.get(request.task, request.options[0])
        if chosen not in request.options:
            chosen = request.options[0]
        others = [opt for opt in request.options if opt != chosen]
        share = 0.1 / len(others)
        probabilities = {opt: (0.9 if opt == chosen else share) for opt in request.options}
        return Decision(
            value=chosen,
            probabilities=probabilities,
            calibrated=self._calibrated,
            provenance=_provenance("fake-decide", self._clock),
        )


class FakeExtractor:
    """``extract`` by validating JSON content against the requested Pydantic schema.

    Deterministic and lossless: the content must already be a JSON object the schema accepts;
    the fake extractor performs no transformation and reports full confidence.
    """

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock if clock is not None else _utcnow

    async def extract[T: BaseModel](
        self, content: str, schema: type[T], *, task: str
    ) -> Extraction[T]:
        try:
            value = schema.model_validate_json(content)
        except ValidationError as exc:
            raise ValueError(
                f"fake extractor: content is not valid for {schema.__name__}: {exc}"
            ) from exc
        return Extraction(
            value=value,
            confidence=1.0,
            calibrated=True,
            provenance=_provenance("fake-extract", self._clock),
        )


def _sha8(media: MediaInput) -> str:
    if media.data is not None:
        payload = media.data
    else:
        assert media.url is not None
        payload = media.url.encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:8]


class FakePerceiver:
    """``perceive``: decode ``text/*`` data as UTF-8, describe anything else by hash.

    Non-text media (or ``text/*`` media that arrive by url rather than inline bytes) are turned
    into ``[fake perception of <mime> <sha256-prefix>]``, where the hash is over the data (or
    the url), so it is stable for identical inputs.
    """

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock if clock is not None else _utcnow

    async def perceive(self, media: MediaInput, *, task: str) -> Perception:
        if media.mime_type.startswith("text/") and media.data is not None:
            text = media.data.decode("utf-8")
        else:
            text = f"[fake perception of {media.mime_type} {_sha8(media)}]"
        return Perception(
            text=text,
            confidence=1.0,
            calibrated=True,
            provenance=_provenance("fake-perceive", self._clock),
        )


class FakeGenerator:
    """``generate``/``stream``: reply with a fixed prefix plus the last user message.

    The reply is ``prefix + content`` of the last ``user`` message (empty if there is none).
    Usage counts whitespace-separated words: input over all messages, output over the reply.
    ``stream`` yields the identical reply split into word-sized chunks so that joining the
    chunks reproduces the reply exactly.
    """

    def __init__(
        self, *, prefix: str = "fake: ", clock: Callable[[], datetime] | None = None
    ) -> None:
        self._prefix = prefix
        self._clock = clock if clock is not None else _utcnow

    def _reply(self, request: GenerateRequest) -> str:
        content = ""
        for message in request.messages:
            if message.role == "user":
                content = message.content
        return self._prefix + content

    async def generate(self, request: GenerateRequest) -> Generation:
        reply = self._reply(request)
        return Generation(
            text=reply,
            usage=Usage(
                input_tokens=sum(len(message.content.split()) for message in request.messages),
                output_tokens=len(reply.split()),
            ),
            provenance=_provenance("fake-generate", self._clock),
        )

    def stream(self, request: GenerateRequest) -> AsyncIterator[str]:
        reply = self._reply(request)

        async def chunks() -> AsyncIterator[str]:
            for chunk in re.split(r"(\s+)", reply):
                if chunk:
                    yield chunk

        return chunks()


class FakeEmbedder:
    """``embed``: deterministic hashed vectors, L2-normalized.

    Each text is hashed with sha256; the digest bytes are repeated as needed to fill
    ``dimensions`` values, mapped to floats in [-1, 1], then L2-normalized so every vector has
    unit norm. The same text always yields the same vector.
    """

    def __init__(
        self, dimensions: int = 16, *, clock: Callable[[], datetime] | None = None
    ) -> None:
        if dimensions <= 0:
            raise ValueError("FakeEmbedder dimensions must be positive")
        self._dimensions = dimensions
        self._clock = clock if clock is not None else _utcnow

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed(self, texts: Sequence[str], *, task: str) -> Embeddings:
        vectors = tuple(self._embed_one(text) for text in texts)
        return Embeddings(vectors=vectors, provenance=_provenance("fake-embed", self._clock))

    def _embed_one(self, text: str) -> tuple[float, ...]:
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        values = [(digest[i % len(digest)] / 255.0) * 2.0 - 1.0 for i in range(self._dimensions)]
        norm = math.sqrt(sum(value * value for value in values))
        if norm:
            values = [value / norm for value in values]
        return tuple(values)


if TYPE_CHECKING:
    _check_decider: Decider = FakeDecider()
    _check_extractor: Extractor = FakeExtractor()
    _check_perceiver: Perceiver = FakePerceiver()
    _check_generator: Generator = FakeGenerator()
    _check_embedder: Embedder = FakeEmbedder()
