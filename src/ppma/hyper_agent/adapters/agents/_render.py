"""Prompt rendering and answer parsing shared by the real ``ask`` adapters.

``render_prompt`` turns an ``AskRequest`` into one text: the instructions, one
``### HISTORY n (role)`` section per history message, one ``### LABEL`` section per context
block, the attachments, the tools, the question and the shape instruction.
When the agent can see an attached picture (a file it opens, or an image part sent with the
message), the attachments section ends with ``PICTURE_INSTRUCTION``: a generic request to look
at it and say what is in it (#370; no domain text, ADR-0028).
``parse_shape`` reads a raw answer back into the requested shape (JSON extraction tolerant of a
fenced block or surrounding prose, schema validation, option matching) and raises
``AnswerShapeError`` when it does not fit. ``answer_with_reask`` is the one re-ask rule of spec
§15: a shape failure is re-asked once with the prompts doc §9 wording; a second failure is
permanent. Nothing here knows which agent runs the prompt.
"""

from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, replace
from typing import Any, overload

from ppma.hyper_agent.adapters.agents._schema import validate
from ppma.hyper_agent.ports import (
    AnswerShape,
    AnswerShapeError,
    AskAnswer,
    AskRequest,
    Attachment,
    InferenceError,
    JsonShape,
    ModelProvenance,
    OptionsShape,
    TextShape,
    Usage,
)

_TEXT_MIME_PREFIXES = ("text/",)
_TEXT_MIME_TYPES = frozenset({"application/json", "application/xml", "application/x-yaml"})
_IMAGE_MIME_PREFIX = "image/"
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def is_text_attachment(attachment: Attachment) -> bool:
    """Whether an attachment's bytes can be shown inline as text."""
    mime = attachment.mime_type.split(";", 1)[0].strip().lower()
    return mime.startswith(_TEXT_MIME_PREFIXES) or mime in _TEXT_MIME_TYPES


PICTURE_INSTRUCTION = (
    "Look at every attached picture before you answer, and say what is in it: the things, "
    "people, text and setting you can identify. What a picture shows is part of the content "
    "you were given."
)
"""Asked whenever the agent can see an attached picture (#370): identifications come back."""


def is_picture(attachment: Attachment) -> bool:
    """Whether an attachment is an image (``image/*``)."""
    return attachment.mime_type.strip().lower().startswith(_IMAGE_MIME_PREFIX)


def render_prompt(request: AskRequest, *, files: Mapping[int, str] | None = None) -> str:
    """The whole prompt: instructions, the history (``render_history``), then the body
    (``render_body``). A request without history renders exactly as it did before history."""
    head = request.instructions.rstrip()
    if request.history:
        head = f"{head}\n\n{render_history(request)}"
    return f"{head}\n\n{render_body(request, files=files)}"


def render_history(request: AskRequest) -> str:
    """The history joined for an agent that takes one prompt: one ``### HISTORY n (role)``
    section per message, in order, each verbatim (never stripped, like ``openai_compat``);
    empty without history."""
    return "\n\n".join(
        f"### HISTORY {index} ({message.role})\n{message.text}"
        for index, message in enumerate(request.history, start=1)
    )


def render_body(
    request: AskRequest,
    *,
    files: Mapping[int, str] | None = None,
    shown: Collection[int] = frozenset(),
) -> str:
    """Everything after the instructions: context sections, attachments, tools, question, shape.

    ``files`` maps an attachment's position to the path an agent with file access can read it
    from (positions, not names: two attachments may share a name); ``shown`` holds the positions
    of pictures sent with the message itself (an image part). A binary attachment with neither is
    described, never dumped.
    """
    parts: list[str] = []
    for block in request.context:
        parts.append(f"### {block.label}\n{block.content.rstrip()}")
    if request.attachments:
        lines = [
            _render_attachment(index, item, files, shown)
            for index, item in enumerate(request.attachments)
        ]
        visible = {*(files or {}), *shown}
        if any(is_picture(item) and i in visible for i, item in enumerate(request.attachments)):
            lines.append(PICTURE_INSTRUCTION)
        parts.append("### ATTACHMENTS\n" + "\n".join(lines))
    if request.tools:
        tools = [
            {"name": tool.name, "description": tool.description, "schema": dict(tool.schema)}
            for tool in request.tools
        ]
        parts.append("### TOOLS\n" + json.dumps(tools, sort_keys=True, ensure_ascii=False))
    parts.append(f"### QUESTION\n{request.question.rstrip()}")
    parts.append(closing_instruction(request))
    return "\n\n".join(parts)


