"""Versioned JSON record/replay cassettes for the south ports (Route A fallback ladder rung 2).

A cassette maps a canonical request key to a recorded response so a live rehearsal can be replayed
deterministically with no model call (``docs/plans/2026-10-09-route-a-health-demo.md``, Goal). The
file is one JSON document, read and validated whole with strict Pydantic models (``extra="forbid"``)
and written whole to a temp file that is moved into place with ``os.replace`` (atomic).

This module owns no port itself; the replay wrappers in ``..adapters.models.replay``,
``..adapters.harnesses.replay`` and ``..adapters.agents.replay`` use it. Provenance is recorded
verbatim and replay only prefixes the adapter id, so a result identifies its original source and
the replay wrapper (invariant 9) and never promotes a raw confidence to calibrated (invariant 10).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import math
import os
import tempfile
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from ppma.hyper_agent.ports import ModelProvenance, PermanentInferenceError, Usage

CASSETTE_VERSION = 1
Mode = Literal["record", "replay"]


class ReplayError(PermanentInferenceError):
    """Base class for every record/replay failure (a retry cannot fix it)."""


class CassetteError(ReplayError):
    """The cassette is missing, corrupt, or violates its version/schema."""


class ReplayMiss(ReplayError):
    """No recorded response matches the request; replay never falls back silently."""


class ReplayConflict(ReplayError):
    """One request key maps to two different recorded responses."""


def _json_default(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"cannot serialise {type(value).__name__}")


def canonical_json(value: Any) -> str:
    """Serialise ``value`` to canonical JSON: sorted keys, no incidental whitespace."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=_json_default
    )


def request_key(payload: Mapping[str, Any]) -> str:
    """Return the sha256 hex digest of ``payload``'s canonical JSON."""
    return hashlib.sha256(canonical_json(dict(payload)).encode("utf-8")).hexdigest()


def _check_confidence(value: float | None) -> float | None:
    if value is None:
        return None
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise ValueError(f"confidence must be finite and in [0, 1], got {value!r}")
    return value


def _check_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("provenance timestamp must be timezone-aware")
    return value


