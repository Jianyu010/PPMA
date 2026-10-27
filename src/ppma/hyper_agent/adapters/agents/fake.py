"""``FakeAgent``: the deterministic, offline ``ask`` adapter for tests and CI (invariant 12).

A script maps a task to an answer: a JSON-able value, a ``str``, an ``AskAnswer``, an exception
(instance or class) to raise, a callable ``(AskRequest) -> any of those``, or a list consumed in
order (the last item repeats). A script key is an exact task or a dotted prefix (``"ingest."``).
Unscripted tasks get ``default(request)``: the built-in neutral answers of the plan (§3), or a
minimal instance of the requested schema for any other JSON shape. Every request is recorded in
``requests`` for assertions. JSON answers are validated against the schema like a real adapter
would, so a bad script raises ``AnswerShapeError``.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from ppma.hyper_agent.adapters.agents._render import (
    Parsed,
    abstained_in,
    match_option,
    parse_shape,
    to_answer,
)
from ppma.hyper_agent.ports import (
    AnswerShapeError,
    AskAnswer,
    AskRequest,
    ModelProvenance,
    OptionsShape,
    Task,
    TextShape,
    Usage,
)

if TYPE_CHECKING:
    from ppma.hyper_agent.ports import Agent

Default = Callable[[AskRequest], Any]


def _utcnow() -> datetime:
    return datetime.now(UTC)


def block_value(request: AskRequest, label: str) -> Any | None:
    """The parsed JSON of the context block labelled ``label`` (text as is), or ``None``."""
    for block in request.context:
        if block.label != label:
            continue
        if block.media_type == "application/json":
            try:
                return json.loads(block.content)
            except ValueError:
                return block.content
        return block.content
    return None


def _names(value: Any) -> list[str]:
    """Category names from a ``CATEGORIES`` block: a list of names or of ``{"name": ...}``."""
    if not isinstance(value, list):
        return []
    names: list[str] = []
    for item in value:
        if isinstance(item, str):
            names.append(item)
        elif isinstance(item, Mapping) and isinstance(item.get("name"), str):
            names.append(str(item["name"]))
    return names


def _events(request: AskRequest) -> list[Mapping[str, Any]]:
    event = block_value(request, "EVENT")
    if isinstance(event, Mapping):
        return [event]
    chunk = block_value(request, "CHUNK")
    if isinstance(chunk, list):
        return [item for item in chunk if isinstance(item, Mapping)]
    if isinstance(chunk, Mapping) and isinstance(chunk.get("events"), list):
        return [item for item in chunk["events"] if isinstance(item, Mapping)]
    return []


def _event_type(event: Mapping[str, Any]) -> str:
    kind = event.get("type")
    return kind if isinstance(kind, str) else "event"


def _event_id(event: Mapping[str, Any]) -> str | None:
    for key in ("event_id", "message_id", "id"):
        value = event.get(key)
        if isinstance(value, str):
            return value
    return None


def default_answer(request: AskRequest) -> Any:
    """The built-in neutral answer for a task (plan §3), by task name then by shape."""
    task = request.task
    if isinstance(request.shape, TextShape):
        return "ok"
    if isinstance(request.shape, OptionsShape):
        return request.shape.options[0]
    categories = _names(block_value(request, "CATEGORIES"))
    if task == Task.INGEST_GATE:
        return {
            "verdict": "digest",
            "categories": categories[:1],
            "reason": "fake agent: digest into the first offered category",
        }
    if task in (Task.INGEST_EXTRACT, Task.INGEST_BATCH_EXTRACT):
        events = _events(request) or [{}]
        records: list[dict[str, Any]] = []
        for event in events:
            for category in categories:
                record: dict[str, Any] = {
                    "category": category,
                    "text": _event_type(event),
                    "data": {},
                }
                event_id = _event_id(event)
                if task == Task.INGEST_BATCH_EXTRACT and event_id is not None:
                    record["event_id"] = event_id
                records.append(record)
        return {"records": records, "other_categories": []}
    if task == Task.INGEST_INTAKE:
        events = _events(request) or [{}]
        intake_records = [
            {"category": category, "text": _event_type(event), "data": {}}
            for event in events
            for category in categories
        ]
        return {
            "records": intake_records,
            "other_categories": [],
            "apply": [
                {
                    "verb": "observe",
                    "args": {"record": index, "confidence": 0.6},
                    "reason": "fake agent: observe each record",
                }
                for index in range(len(intake_records))
            ],
            "deviations": [],
        }
    if task in (
        Task.INGEST_JURISDICTION,
        Task.INGEST_BURST_JURISDICTION,
        Task.INGEST_BATCH_JURISDICTION,
    ):
        offered = block_value(request, "RECORDS")
        count = len(offered) if isinstance(offered, list) else 0
        return {
            "apply": [
                {
                    "verb": "observe",
                    "args": {"record": index, "confidence": 0.6},
                    "reason": "fake agent: observe each record",
                }
                for index in range(count)
            ],
            "deviations": [],
            "unplaced": [],
        }
    if task == Task.INGEST_TRIM:
        return {"apply": [], "deviations": []}
    if task == Task.COMMAND_DECIDE:
        return {
            "review": "fake agent: nothing to do.",
            "commands": [],
            "dispatch": None,
            "plans": [],
            "unmet": [],
            "silence": "fake agent: nothing to do",
        }
    if task == Task.COMMAND_EXIT_CHECK:
        return {"verdict": "let_go", "until": None, "reason": "fake agent: let go"}
    if task == Task.MISSION_RUN:
        return {
            "outcome": "completed",
            "report": "fake agent: the mission completed with nothing to report.",
            "evidence": [],
            "proposed": {"commands": [], "plan": None},
        }
    return minimal_instance(request.shape.schema)


def minimal_instance(schema: Mapping[str, Any], root: Mapping[str, Any] | None = None) -> Any:
    """A smallest value that fits ``schema``: required properties only, first enum value."""
    root = schema if root is None else root
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        target: Any = root
        for part in ref[2:].split("/"):
            target = target.get(part, {}) if isinstance(target, Mapping) else {}
        return minimal_instance(target if isinstance(target, Mapping) else {}, root)
    if "const" in schema:
        return schema["const"]
    if isinstance(schema.get("enum"), list) and schema["enum"]:
        return schema["enum"][0]
    for key in ("anyOf", "oneOf", "allOf"):
        branches = schema.get(key)
        if isinstance(branches, list) and branches:
            return minimal_instance(branches[0], root)
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = kind[0] if kind else None
    if kind == "object" or (kind is None and "properties" in schema):
        properties = schema.get("properties")
        properties = properties if isinstance(properties, Mapping) else {}
        required = schema.get("required", ())
        return {
            name: minimal_instance(properties.get(name, {}), root)
            for name in required
            if isinstance(name, str)
        }
    if kind == "array":
        minimum = schema.get("minItems")
        items = schema.get("items")
        if isinstance(minimum, int) and minimum > 0 and isinstance(items, Mapping):
            return [minimal_instance(items, root) for _ in range(minimum)]
        return []
    if kind == "string":
        return "ok"
    if kind == "integer":
        return int(schema.get("minimum", 0))
    if kind == "number":
        return float(schema.get("minimum", 0.0))
    if kind == "boolean":
        return False
    return None


class FakeAgent:
    """Scripted ``ask`` answers; see the module docstring for the script forms."""

    def __init__(
        self,
        script: Mapping[str, Any] | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
        default: Default = default_answer,
    ) -> None:
        self._script: dict[str, Any] = dict(script) if script is not None else {}
        self._cursors: dict[str, int] = {}
        self._clock = clock if clock is not None else _utcnow
        self._default = default
        self.requests: list[AskRequest] = []

    @property
    def name(self) -> str:
        """The adapter id."""
        return "fake"

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Answer from the script, else from ``default``; a shape mismatch is an error."""
        self.requests.append(request)
        key = self._script_key(request.task)
        item = self._script[key] if key is not None else self._default(request)
        return self._resolve(request, key, item)

    def _script_key(self, task: str) -> str | None:
        if task in self._script:
            return task
        prefixes = [
            key
            for key in self._script
            if key.endswith(".") and task.startswith(key) and task != key
        ]
        return max(prefixes, key=len) if prefixes else None

    def _resolve(self, request: AskRequest, key: str | None, item: Any) -> AskAnswer:
        if isinstance(item, list) and key is not None:
            index = self._cursors.get(key, 0)
            self._cursors[key] = index + 1
            item = item[min(index, len(item) - 1)] if item else None
        if callable(item) and not isinstance(item, type):
            item = item(request)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, type) and issubclass(item, BaseException):
            raise item()
        if isinstance(item, AskAnswer):
            return item
        parsed = self._parse(request, item)
        provenance = ModelProvenance(adapter="fake", model=None, at=self._clock())
        return to_answer(
            parsed,
            provenance=provenance,
            usage=Usage(),
            calls=1,
            abstained=abstained_in(request.shape, parsed),
        )

    @staticmethod
    def _parse(request: AskRequest, item: Any) -> Parsed:
        shape = request.shape
        if isinstance(shape, TextShape):
            return Parsed(text=item if isinstance(item, str) else json.dumps(item))
        if isinstance(shape, OptionsShape):
            if isinstance(item, Mapping):
                return _probabilities(shape, item)
            if not isinstance(item, str):
                raise AnswerShapeError(f"task={request.task}: an option answer must be a string")
            return parse_shape(request, item)
        if isinstance(item, str):
            return parse_shape(request, item)
        return parse_shape(request, "", structured=item)


def _probabilities(shape: OptionsShape, raw: Mapping[Any, Any]) -> Parsed:
    """A scripted ``{option: probability}`` answer, normalised over the request's options."""
    probabilities: dict[str, float] = dict.fromkeys(shape.options, 0.0)
    for key, number in raw.items():
        option = match_option(str(key), shape.options)
        if option is None:
            raise AnswerShapeError(f"scripted probability names an unknown option {key!r}")
        probabilities[option] += float(number)
    total = sum(probabilities.values())
    if total <= 0:
        raise AnswerShapeError("scripted probabilities must have a positive total")
    shares = {option: value / total for option, value in probabilities.items()}
    # The likeliest option is the choice, in the shape's order on a tie (#155).
    chosen = max(shape.options, key=lambda option: shares[option])
    return Parsed(options=shares, chosen=chosen)


if TYPE_CHECKING:
    _check_agent: Agent = FakeAgent()