def _render_attachment(
    index: int, attachment: Attachment, files: Mapping[int, str] | None, shown: Collection[int]
) -> str:
    head = f"- {attachment.name} ({attachment.mime_type})"
    if attachment.uri is not None:
        return f"{head}: {attachment.uri}"
    data = attachment.data if attachment.data is not None else b""
    if index in shown:
        return f"{head}, {len(data)} bytes: shown with this message"
    path = files.get(index) if files else None
    if is_text_attachment(attachment) and path is None:
        text = data.decode("utf-8", errors="replace")
        return f"{head}:\n```\n{text.rstrip()}\n```"
    if path is not None:
        return f"{head}, {len(data)} bytes: read the file at {path}"
    return f"{head}, {len(data)} bytes: binary, not readable by this agent"


def shape_text(shape: AnswerShape) -> str:
    """The instruction naming the shape the agent must answer in."""
    if isinstance(shape, JsonShape):
        schema = json.dumps(dict(shape.schema), sort_keys=True, ensure_ascii=False)
        return f"Answer with JSON matching this schema, and nothing else:\n{schema}"
    if isinstance(shape, OptionsShape):
        options = ", ".join(json.dumps(option) for option in shape.options)
        return f"Answer with exactly one of these options, and nothing else: {options}"
    return "Answer in plain text."


def shape_instruction(request: AskRequest) -> str:
    """The closing instruction telling the agent what shape to answer in."""
    return shape_text(request.shape)


SHAPE_POINTER = "Answer with JSON matching the schema in the instructions, and nothing else."
"""The body's close when the answer schema already rides in the instructions (#1009)."""


def closing_instruction(request: AskRequest) -> str:
    """The body's closing instruction: ``SHAPE_POINTER`` when the caller put the JSON schema in
    the instructions (``AskRequest.shape_in_instructions``), else the full shape instruction."""
    if request.shape_in_instructions and isinstance(request.shape, JsonShape):
        return SHAPE_POINTER
    return shape_instruction(request)


def reask_text(error: str) -> str:
    """The prompts doc §9 wording appended to a re-ask after a shape failure."""
    return (
        f"Your previous answer did not match the required shape: {error}. "
        "Answer again with JSON in exactly the requested shape."
    )


TRUNCATED = "the answer was cut off at the output limit before it was complete"
"""The shape error of an answer the endpoint stopped at its output budget (#688)."""


def reask_truncated_text(shape: AnswerShape) -> str:
    """The re-ask after an answer cut off at the output limit: the same §9 ask, shorter."""
    again = (
        "answer again, completely and in fewer words"
        if isinstance(shape, TextShape)
        else "answer again with JSON in exactly the requested shape"
    )
    return (
        f"Your previous answer did not match the required shape: {TRUNCATED}. "
        f"Think briefly, keep every reason to a few words, and {again}."
    )


class _NonFiniteJSONError(ValueError):
    """A malformed number must not trigger extraction of an inner fragment."""


def _reject_json_constant(value: str) -> None:
    """Python's NaN/Infinity extensions are not valid JSON."""
    raise _NonFiniteJSONError("non-finite JSON constant")


def _finite_json_float(value: str) -> float:
    """Reject numbers such as 1e999 that overflow to infinity in Python."""
    number = float(value)
    if not math.isfinite(number):
        raise _NonFiniteJSONError("non-finite JSON number")
    return number


def extract_json(raw_text: str) -> Any:
    """Parse the JSON in a raw answer, tolerating a fenced block or surrounding prose."""
    text = raw_text.strip()
    try:
        return json.loads(
            text, parse_constant=_reject_json_constant, parse_float=_finite_json_float
        )
    except _NonFiniteJSONError:
        raise
    except ValueError:
        pass
    fenced = _FENCE.search(text)
    if fenced is not None:
        try:
            return json.loads(
                fenced.group(1).strip(),
                parse_constant=_reject_json_constant,
                parse_float=_finite_json_float,
            )
        except _NonFiniteJSONError:
            raise
        except ValueError:
            pass
    decoder = json.JSONDecoder(
        parse_constant=_reject_json_constant,
        parse_float=_finite_json_float,
    )
    for index, char in enumerate(text):
        if char not in "{[":
            continue
        try:
            value, _end = decoder.raw_decode(text, index)
        except _NonFiniteJSONError:
            raise
        except ValueError:
            continue
        return value
    raise ValueError("no JSON value found in the answer")