class _Payload(BaseModel):
    """Base for a recorded response payload (strict: unknown fields are rejected)."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class ProvenancePayload(_Payload):
    """A flattened ``ppma.hyper_agent.ports.ModelProvenance`` for the cassette."""

    adapter: str
    model: str | None = None
    at: datetime
    request_id: str | None = None

    @field_validator("at")
    @classmethod
    def _at_is_aware(cls, value: datetime) -> datetime:
        return _check_aware(value)


class UsagePayload(_Payload):
    """A flattened ``ppma.hyper_agent.ports.Usage`` for the cassette."""

    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0

    @field_validator("input_tokens", "output_tokens")
    @classmethod
    def _counts_non_negative(cls, value: int) -> int:
        if value < 0:
            raise ValueError("usage counts must be non-negative")
        return value


def provenance_payload(provenance: ModelProvenance) -> ProvenancePayload:
    """Flatten a gateway ``ModelProvenance`` for the cassette."""
    return ProvenancePayload(
        adapter=provenance.adapter,
        model=provenance.model,
        at=provenance.at,
        request_id=provenance.request_id,
    )


def provenance_from_payload(payload: ProvenancePayload) -> ModelProvenance:
    """Rebuild a gateway ``ModelProvenance``, marking that the value came from a replay."""
    return ModelProvenance(
        adapter=f"replay:{payload.adapter}",
        model=payload.model,
        at=payload.at,
        request_id=payload.request_id,
    )


def usage_payload(usage: Usage) -> UsagePayload:
    """Flatten a gateway ``Usage`` for the cassette."""
    return UsagePayload(
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cost_usd=usage.cost_usd,
    )


def usage_from_payload(payload: UsagePayload) -> Usage:
    """Rebuild a gateway ``Usage`` from the cassette."""
    return Usage(
        input_tokens=payload.input_tokens,
        output_tokens=payload.output_tokens,
        cost_usd=payload.cost_usd,
    )


class DecisionPayload(_Payload):
    """A recorded ``decide`` decision; probabilities are finite, cover options and sum to 1."""

    value: str
    probabilities: dict[str, float]
    calibrated: bool
    provenance: ProvenancePayload

    @field_validator("probabilities")
    @classmethod
    def _probabilities_valid(cls, value: dict[str, float]) -> dict[str, float]:
        if not value:
            raise ValueError("probabilities must not be empty")
        total = 0.0
        for option, probability in value.items():
            if not math.isfinite(probability) or not 0.0 <= probability <= 1.0:
                raise ValueError(f"probability for {option!r} must be finite and in [0, 1]")
            total += probability
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"probabilities must sum to 1, got {total!r}")
        return value

    @model_validator(mode="after")
    def _value_is_a_probable_option(self) -> DecisionPayload:
        if self.value not in self.probabilities:
            raise ValueError(f"decision value {self.value!r} is not in probabilities")
        return self


class ExtractionPayload(_Payload):
    """A recorded ``extract`` value: validated against the requested schema at replay."""

    value: Any
    confidence: float | None = None
    calibrated: bool
    provenance: ProvenancePayload

    @field_validator("confidence")
    @classmethod
    def _confidence_in_range(cls, value: float | None) -> float | None:
        return _check_confidence(value)


class PerceptionPayload(_Payload):
    """A recorded ``perceive`` result."""

    text: str
    confidence: float | None = None
    calibrated: bool
    provenance: ProvenancePayload

    @field_validator("confidence")
    @classmethod
    def _confidence_in_range(cls, value: float | None) -> float | None:
        return _check_confidence(value)


class GenerationPayload(_Payload):
    """A recorded ``generate`` result."""

    text: str
    usage: UsagePayload
    provenance: ProvenancePayload


class ArtifactPayload(_Payload):
    """A dispatch artifact: a deterministic content ref (sha256) plus its bytes (base64)."""

    path: str
    mime_type: str | None = None
    description: str = ""
    sha256: str
    content_b64: str

    @field_validator("sha256")
    @classmethod
    def _digest_is_hex(cls, value: str) -> str:
        if len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
            raise ValueError("sha256 must be 64 lowercase hex characters")
        return value

    @field_validator("content_b64")
    @classmethod
    def _content_is_base64(cls, value: str) -> str:
        try:
            base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("content_b64 is not valid base64") from exc
        return value


class AskPayload(_Payload):
    """A recorded ``ask`` answer: ``text``, ``value`` (the JSON) or ``options``, per the shape."""

    text: str | None = None
    value: Any = None
    options: dict[str, float] | None = None
    calibrated: bool
    usage: UsagePayload
    provenance: ProvenancePayload
    calls: int = 1

    @field_validator("options")
    @classmethod
    def _options_valid(cls, value: dict[str, float] | None) -> dict[str, float] | None:
        if value is None:
            return None
        if not value:
            raise ValueError("options must not be empty")
        for option, probability in value.items():
            if not math.isfinite(probability) or not 0.0 <= probability <= 1.0:
                raise ValueError(f"probability for {option!r} must be finite and in [0, 1]")
        return value

    @field_validator("calls")
    @classmethod
    def _calls_positive(cls, value: int) -> int:
        if value < 1:
            raise ValueError("calls must be at least 1")
        return value


class HarnessPayload(_Payload):
    """A recorded ``Harness.run`` result (a proposal: report, evidence, artifacts, usage)."""

    dispatch_id: str
    outcome: Literal["completed", "failed", "stopped", "budget_exceeded", "timed_out"]
    report: str
    evidence: list[str] = Field(default_factory=list)
    artifacts: list[ArtifactPayload] = Field(default_factory=list)
    log: str = ""
    proposed_delta: dict[str, Any] | None = None
    usage: UsagePayload
    provenance: ProvenancePayload


class _Record(BaseModel):
    """Base for a cassette record: a request key plus a typed response."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    task: str


class DecideRecord(_Record):
    """A recorded ``decide`` request/response pair."""

    port: Literal["decide"] = "decide"
    response: DecisionPayload


class ExtractRecord(_Record):
    """A recorded ``extract`` request/response pair, tagged with the requested schema name."""

    port: Literal["extract"] = "extract"
    schema_name: str
    response: ExtractionPayload


class PerceiveRecord(_Record):
    """A recorded ``perceive`` request/response pair."""

    port: Literal["perceive"] = "perceive"
    response: PerceptionPayload


class GenerateRecord(_Record):
    """A recorded ``generate`` or ``stream`` request/response pair."""

    port: Literal["generate"] = "generate"
    method: Literal["generate", "stream"]
    response: GenerationPayload
    chunks: list[str] = Field(default_factory=list)


