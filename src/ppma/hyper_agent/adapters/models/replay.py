"""Record/replay wrappers for the model capability ports (Route A fallback ladder rung 2).

Each wrapper implements one HyperAgent model port. In ``record`` mode it delegates to a
supplied inner port and appends the response to a cassette; a request whose key is already
recorded is answered from the cassette without calling the inner port. In ``replay`` mode it
answers from the cassette and **never** touches the inner port. A request with no recorded
response raises ``ReplayMiss`` — there is no silent fallback
(``docs/plans/2026-10-11-replay-adapters.md``).

The request key is the sha256 of the port's semantic request fields, canonically serialised. Fields
a take regenerates must be normalised by an explicit caller-supplied ``key`` function; there is no
global switch that strips ids or dates (cross-take determinism is the integration's responsibility).
Replay preserves the original model, timestamp, request id and ``calibrated`` flag and only prefixes
the provenance adapter with ``replay:`` (invariants 9, 10).
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from pydantic import BaseModel, ValidationError

from ppma.hyper_agent.adapters.replay.cassette import (
    CassetteError,
    CassetteStore,
    DecideRecord,
    DecisionPayload,
    ExtractionPayload,
    ExtractRecord,
    GenerateRecord,
    GenerationPayload,
    PerceiveRecord,
    PerceptionPayload,
    ReplayMiss,
    UsagePayload,
    provenance_from_payload,
    provenance_payload,
    request_key,
    usage_from_payload,
    usage_payload,
)
from ppma.hyper_agent.ports import (
    DecideRequest,
    Decision,
    Extraction,
    GenerateRequest,
    Generation,
    MediaInput,
    ModelProvenance,
    Perception,
)

if TYPE_CHECKING:
    from pathlib import Path

    from ppma.hyper_agent.ports import Decider, Extractor, Generator, Perceiver


_logger = logging.getLogger(__name__)


def _miss(task: str, message: str) -> ReplayMiss:
    """Log a replay miss loudly (never a secret) and return the error to raise."""
    _logger.error("replay miss: task=%s", task)
    return ReplayMiss(message)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _schema_identity(schema: type[BaseModel]) -> dict[str, object]:
    return {"name": schema.__name__, "json_schema": schema.model_json_schema()}


def decide_request_key(request: DecideRequest) -> str:
    """Semantic key for ``decide``: task, state, question and the full option list."""
    return request_key(
        {
            "port": "decide",
            "task": request.task,
            "state": request.state,
            "question": request.question,
            "options": list(request.options),
        }
    )


def extract_request_key(content: str, schema: type[BaseModel], task: str) -> str:
    """Semantic key for ``extract``: task, content and the requested schema."""
    return request_key(
        {"port": "extract", "task": task, "content": content, "schema": _schema_identity(schema)}
    )


def perceive_request_key(media: MediaInput, task: str) -> str:
    """Semantic key for ``perceive``: task, mime type and the media bytes (or url)."""
    payload: dict[str, object] = {"port": "perceive", "task": task, "mime_type": media.mime_type}
    if media.data is not None:
        payload["data_sha256"] = hashlib.sha256(media.data).hexdigest()
    else:
        payload["url"] = media.url
    return request_key(payload)


def generate_request_key(request: GenerateRequest, method: str) -> str:
    """Semantic key for ``generate``/``stream``: method, task, messages and sampling options."""
    return request_key(
        {
            "port": "generate",
            "method": method,
            "task": request.task,
            "messages": [
                {"role": message.role, "content": message.content} for message in request.messages
            ],
            "max_tokens": request.max_tokens,
            "temperature": request.temperature,
        }
    )


def _decision_payload(decision: Decision) -> DecisionPayload:
    try:
        return DecisionPayload(
            value=decision.value,
            probabilities=dict(decision.probabilities),
            calibrated=decision.calibrated,
            provenance=provenance_payload(decision.provenance),
        )
    except ValidationError as exc:
        raise CassetteError(f"inner decision is not recordable: {exc}") from exc


class ReplayDecider:
    """Record/replay wrapper for the ``decide`` port."""

    def __init__(
        self,
        cassette: CassetteStore,
        *,
        inner: Decider | None = None,
        key: Callable[[DecideRequest], str] | None = None,
    ) -> None:
        if cassette.mode == "record" and inner is None:
            raise CassetteError("ReplayDecider in record mode requires an inner decider")
        self._cassette = cassette
        self._inner = inner
        self._key = key if key is not None else decide_request_key

    async def decide(self, request: DecideRequest) -> Decision:
        key = self._key(request)
        if self._cassette.mode == "replay":
            record = self._cassette.get("decide", key)
            if not isinstance(record, DecideRecord):
                raise _miss(
                    request.task, f"no recorded decide for task {request.task!r} (key {key})"
                )
            return self._replay_decision(record, request)
        assert self._inner is not None
        cached = self._cassette.get("decide", key)
        if isinstance(cached, DecideRecord):
            return self._replay_decision(cached, request)
        decision = await self._inner.decide(request)
        payload = _decision_payload(decision)
        if set(payload.probabilities) != set(request.options):
            raise CassetteError(
                "inner decision probabilities do not cover exactly the requested options"
            )
        stored = await self._cassette.put(
            DecideRecord(key=key, task=request.task, response=payload)
        )
        assert isinstance(stored, DecideRecord)
        return self._replay_decision(stored, request)

    def _replay_decision(self, record: DecideRecord, request: DecideRequest) -> Decision:
        payload = record.response
        if payload.value not in request.options:
            raise _miss(
                request.task,
                f"recorded decision value {payload.value!r} is not among the requested options",
            )
        if set(payload.probabilities) != set(request.options):
            raise _miss(
                request.task,
                f"recorded probabilities {sorted(payload.probabilities)} do not cover the "
                f"requested options {sorted(request.options)}",
            )
        return Decision(
            value=payload.value,
            probabilities=dict(payload.probabilities),
            calibrated=payload.calibrated,
            provenance=provenance_from_payload(payload.provenance),
        )


class ReplayExtractor:
    """Record/replay wrapper for the ``extract`` port (generic over the Pydantic schema)."""

    def __init__(
        self,
        cassette: CassetteStore,
        *,
        inner: Extractor | None = None,
        key: Callable[[str, type[BaseModel], str], str] | None = None,
    ) -> None:
        if cassette.mode == "record" and inner is None:
            raise CassetteError("ReplayExtractor in record mode requires an inner extractor")
        self._cassette = cassette
        self._inner = inner
        self._key = key if key is not None else extract_request_key

    async def extract[T: BaseModel](
        self, content: str, schema: type[T], *, task: str
    ) -> Extraction[T]:
        key = self._key(content, schema, task)
        if self._cassette.mode == "replay":
            record = self._cassette.get("extract", key)
            if not isinstance(record, ExtractRecord):
                raise _miss(task, f"no recorded extract for task {task!r} (key {key})")
            return self._replay_extract(record, schema, task)
        assert self._inner is not None
        cached = self._cassette.get("extract", key)
        if isinstance(cached, ExtractRecord):
            return self._replay_extract(cached, schema, task)
        extraction = await self._inner.extract(content, schema, task=task)
        payload = ExtractionPayload(
            value=extraction.value.model_dump(mode="json"),
            confidence=extraction.confidence,
            calibrated=extraction.calibrated,
            provenance=provenance_payload(extraction.provenance),
        )
        stored = await self._cassette.put(
            ExtractRecord(key=key, task=task, schema_name=schema.__name__, response=payload)
        )
        assert isinstance(stored, ExtractRecord)
        return self._replay_extract(stored, schema, task)

    def _replay_extract[T: BaseModel](
        self, record: ExtractRecord, schema: type[T], task: str
    ) -> Extraction[T]:
        if record.schema_name != schema.__name__:
            raise _miss(
                task,
                f"recorded extract schema {record.schema_name!r} does not match "
                f"{schema.__name__!r}",
            )
        try:
            value = schema.model_validate(record.response.value)
        except ValidationError as exc:
            raise _miss(
                task, f"recorded extract value is not valid for {schema.__name__}: {exc}"
            ) from exc
        return Extraction(
            value=value,
            confidence=record.response.confidence,
            calibrated=record.response.calibrated,
            provenance=provenance_from_payload(record.response.provenance),
        )


class ReplayPerceiver:
    """Record/replay wrapper for the ``perceive`` port."""

    def __init__(
        self,
        cassette: CassetteStore,
        *,
        inner: Perceiver | None = None,
        key: Callable[[MediaInput, str], str] | None = None,
    ) -> None:
        if cassette.mode == "record" and inner is None:
            raise CassetteError("ReplayPerceiver in record mode requires an inner perceiver")
        self._cassette = cassette
        self._inner = inner
        self._key = key if key is not None else perceive_request_key

    async def perceive(self, media: MediaInput, *, task: str) -> Perception:
        key = self._key(media, task)
        if self._cassette.mode == "replay":
            record = self._cassette.get("perceive", key)
            if not isinstance(record, PerceiveRecord):
                raise _miss(task, f"no recorded perceive for task {task!r} (key {key})")
            return self._replay_perception(record)
        assert self._inner is not None
        cached = self._cassette.get("perceive", key)
        if isinstance(cached, PerceiveRecord):
            return self._replay_perception(cached)
        perception = await self._inner.perceive(media, task=task)
        payload = PerceptionPayload(
            text=perception.text,
            confidence=perception.confidence,
            calibrated=perception.calibrated,
            provenance=provenance_payload(perception.provenance),
        )
        stored = await self._cassette.put(PerceiveRecord(key=key, task=task, response=payload))
        assert isinstance(stored, PerceiveRecord)
        return self._replay_perception(stored)

    def _replay_perception(self, record: PerceiveRecord) -> Perception:
        return Perception(
            text=record.response.text,
            confidence=record.response.confidence,
            calibrated=record.response.calibrated,
            provenance=provenance_from_payload(record.response.provenance),
        )


class ReplayGenerator:
    """Record/replay wrapper for the ``generate`` and ``stream`` generator methods.

    ``stream`` has no return value to carry provenance, so a recorded stream is labelled with the
    configured ``source`` and the current ``clock``; replay reports ``replay:<source>``.
    """

    def __init__(
        self,
        cassette: CassetteStore,
        *,
        inner: Generator | None = None,
        key: Callable[[GenerateRequest, str], str] | None = None,
        source: str = "generate",
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if cassette.mode == "record" and inner is None:
            raise CassetteError("ReplayGenerator in record mode requires an inner generator")
        self._cassette = cassette
        self._inner = inner
        self._key = key if key is not None else generate_request_key
        self._source = source
        self._clock = clock if clock is not None else _utcnow

    async def generate(self, request: GenerateRequest) -> Generation:
        key = self._key(request, "generate")
        if self._cassette.mode == "replay":
            record = self._cassette.get("generate", key)
            if not isinstance(record, GenerateRecord) or record.method != "generate":
                raise _miss(
                    request.task, f"no recorded generate for task {request.task!r} (key {key})"
                )
            return self._replay_generation(record)
        assert self._inner is not None
        cached = self._cassette.get("generate", key)
        if isinstance(cached, GenerateRecord) and cached.method == "generate":
            return self._replay_generation(cached)
        generation = await self._inner.generate(request)
        stored = await self._cassette.put(
            GenerateRecord(
                key=key,
                task=request.task,
                method="generate",
                response=GenerationPayload(
                    text=generation.text,
                    usage=usage_payload(generation.usage),
                    provenance=provenance_payload(generation.provenance),
                ),
            )
        )
        assert isinstance(stored, GenerateRecord)
        return self._replay_generation(stored)

    def stream(self, request: GenerateRequest) -> AsyncIterator[str]:
        key = self._key(request, "stream")
        if self._cassette.mode == "replay":
            record = self._cassette.get("generate", key)
            if not isinstance(record, GenerateRecord) or record.method != "stream":
                raise _miss(
                    request.task, f"no recorded stream for task {request.task!r} (key {key})"
                )
            return _iter_chunks(tuple(record.chunks))
        assert self._inner is not None
        cached = self._cassette.get("generate", key)
        if isinstance(cached, GenerateRecord) and cached.method == "stream":
            return _iter_chunks(tuple(cached.chunks))
        return self._record_stream(self._inner, request, key)

    def _replay_generation(self, record: GenerateRecord) -> Generation:
        return Generation(
            text=record.response.text,
            usage=usage_from_payload(record.response.usage),
            provenance=provenance_from_payload(record.response.provenance),
        )

    async def _record_stream(
        self, inner: Generator, request: GenerateRequest, key: str
    ) -> AsyncIterator[str]:
        chunks: list[str] = []
        async for chunk in inner.stream(request):
            chunks.append(chunk)
            yield chunk
        # A concurrent fresh stream may have recorded the key first. ``put`` keeps the
        # first-recorded record (the cassette is the source of truth); the chunks already yielded
        # to this caller cannot be taken back, so they are left as delivered.
        await self._cassette.put(
            GenerateRecord(
                key=key,
                task=request.task,
                method="stream",
                response=GenerationPayload(
                    text="".join(chunks),
                    usage=UsagePayload(),
                    provenance=provenance_payload(
                        ModelProvenance(adapter=self._source, model=None, at=self._clock())
                    ),
                ),
                chunks=chunks,
            )
        )


async def _iter_chunks(chunks: tuple[str, ...]) -> AsyncIterator[str]:
    for chunk in chunks:
        yield chunk


if TYPE_CHECKING:
    _check_decider: Decider = ReplayDecider(CassetteStore(Path("x"), mode="replay"))
    _check_extractor: Extractor = ReplayExtractor(CassetteStore(Path("x"), mode="replay"))
    _check_perceiver: Perceiver = ReplayPerceiver(CassetteStore(Path("x"), mode="replay"))
    _check_generator: Generator = ReplayGenerator(CassetteStore(Path("x"), mode="replay"))