def match_option(value: str, options: tuple[str, ...]) -> str | None:
    """Map an answer onto an option, ignoring whitespace, surrounding quotes and case.

    Returns the option only when the normalised answer matches exactly one option, so an
    ambiguous answer (two options differing only by case) is still rejected.
    """
    candidate = value.strip().rstrip(".")
    while len(candidate) >= 2 and candidate[0] == candidate[-1] and candidate[0] in "\"'`":
        candidate = candidate[1:-1].strip()
    matches = [option for option in options if option.lower() == candidate.lower()]
    return matches[0] if len(matches) == 1 else None


def _option_candidate(raw_text: str) -> str:
    """The text to match against the options: the raw answer, or the string inside its JSON."""
    try:
        parsed = extract_json(raw_text)
    except ValueError:
        return raw_text
    if isinstance(parsed, str):
        return parsed
    if isinstance(parsed, Mapping) and len(parsed) == 1:
        (inner,) = parsed.values()
        if isinstance(inner, str):
            return inner
    return raw_text


@dataclass(frozen=True, slots=True)
class Parsed:
    """An answer read into its shape: exactly one of the three fields is set.

    ``chosen`` is the option the engine named, for an ``OptionsShape``; the probabilities are
    derived from it, so the choice itself has to survive the parse to say whether it was the
    abstain option (#155).
    """

    text: str | None = None
    json: Any | None = None
    options: dict[str, float] | None = None
    chosen: str | None = None


def parse_shape(request: AskRequest, raw_text: str, *, structured: Any | None = None) -> Parsed:
    """Read ``raw_text`` into ``request.shape``; ``AnswerShapeError`` names what is wrong.

    ``structured`` is a JSON value the backend already parsed (Claude Code's
    ``structured_output``); when given it is validated instead of the text.
    """
    shape = request.shape
    if isinstance(shape, TextShape):
        if not re.sub(r"[\s\u200b\u200c\u200d\ufeff]", "", raw_text):
            raise AnswerShapeError("$: text answer is empty or whitespace")
        return Parsed(text=raw_text)
    if isinstance(shape, JsonShape):
        if structured is not None:
            value = structured
        else:
            try:
                value = extract_json(raw_text)
            except ValueError as exc:
                raise AnswerShapeError(f"$: {exc}") from exc
        problems = validate(shape.schema, value)
        if problems:
            raise AnswerShapeError("; ".join(problems))
        return Parsed(json=value)
    chosen = match_option(_option_candidate(raw_text), shape.options)
    if chosen is None:
        raise AnswerShapeError(
            f"$: the answer must be exactly one of {list(shape.options)!r}, "
            f"got {raw_text.strip()[:80]!r}"
        )
    return Parsed(
        options={option: 1.0 if option == chosen else 0.0 for option in shape.options},
        chosen=chosen,
    )


@dataclass(frozen=True, slots=True)
class RawAnswer:
    """One model call's result before shape parsing."""

    text: str
    usage: Usage
    provenance: ModelProvenance
    structured: Any | None = None
    truncated: bool = False
    """The endpoint stopped at the ask's output budget (``AskBudget.max_tokens``), so the text
    is cut: whatever its shape and content it is re-asked once, shorter, never returned."""

    calls: int = 1
    """Physical egress attempts that produced this response (including HTTP 400 fallback)."""


@dataclass(frozen=True, slots=True)
class ReAsk:
    """The second call after a shape failure: the previous answer and the §9 instruction."""

    previous: str
    text: str


Call = Callable[[ReAsk | None], Awaitable[RawAnswer]]


def add_usage(first: Usage, second: Usage) -> Usage:
    """Sum two usages (tokens and cost)."""
    return Usage(
        input_tokens=first.input_tokens + second.input_tokens,
        output_tokens=first.output_tokens + second.output_tokens,
        cost_usd=first.cost_usd + second.cost_usd,
        # Re-ask cost is known only if every physical attempt reports it.
        cost_known=first.cost_known and second.cost_known,
        cache_read_tokens=_known_sum(first.cache_read_tokens, second.cache_read_tokens),
        cache_write_tokens=_known_sum(first.cache_write_tokens, second.cache_write_tokens),
    )


def _known_sum(first: int | None, second: int | None) -> int | None:
    """A cache count summed over attempts: unknown if any attempt did not report it."""
    return None if first is None or second is None else first + second


@overload
def add_known(first: Usage | None, second: Usage) -> Usage: ...


@overload
def add_known(first: Usage | None, second: Usage | None) -> Usage | None: ...


def add_known(first: Usage | None, second: Usage | None) -> Usage | None:
    """Two legs summed, either of which may have reported nothing (``None``) (#2021).

    A leg that reported no usage is unknown, never a measured zero: an invented ``Usage()`` would
    count its tokens as zero and — through ``add_usage``'s ``_known_sum`` — erase the cache counts
    that a leg which *did* report them had just contributed.
    """
    if first is None:
        return second
    if second is None:
        return first
    return add_usage(first, second)


