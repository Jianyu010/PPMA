"""Readable, hand-authored inference fixtures selected by actual semantic inputs.

Beat labels are author metadata. They never select a response or drive a PPMA effect.
Missing and ambiguous matches fail; callers explicitly supply the semantic request context.
"""

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from ppma.adapters.cassette import (
    AnyRecord,
    CassetteError,
    CassetteStore,
    Record,
    ReplayConflict,
    ReplayMiss,
    canonical_json,
)

_RECORD = TypeAdapter(Record)


class Fixture(BaseModel):
    """An author-readable selector and the port's existing typed response."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str = Field(min_length=1)
    beat: str = Field(min_length=1)
    port: Literal["decide", "extract", "generate", "perceive", "harness"]
    task: str = Field(min_length=1)
    trigger: dict[str, Any]
    inputs: dict[str, Any]
    response: dict[str, Any]
    schema_name: str | None = None
    method: Literal["generate", "stream"] | None = None
    chunks: list[str] = Field(default_factory=list)

    def record(self) -> AnyRecord:
        """Validate a response against the same schema used by recorded replay."""
        value: dict[str, Any] = {
            "key": self.id,
            "port": self.port,
            "task": self.task,
            "response": self.response,
        }
        if self.port == "extract":
            value["schema_name"] = self.schema_name
        if self.port == "generate":
            value["method"] = self.method or "generate"
            value["chunks"] = self.chunks
        return _RECORD.validate_python(value)

    @model_validator(mode="after")
    def typed_response(self) -> "Fixture":
        self.record()
        return self


class FixtureFile(BaseModel):
    """Version one author format; no request hashes appear in the file."""

    model_config = ConfigDict(extra="forbid")
    version: Literal[1]
    fixtures: list[Fixture]

    @model_validator(mode="after")
    def unique_ids(self) -> "FixtureFile":
        ids = [fixture.id for fixture in self.fixtures]
        if len(ids) != len(set(ids)):
            raise ValueError("fixture ids must be unique")
        return self


def matches(expected: Any, actual: Any) -> bool:
    """Recursive object subset, exact arrays and values; booleans are not numbers."""
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and matches(value, actual[key]) for key, value in expected.items()
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(expected) == len(actual)
            and all(matches(left, right) for left, right in zip(expected, actual, strict=True))
        )
    if isinstance(expected, bool) or isinstance(actual, bool):
        return bool(type(expected) is type(actual) and expected == actual)
    return bool(expected == actual)


def fixture_request(*, task: str, trigger: dict[str, Any], inputs: dict[str, Any]) -> str:
    """Readable semantic key supplied by a wrapper's explicit key function."""
    return canonical_json({"task": task, "trigger": trigger, "inputs": inputs})


class FixtureStore(CassetteStore):
    """Replay-store interface for the existing wrappers, with readable selectors."""

    def __init__(self, path: Path, document: FixtureFile) -> None:
        super().__init__(path, mode="replay")
        self._fixtures = document.fixtures

    @classmethod
    def open(cls, path: Path, *, mode: Literal["record", "replay"] = "replay") -> "FixtureStore":
        if mode != "replay":
            raise CassetteError("hand-authored fixtures are replay-only")
        try:
            document = FixtureFile.model_validate_json(path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            raise CassetteError(f"invalid fixture file {path}: {exc}") from exc
        return cls(path, document)

    def get(self, port: str, key: str) -> AnyRecord | None:
        try:
            context = json.loads(key)
            task, trigger, inputs = context["task"], context["trigger"], context["inputs"]
        except (ValueError, TypeError, KeyError) as exc:
            raise CassetteError("fixture keys require task, trigger and semantic inputs") from exc
        found = [
            fixture
            for fixture in self._fixtures
            if fixture.port == port
            and fixture.task == task
            and matches(fixture.trigger, trigger)
            and matches(fixture.inputs, inputs)
        ]
        if not found:
            raise ReplayMiss(f"no {port} fixture for task {task!r}, trigger {trigger!r}")
        if len(found) > 1:
            raise ReplayConflict(f"ambiguous fixtures: {[fixture.id for fixture in found]}")
        return found[0].record()

    async def put(self, record: AnyRecord) -> None:
        raise CassetteError("hand-authored fixtures are replay-only")