class HarnessRecord(_Record):
    """A recorded ``Harness.run`` request/response pair."""

    port: Literal["harness"] = "harness"
    response: HarnessPayload


class AskRecord(_Record):
    """A recorded ``ask`` request/response pair (the agent port, spec §13)."""

    port: Literal["ask"] = "ask"
    response: AskPayload


AnyRecord = (
    DecideRecord | ExtractRecord | PerceiveRecord | GenerateRecord | HarnessRecord | AskRecord
)
Record = Annotated[
    DecideRecord | ExtractRecord | PerceiveRecord | GenerateRecord | HarnessRecord | AskRecord,
    Field(discriminator="port"),
]


class CassetteFile(BaseModel):
    """The top-level cassette document: a version plus a list of records."""

    model_config = ConfigDict(extra="forbid")

    version: int
    records: list[Record] = Field(default_factory=list)

    @field_validator("version")
    @classmethod
    def _version_supported(cls, value: int) -> int:
        if value != CASSETTE_VERSION:
            raise ValueError(f"unsupported cassette version {value}; expected {CASSETTE_VERSION}")
        return value


def _atomic_write(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically: temp file then ``os.replace``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle_fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temp_path = Path(temp_name)
    try:
        with os.fdopen(handle_fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


class CassetteStore:
    """A loaded cassette file: lookup in ``replay``, dedupe/append in ``record``.

    One store instance owns one file. Writes are serialised per instance by an ``asyncio.Lock`` and
    performed off the event loop; the file is replaced atomically, so concurrent identical appends
    never duplicate a record. Callers that share one file must share one store.
    """

    def __init__(
        self, path: Path, *, mode: Mode, records: Mapping[str, AnyRecord] | None = None
    ) -> None:
        self._path = path
        self._mode = mode
        self._records: dict[str, AnyRecord] = dict(records) if records is not None else {}
        self._lock = asyncio.Lock()

    @property
    def path(self) -> Path:
        """The cassette file this store reads and writes."""
        return self._path

    @property
    def mode(self) -> Mode:
        """``record`` (append) or ``replay`` (lookup only)."""
        return self._mode

    @classmethod
    def open(cls, path: Path, *, mode: Mode) -> CassetteStore:
        """Open the cassette at ``path``: missing starts empty, invalid is an error."""
        records: dict[str, AnyRecord] = {}
        if path.exists():
            try:
                document = CassetteFile.model_validate_json(path.read_text(encoding="utf-8"))
            except (ValidationError, ValueError, OSError) as exc:
                raise CassetteError(f"invalid cassette {path}: {exc}") from exc
            for record in document.records:
                existing = records.get(record.key)
                if existing is not None and existing != record:
                    raise ReplayConflict(
                        f"cassette {path} has conflicting records for key {record.key!r}"
                    )
                records[record.key] = record
        return cls(path, mode=mode, records=records)

    def get(self, port: str, key: str) -> AnyRecord | None:
        """Return the record for ``key`` if it belongs to ``port``, else ``None``."""
        record = self._records.get(key)
        if record is None or record.port != port:
            return None
        return record

    async def put(self, record: AnyRecord) -> AnyRecord:
        """Store ``record``; return the record for its key, the first one if already present.

        First write wins: a repeated key returns the record already stored (identical or not)
        instead of raising, so concurrent identical requests agree on one answer. ``open`` still
        rejects a cassette file that already holds two different records for one key.
        """
        if self.mode != "record":
            raise CassetteError("cannot write to a replay cassette")
        async with self._lock:
            existing = self._records.get(record.key)
            if existing is not None:
                return existing
            snapshot = {**self._records, record.key: record}
            task = asyncio.create_task(asyncio.to_thread(self._write, snapshot))
            cancelled = False
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    cancelled = True
            task.result()
            self._records = snapshot
            if cancelled:
                raise asyncio.CancelledError
            return record

    def _write(self, snapshot: dict[str, AnyRecord]) -> None:
        records = [snapshot[key] for key in sorted(snapshot)]
        document = CassetteFile.model_validate(
            {
                "version": CASSETTE_VERSION,
                "records": [record.model_dump(mode="json") for record in records],
            }
        )
        _atomic_write(self._path, document.model_dump_json(indent=2))