@overload
def with_unmeasured(total: Usage, unmeasured: bool) -> Usage: ...


@overload
def with_unmeasured(total: Usage | None, unmeasured: bool) -> Usage | None: ...


def with_unmeasured(total: Usage | None, unmeasured: bool) -> Usage | None:
    """``total`` marked as a lower bound because one of its legs went unmeasured (#2021).

    What was reported stays reported; ``cost_known`` is cleared so that a total leaving a leg out
    never reads as a complete measurement (``core/asking.py`` reads exactly that flag).
    """
    if total is None or not unmeasured:
        return total
    return replace(total, cost_known=False)


def to_answer(
    parsed: Parsed,
    *,
    provenance: ModelProvenance,
    usage: Usage,
    calls: int,
    abstained: bool = False,
) -> AskAnswer:
    """Build the port's answer from a parsed shape; never calibrated (invariant 10)."""
    return AskAnswer(
        text=parsed.text,
        json=parsed.json,
        options=parsed.options,
        calibrated=False,
        provenance=provenance,
        usage=usage,
        calls=calls,
        abstained=abstained,
    )


def _timed(provenance: ModelProvenance, started: float) -> ModelProvenance:
    """Stamp the ask's wall-clock latency (milliseconds) on the answer's provenance (#155)."""
    return replace(provenance, latency_ms=round((time.perf_counter() - started) * 1000, 1))


def abstained_in(shape: AnswerShape, parsed: Parsed) -> bool:
    """Whether the engine chose the shape's abstain option (#155); only ``OptionsShape`` has one."""
    return (
        isinstance(shape, OptionsShape)
        and shape.abstain is not None
        and parsed.chosen == shape.abstain
    )


async def answer_with_reask(request: AskRequest, call: Call) -> AskAnswer:
    """Run ``call`` once; on a shape failure re-ask once (spec §15), then give up.

    ``call(None)`` is the first model call; ``call(ReAsk(...))`` the second, which the adapter
    turns into "the same request plus the previous answer and the §9 text". Usage is summed over
    both calls and the provenance is the last call's. A failing raw re-ask reports calls for
    *that invocation only*; its error propagates with ``calls = first.calls + failed.calls``
    to include the first reply's physical attempts, without inventing an egress for a rejected
    repair.
    """
    started = time.perf_counter()
    first = await call(None)
    try:
        parsed = _parse(request, first)
    except AnswerShapeError as exc:
        if first.truncated:
            text = reask_truncated_text(request.shape)
        elif isinstance(request.shape, TextShape):
            text = (
                f"Your previous answer did not match the required shape: {exc}. "
                "Answer again in non-empty plain text."
            )
        elif isinstance(request.shape, OptionsShape):
            text = (
                f"Your previous answer did not match the required shape: {exc}. "
                "Answer again with exactly one of the listed options."
            )
        else:
            text = reask_text(str(exc))
        try:
            second = await call(ReAsk(previous=first.text, text=text))
        except InferenceError as failed:
            failed.usage = (
                with_unmeasured(add_known(first.usage, failed.usage), failed.usage is None)
                if failed.calls
                else first.usage
            )
            failed.calls += first.calls  # Include all physical sends for the first reply.
            raise
        try:
            parsed = _parse(request, second)
        except AnswerShapeError as retry_exc:
            failure = AnswerShapeError(
                f"task={request.task}: answer broke its shape twice: {retry_exc}"
            )
            failure.calls = first.calls + second.calls  # Both replies and any HTTP 400 fallbacks.
            failure.usage = add_usage(first.usage, second.usage)
            raise failure from retry_exc
        return to_answer(
            parsed,
            provenance=_timed(second.provenance, started),
            usage=add_usage(first.usage, second.usage),
            calls=first.calls + second.calls,
            abstained=abstained_in(request.shape, parsed),
        )
    return to_answer(
        parsed,
        provenance=_timed(first.provenance, started),
        usage=first.usage,
        calls=first.calls,
        abstained=abstained_in(request.shape, parsed),
    )


def _parse(request: AskRequest, raw: RawAnswer) -> Parsed:
    """``parse_shape``; an answer the endpoint stopped at the output limit is cut off whatever
    its shape and content (free text always parses, and a part of it is not an answer, #688)."""
    if raw.truncated:
        raise AnswerShapeError(f"$: {TRUNCATED}")
    return parse_shape(request, raw.text, structured=raw.structured)
