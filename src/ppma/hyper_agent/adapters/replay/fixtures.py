"""Readable, hand-authored inference fixtures selected by actual semantic inputs.

Beat labels are author metadata. They never select a response or drive a PPMA effect.
Missing and ambiguous matches fail; callers explicitly supply the semantic request context.
"""

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from ppma.hyper_agent.adapters.replay.cassette import (
    AnyRecord,
    CassetteError,
    CassetteStore,
    Record,
    ReplayConflict,
    ReplayMiss,
    canonical_json,
)
from ppma.hyper_agent.adapters.replay.fixture_times import relative

_RECORD = TypeAdapter(Record)


class Fixture(BaseModel):
    """An author-readable selector and the port's existing typed response."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str = Field(min_length=1)
    scenario: str = Field(default="shared", min_length=1)
    beat: str = Field(min_length=1)
    port: Literal["decide", "extract", "generate", "perceive", "harness"]
    task: str = Field(min_length=1)
    trigger: dict[str, Any]
    inputs: dict[str, Any]
    response: dict[str, Any]
    schema_name: str | None = None
    method: Literal["generate", "stream"] | None = None
    chunks: list[str] = Field(default_factory=list)

    def record(self, context: dict[str, Any] | None = None) -> AnyRecord:
        """Validate a response against the same schema used by recorded replay."""
        epoch = (
            datetime.fromisoformat(context["epoch"])
            if context and context.get("epoch")
            else datetime(1970, 1, 1, tzinfo=UTC)
        )
        response = relative(self.response, epoch)
        if context is not None:
            response = bind(response, context)
        if self.port == "generate" and "text_json" in response:
            response["text"] = canonical_json(response.pop("text_json"))
        value: dict[str, Any] = {
            "key": self.id,
            "port": self.port,
            "task": self.task,
            "response": response,
        }
        if self.port == "extract":
            value["schema_name"] = self.schema_name
        if self.port == "generate":
            value["method"] = self.method or "generate"
            value["chunks"] = self.chunks
        return _RECORD.validate_python(value)

    @model_validator(mode="after")
    def typed_response(self) -> "Fixture":
        if self.port == "generate" and "text" in self.response and "text_json" in self.response:
            raise ValueError("use exactly one of text and text_json")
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
    if isinstance(expected, str) and isinstance(actual, str):
        try:
            left, right = datetime.fromisoformat(expected), datetime.fromisoformat(actual)
            if left.tzinfo is not None and right.tzinfo is not None:
                return left == right
        except ValueError:
            pass
    return bool(expected == actual)


def bind(value: Any, context: dict[str, Any]) -> Any:
    """Explicit whole-value references copy input JSON; never evaluate code or expressions."""
    if isinstance(value, dict):
        return {key: bind(item, context) for key, item in value.items()}
    if isinstance(value, list):
        return [bind(item, context) for item in value]
    if isinstance(value, str) and value.startswith("${"):
        match = re.fullmatch(r"\$\{((?:inputs|trigger)(?:\.[A-Za-z0-9_]+)+)\}", value)
        if match is None:
            raise CassetteError(f"invalid fixture input reference: {value!r}")
        selected: Any = context
        for part in match[1].split("."):
            if not isinstance(selected, dict) or part not in selected:
                raise ReplayMiss(f"missing fixture input reference: {value!r}")
            selected = selected[part]
        return selected
    return value


def fixture_request(
    *,
    task: str,
    trigger: dict[str, Any],
    inputs: dict[str, Any],
    epoch: datetime | None = None,
    scenario: str | None = None,
    beat: str | None = None,
) -> str:
    """Readable semantic key supplied by a wrapper's explicit key function."""
    return canonical_json(
        {
            "task": task,
            "trigger": trigger,
            "inputs": inputs,
            "epoch": epoch.isoformat() if epoch else None,
            "scenario": scenario,
            "beat": beat,
        }
    )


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
        epoch_value = context.get("epoch")
        epoch = (
            datetime.fromisoformat(epoch_value) if epoch_value else datetime(1970, 1, 1, tzinfo=UTC)
        )
        if epoch.tzinfo is None:
            raise CassetteError("fixture epoch must be timezone-aware")
        found = [
            fixture
            for fixture in self._fixtures
            if fixture.port == port
            and fixture.task == task
            and (context.get("scenario") is None or fixture.scenario == context["scenario"])
            and (context.get("beat") is None or fixture.beat == context["beat"])
            and matches(relative(fixture.trigger, epoch), trigger)
            and matches(relative(fixture.inputs, epoch), inputs)
        ]
        if not found:
            raise ReplayMiss(f"no {port} fixture for task {task!r}, trigger {trigger!r}")
        if len(found) > 1:
            raise ReplayConflict(f"ambiguous fixtures: {[fixture.id for fixture in found]}")
        authored = canonical_json(found[0].model_dump(mode="json"))
        if not epoch_value and ("@today" in authored or "@date(today" in authored):
            raise CassetteError("relative fixtures require an explicit epoch")
        return found[0].record(context)

    async def put(self, record: AnyRecord) -> AnyRecord:
        raise CassetteError("hand-authored fixtures are replay-only")
