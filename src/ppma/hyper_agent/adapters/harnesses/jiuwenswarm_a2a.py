"""Text-only JiuwenSwarm A2A Harness for #807: parsing, budget and refusal rules.

The transport is injected: this module holds no HTTP client, SDK, credentials or endpoint
discovery. The concrete one is ``jiuwenswarm_http`` (policy, DNS pinning, byte bounds) and the
``jiuwenswarm-a2a`` engine slot in ``bootstrap`` builds it lazily. A dispatch runs once; an
ambiguous submission is never resubmitted, and tool traces are never surfaced as an answer.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from ppma.hyper_agent.adapters.harnesses.trust import envelope_labels
from ppma.hyper_agent.ports.errors import (
    BudgetExhaustedError,
    NotClearedError,
    PermanentInferenceError,
)
from ppma.hyper_agent.ports.harness import (
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
)
from ppma.hyper_agent.ports.trust import EngineTrust
from ppma.hyper_agent.ports.types import ModelProvenance, Usage

A2ATransport = Callable[[dict[str, Any]], Awaitable[object]]
MAX_REQUEST_BYTES = 16_384
MAX_RESPONSE_BYTES = 32_768
MAX_REPORT_BYTES = 16_384


def _refuse(message: str) -> PermanentInferenceError:
    """Mark a proven preflight/protocol failure as unsent or non-retryable."""
    error = PermanentInferenceError(message)
    error.calls = 0
    return error


def build_message(text: str, request_id: str, context_id: str) -> dict[str, Any]:
    """One ``SendMessage`` request with a single text part.

    The text is the whole prompt (a mission's JSON body, or an ask rendered for the gateway):
    the adapter never sends a file, a tool trace or a second part.
    """
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "SendMessage",
        "params": {
            "message": {
                "messageId": f"ppma-message-{request_id}",
                "contextId": context_id,
                "role": "ROLE_USER",
                "parts": [{"text": text}],
            }
        },
    }


def encode_request(payload: Mapping[str, Any], *, limit: int = MAX_REQUEST_BYTES) -> bytes:
    """UTF-8 JSON bytes of one A2A request, held to ``limit``."""
    try:
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, OverflowError, UnicodeError, RecursionError):
        raise _refuse("A2A request contains invalid UTF-8 or data") from None
    if len(body) > limit:
        raise _refuse("A2A request exceeds allowed byte size")
    return body


def _budget_refuse(message: str) -> BudgetExhaustedError:
    """A hard budget refusal happened before any request left PPMA."""
    error = BudgetExhaustedError(message)
    error.calls = 0
    return error


def _restates_its_parts(parts: list[str]) -> bool:
    """True when the last part is the earlier parts written out again, in order.

    JiuwenSwarm's gateway answers with one part per streamed token and then the assembled
    text. Only a reproduction of the whole is dropped, so an answer that genuinely arrives in
    several parts is still reported whole.

    The comparison ignores whitespace between the parts: the gateway strips each part, so a
    streamed ``echo ppma-probe`` arrives as ``"`echo"`` + ``"ppma-probe`"`` and would otherwise
    not be recognised — reporting the answer twice (#807 live run, 2026-10-26).
    """
    if len(parts) < 2:
        return False
    final, earlier = parts[-1], parts[:-1]
    if any(final == joiner.join(earlier) for joiner in ("", " ", "\n")):
        return True
    return bool(final) and _squash(final) == _squash("".join(earlier))


def _squash(value: str) -> str:
    """The text without any whitespace, so a stripped stream still matches its assembled part."""
    return "".join(value.split())


def _without_blank_ends(parts: list[str]) -> list[str]:
    """``parts`` without the leading and trailing segments that carry no text.

    The gateway streams one part per token, so a chunk can be blank. At either end it is stream
    framing, not text: a blank last part cannot be the assembled answer the restatement check
    looks for — leaving it last would hide that answer and report the reply twice — and a blank
    first part would otherwise open the report with a space the answer never had (#1513, F1/F2).
    """
    start, end = 0, len(parts)
    while start < end and not parts[start].strip():
        start += 1
    while end > start and not parts[end - 1].strip():
        end -= 1
    return parts[start:end]


_TOOL_TRACE_PREFIXES = (
    "[tool_call] ",
    "[tool_result",  # "[tool_result] …" and "[tool_result:bash] …" alike
    "[PERMISSION_DENIED] ",
)
"""How the pinned gateway renders a tool event as text in the response artifact (#807).

``channel_manager/protocol/a2a/a2a_connect.py`` appends ``[tool_call] name`` for
``CHAT_TOOL_CALL`` and ``[tool_result:name] …`` for ``CHAT_TOOL_RESULT``; a call the deployment's
permission rules refuse arrives as ``[PERMISSION_DENIED] Denied by rule: tools.<name>``. These
are working state, like reasoning: PPMA reports the answer, never the trace. A model answer that
opens with the same literal prefix is dropped too — the shape is only produced by tool events,
and failing closed beats leaking one.
"""


def _is_tool_trace(text: str) -> bool:
    """Whether one response part is the gateway's rendering of a tool event, not an answer."""
    return text.lstrip().startswith(_TOOL_TRACE_PREFIXES)


_ECHOED_FIELDS = frozenset({"history", "status"})
"""Task fields the gateway fills from what PPMA sent, not from what it answered.

The pinned gateway echoes the submitted message under ``history``, so measuring the whole task
would refuse a normal ask — a Core prompt is far larger than a reply — while the answer is
short. ``status`` may carry working-state reasoning, which is never read. The reply allowance
therefore applies to the artifacts, and the transport's own byte cap bounds the whole body.
"""


def task_of(response: object, request_id: str, context_id: str) -> Mapping[str, Any]:
    """The task this reply answers, or a permanent error (#807).

    A reply is evidence only about the exchange it belongs to. Both the answer reader
    (``parse_final_response``) and the tool-enforcement classifier
    (``jiuwenswarm_enforcement.tool_attempt``) bind it to the JSON-RPC request id, the A2A
    context and a non-empty task id before reading any content, so a reply to another request —
    or one synthesized to look like this exchange's — cannot be counted as evidence for it.
    """
    if not isinstance(response, Mapping):
        raise PermanentInferenceError("A2A response is not an object")
    if response.get("jsonrpc") != "2.0" or response.get("id") != request_id:
        raise PermanentInferenceError("A2A JSON-RPC identity mismatch")
    if "error" in response:
        raise PermanentInferenceError("A2A returned a remote error; do not resubmit")
    result = response.get("result")
    if not isinstance(result, Mapping):
        raise PermanentInferenceError("A2A missing result")
    task = result.get("task", result)
    if not isinstance(task, Mapping):
        raise PermanentInferenceError("A2A result is not a task")
    if task.get("contextId") != context_id or not (isinstance(task.get("id"), str) and task["id"]):
        raise PermanentInferenceError("A2A task identity mismatch")
    return task


def parse_final_response(response: object, request_id: str, context_id: str) -> str:
    """Read only a terminal task's 'response' text artifact; never thought or tool traces."""
    task = task_of(response, request_id, context_id)
    try:
        size = len(
            json.dumps(
                {key: value for key, value in task.items() if key not in _ECHOED_FIELDS},
                allow_nan=False,
                ensure_ascii=False,
            ).encode("utf-8")
        )
    except (TypeError, ValueError, OverflowError, UnicodeError, RecursionError) as exc:
        raise PermanentInferenceError("A2A returned an invalid JSON result") from exc
    if size > MAX_RESPONSE_BYTES:
        raise PermanentInferenceError("A2A response exceeds allowed byte size")
    status = task.get("status")
    if not isinstance(status, Mapping) or status.get("state") != "TASK_STATE_COMPLETED":
        raise PermanentInferenceError("A2A task not completed; do not resubmit")
    artifacts = task.get("artifacts")
    if not isinstance(artifacts, list) or not artifacts:
        raise PermanentInferenceError("A2A completed without a response artifact")
    texts: list[str] = []
    traces = False
    answer_started = False
    seen_response = False
    for artifact in artifacts:
        if not isinstance(artifact, Mapping):
            raise PermanentInferenceError("A2A malformed artifact")
        if artifact.get("name") != "response":
            # Tool traces, auxiliary artifacts and working-state data are not proposals.
            continue
        if seen_response:
            raise PermanentInferenceError("A2A returned multiple final response artifacts")
        seen_response = True
        metadata = artifact.get("metadata")
        if metadata is not None and (
            not isinstance(metadata, Mapping) or metadata.get("jiuwen_thought")
        ):
            raise PermanentInferenceError("A2A response marked as reasoning")
        parts = artifact.get("parts")
        if not isinstance(parts, list) or not parts:
            raise PermanentInferenceError("A2A response has no text parts")
        for part in parts:
            if not isinstance(part, Mapping):
                raise PermanentInferenceError("A2A malformed response part")
            part_meta = part.get("metadata")
            if part_meta is not None and (
                not isinstance(part_meta, Mapping) or part_meta.get("jiuwen_thought")
            ):
                raise PermanentInferenceError("A2A part marked as reasoning")
            # A2A parts are a tagged union: a text value cannot launder a file
            # or structured payload attached to the same untrusted part.
            if any(field in part for field in ("file", "data", "url", "raw")):
                raise PermanentInferenceError("A2A response includes unsupported non-text data")
            value = part.get("text")
            # A part is a segment of the answer, not an answer of its own: the gateway strips
            # the chunks it streams, so one of them can be blank, and blank text must not fail
            # the reply it belongs to (#1512).
            if not isinstance(value, str):
                raise PermanentInferenceError("A2A response includes unsupported non-text data")
            if _is_tool_trace(value):
                # Leading tool events are working state. A marker after answer text
                # began is ambiguous: the assembled final answer may itself start
                # with a marker while earlier streamed tokens remain in `texts`.
                # Refuse instead of displaying broken-up tool-event text (F1).
                # A blank segment is not answer text, so it keeps a later trace leading
                # (#1513, review F1).
                if answer_started:
                    raise PermanentInferenceError("A2A response mixes tool traces with an answer")
                traces = True
                continue
            texts.append(value)
            answer_started = answer_started or bool(value.strip())
    if not seen_response or not texts:
        if traces:
            raise PermanentInferenceError("A2A response carries only tool traces; no answer")
        raise PermanentInferenceError("A2A missing final text response")
    body = _without_blank_ends(texts)
    if _restates_its_parts(body):
        # The pinned gateway streams one text part per token and appends the assembled answer
        # as a last part: keeping both would report the answer twice, and the assembled part is
        # the answer exactly as served.
        body = body[-1:]
    # The parts of one artifact are consecutive segments of its text, not blocks of their own.
    # The gateway streams one part per token and strips it, so a boundary can fall inside a
    # word (``Jian`` + ``yu010``): a separator inserted here would be formatting the reply
    # never had, which is what turned a streamed answer into one fragment per line (#1512).
    # Concatenating keeps every character the gateway sent between the first and last segment
    # that carries text; only a space it removed itself at a boundary stays lost, and the
    # assembled part above carries the answer exactly when the gateway serves it.
    report = "".join(body)
    if not report.strip():
        raise PermanentInferenceError("A2A response carries no text")
    if len(report.encode("utf-8")) > MAX_REPORT_BYTES:
        raise PermanentInferenceError("A2A final report exceeds allowed byte size")
    return report


class JiuwenSwarmA2AHarness:
    """Parse A2A via an injected transport; never enable live transport by default.

    An ``EngineTrust`` is mandatory even for direct use outside ``ClearedHarness``.
    The remote execution environment is not proven read-only by this client: until
    a pinned gateway enforces disabled tools, callers must inject only fake transports.
    """

    def __init__(
        self,
        transport: A2ATransport,
        *,
        trust: EngineTrust,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        new_id: Callable[[], str] = lambda: uuid4().hex,
    ) -> None:
        self._transport = transport
        self._trust = trust
        self._clock = clock
        self._new_id = new_id

    @property
    def name(self) -> str:
        """Name kept in dispatch provenance."""
        return "jiuwenswarm-a2a"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        """Send one text-only A2A request after hard preflight; never retry a POST."""
        started = asyncio.get_running_loop().time()
        missing = self._trust.missing(envelope_labels(envelope))
        if missing:
            raise NotClearedError(
                f"{self.name} is not cleared for this dispatch; nothing was sent",
                engine=self.name,
                level=self._trust.level.value,
                missing=missing,
            )
        if envelope.budget.max_wall_seconds <= 0:
            raise _budget_refuse("A2A wall budget is exhausted")
        if envelope.deadline is not None and envelope.deadline <= self._clock():
            raise _budget_refuse("A2A dispatch deadline expired")
        if envelope.budget.max_tokens is not None or envelope.budget.max_cost_usd is not None:
            raise _budget_refuse("A2A cannot enforce remote hard token or cost budgets")
        if envelope.tool_scope:
            raise _refuse("A2A tool/effect delegation has not been authorized")
        if envelope.stop_conditions:
            # Passing stop instructions in text does not enforce them on a remote agent.
            raise _refuse("A2A cannot enforce remote stop conditions")
        data = {
            "goal": envelope.goal,
            "completion": list(envelope.completion_criteria),
            "context": [item.content for item in envelope.context],
        }
        try:
            text = json.dumps(data, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError, OverflowError, RecursionError) as exc:
            raise _refuse("A2A request contains invalid input data") from exc
        request_id = self._new_id()
        if not isinstance(request_id, str) or not request_id.isascii() or not request_id.isalnum():
            raise _refuse("A2A request identity must be ASCII alphanumeric")
        context_id = f"ppma-{request_id}"
        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "SendMessage",
            "params": {
                "message": {
                    "messageId": f"ppma-message-{request_id}",
                    "contextId": context_id,
                    "role": "ROLE_USER",
                    "parts": [{"text": text}],
                }
            },
        }
        try:
            request_bytes = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError, OverflowError, UnicodeError, RecursionError):
            raise _refuse("A2A request contains invalid UTF-8 or data") from None
        if len(request_bytes) > MAX_REQUEST_BYTES:
            raise _refuse("A2A request exceeds allowed byte size")
        remaining = envelope.budget.max_wall_seconds - (asyncio.get_running_loop().time() - started)
        if envelope.deadline is not None:
            remaining = min(remaining, (envelope.deadline - self._clock()).total_seconds())
        if remaining <= 0:
            raise _budget_refuse("A2A dispatch time expired before transport")
        try:
            response = await asyncio.wait_for(self._transport(payload), timeout=remaining)
        except PermanentInferenceError as exc:
            # An admission refusal proven to happen before the request left PPMA is not
            # ambiguous; every other failure, even one whose reply was lost, may have been
            # accepted already, so it is never classified as retry-safe.
            if exc.calls == 0:
                raise
            raise PermanentInferenceError(
                "A2A submission outcome ambiguous; reconcile remotely, never auto-resubmit"
            ) from None
        except Exception:
            # A dropped reply may mean the remote task was already accepted. Never
            # classify this as safe-to-retry or expose transport exception details.
            raise PermanentInferenceError(
                "A2A submission outcome ambiguous; reconcile remotely, never auto-resubmit"
            ) from None
        report = parse_final_response(response, request_id, context_id)
        return DispatchResult(
            dispatch_id=envelope.dispatch_id,
            outcome=DispatchOutcome.COMPLETED,
            report=report,
            evidence=(),
            artifacts=(),
            log="",
            proposed_delta=None,
            # Remote usage is unknown, not a free/zero-cost claim.
            usage=Usage(),
            provenance=ModelProvenance(
                adapter=self.name,
                model=None,
                at=self._clock(),
                request_id=request_id,
            ),
        )
