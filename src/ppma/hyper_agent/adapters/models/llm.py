"""OpenAI-compatible chat-completions adapter at the south ports (PPMA#79, shared facts §1).

One small client answers every model question PPMA asks through the standard library only
(``urllib.request`` + ``json``), run off the event loop with ``asyncio.to_thread``.
``LLMInference`` implements ``decide``, ``extract`` and ``generate``; ``LLMHarness`` (in
``harnesses.llm``) implements the bounded dispatch port. The HTTP call is injectable
(``post_json``) so tests never open sockets.

The model is a proposal engine: its ``decide`` output is always ``calibrated=False`` and the
Epistemic Core's calibration layer owns the emitted probability (invariant 10). Every result
carries provenance (adapter ``llm``, the response's model and id, the injected clock) (invariant 9).
No vendor SDK is imported (invariant 5; AGENTS.md §8).
"""

from __future__ import annotations

import asyncio
import json
import math
import urllib.error
import urllib.request
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ValidationError

from ppma.hyper_agent.adapters.models._llm_prompts import TASK_FRAMING, framing_for
from ppma.hyper_agent.ports import (
    DecideRequest,
    Decision,
    Extraction,
    GenerateRequest,
    Generation,
    ModelProvenance,
    TransientInferenceError,
    Usage,
)

PostJson = Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]]
"""Injected transport: one POST returning the decoded JSON object (no vendor SDK)."""


class LLMError(Exception):
    """A chat-completions call failed; the message carries the task and status, never the key."""


class LLMTransientError(LLMError, TransientInferenceError):
    """A chat-completions transport failure a lane may retry: timeout, connection error, 429/5xx.

    It is both an ``LLMError`` (the adapter's own failure type) and a ``TransientInferenceError``
    (the gateway vocabulary), so the Runtime lane retries it with backoff (PPMA#109/#200).
    """


@dataclass(frozen=True, slots=True)
class Completion:
    """One chat-completions answer: text plus the model, id and usage for provenance."""

    text: str
    model: str | None
    request_id: str | None
    usage: Usage


def post_json(
    url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
) -> dict[str, Any]:
    """Default transport: a single stdlib POST returning the decoded JSON object."""
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        decoded = json.loads(response.read().decode("utf-8"))
    if not isinstance(decoded, dict):
        raise LLMError("chat-completions response is not a JSON object")
    return decoded


class LLMClient:
    """A minimal OpenAI-compatible ``/chat/completions`` client with one retry.

    Retries once after ``retry_delay`` seconds on HTTP 429/5xx, timeouts and connection errors,
    then raises ``LLMTransientError`` so a lane can retry it. Every other failure (other HTTP 4xx,
    malformed JSON, an empty answer) raises a plain ``LLMError``, which is permanent. The API key
    is only sent when configured and never appears in an error message.
    """

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | None = None,
        timeout: float = 120.0,
        post: PostJson = post_json,
        retry_delay: float = 2.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._api_key = api_key
        self._timeout = timeout
        self._post = post
        self._retry_delay = retry_delay
        self._sleep = sleep

    async def complete(
        self,
        task: str,
        messages: list[dict[str, str]],
        *,
        json_mode: bool,
        max_tokens: int | None = None,
        temperature: float = 0.0,
        timeout: float | None = None,
    ) -> Completion:
        """One JSON-mode-aware chat completion, retried once on a transient failure.

        A transport failure (timeout, connection error, HTTP 429 or 5xx) that survives the retry
        raises ``LLMTransientError``; any other failure raises ``LLMError``.
        """
        url = f"{self._base_url}/chat/completions"
        body: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        effective_timeout = timeout if timeout is not None else self._timeout
        for attempt in (0, 1):
            try:
                payload = await asyncio.to_thread(self._post, url, headers, body, effective_timeout)
            except urllib.error.HTTPError as exc:
                transient = exc.code == 429 or 500 <= exc.code < 600
                if attempt == 0 and transient:
                    await self._delay()
                    continue
                error_type = LLMTransientError if transient else LLMError
                raise error_type(
                    f"chat-completions task={task} failed with HTTP {exc.code}"
                ) from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt == 0:
                    await self._delay()
                    continue
                raise LLMTransientError(
                    f"chat-completions task={task} failed: {type(exc).__name__}"
                ) from exc
            return self._parse(payload)
        raise LLMTransientError(f"chat-completions task={task} failed after retry")

    async def _delay(self) -> None:
        if self._retry_delay > 0:
            await self._sleep(self._retry_delay)

    def _parse(self, payload: dict[str, Any]) -> Completion:
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMError("chat-completions response has no choices")
        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise LLMError("chat-completions response has no text content")
        raw_usage = payload.get("usage")
        usage = raw_usage if isinstance(raw_usage, dict) else {}
        model = payload.get("model")
        request_id = payload.get("id")
        return Completion(
            text=content,
            model=model if isinstance(model, str) else None,
            request_id=request_id if isinstance(request_id, str) else None,
            usage=Usage(
                input_tokens=_count(usage.get("prompt_tokens")),
                output_tokens=_count(usage.get("completion_tokens")),
            ),
        )


def _count(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


class LLMInference:
    """``Decider``, ``Extractor`` and ``Generator`` over one OpenAI-compatible model."""

    def __init__(self, client: LLMClient, *, clock: Callable[[], datetime]) -> None:
        self._client = client
        self._clock = clock

    def _provenance(self, completion: Completion) -> ModelProvenance:
        return ModelProvenance(
            adapter="llm",
            model=completion.model,
            at=self._clock(),
            request_id=completion.request_id,
        )

    async def extract[T: BaseModel](
        self, content: str, schema: type[T], *, task: str
    ) -> Extraction[T]:
        """Extract ``schema`` from ``content``; a schema-invalid answer is retried once."""
        system = (
            f"{framing_for(task)}\n\nJSON schema:\n"
            f"{json.dumps(schema.model_json_schema(), sort_keys=True)}"
        )
        messages: list[dict[str, str]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": content},
        ]
        completion = await self._client.complete(task, messages, json_mode=True)
        try:
            value = schema.model_validate_json(completion.text)
        except ValidationError as exc:
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"Your previous answer was invalid: {exc}\n"
                        "Reply again with only valid JSON matching the schema."
                    ),
                }
            )
            completion = await self._client.complete(task, messages, json_mode=True)
            try:
                value = schema.model_validate_json(completion.text)
            except ValidationError as retry_exc:
                raise LLMError(
                    f"extract task={task} returned invalid JSON: {retry_exc}"
                ) from retry_exc
        return Extraction(
            value=value,
            confidence=None,
            calibrated=False,
            provenance=self._provenance(completion),
        )

    async def decide(self, request: DecideRequest) -> Decision:
        """Choose one of ``request.options``; a near-miss answer is matched, then uncalibrated.

        An answer that differs from an option only in surrounding whitespace, quotes/backticks or
        case is mapped onto that option (and its probability keys the same way); anything else is
        retried once, then ``LLMError``. Probabilities are normalised, always uncalibrated.
        """
        options = list(request.options)
        system = (
            f"{framing_for(request.task)}\n\n"
            'Reply with JSON {"value": <one of the options>, '
            '"probabilities": {<option>: <number>}}.'
        )
        messages: list[dict[str, str]] = [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "question": request.question,
                        "options": options,
                        "state": request.state,
                    },
                    sort_keys=True,
                ),
            },
        ]
        completion = await self._client.complete(request.task, messages, json_mode=True)
        parsed = self._choice(completion.text, options)
        if parsed is None:
            messages.append(
                {
                    "role": "user",
                    "content": f"Your answer must be JSON choosing one of {options}. Reply again.",
                }
            )
            completion = await self._client.complete(request.task, messages, json_mode=True)
            parsed = self._choice(completion.text, options)
            if parsed is None:
                raise LLMError(f"decide task={request.task} did not choose one of the options")
        value, raw = parsed
        return Decision(
            value=value,
            probabilities=self._normalise(value, raw, options),
            calibrated=False,
            provenance=self._provenance(completion),
        )

    @staticmethod
    def _choice(text: str, options: list[str]) -> tuple[str, dict[str, Any]] | None:
        try:
            data = json.loads(text)
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        value = data.get("value")
        if not isinstance(value, str):
            return None
        chosen = _match_option(value, options)
        if chosen is None:
            return None
        raw = data.get("probabilities")
        return chosen, raw if isinstance(raw, dict) else {}

    @staticmethod
    def _normalise(value: str, raw: dict[str, Any], options: list[str]) -> dict[str, float]:
        probabilities: dict[str, float] = dict.fromkeys(options, 0.0)
        for key, number in raw.items():
            option = _match_option(key, options)
            if option is not None:
                probabilities[option] += _probability(number)
        total = sum(probabilities.values())
        if total <= 0:
            probabilities = dict.fromkeys(options, 0.0)
            probabilities[value] = 1.0
            return probabilities
        return {option: number / total for option, number in probabilities.items()}

    async def generate(self, request: GenerateRequest) -> Generation:
        """Generate text, prepending the task framing when the task is known."""
        messages: list[dict[str, str]] = []
        framing = TASK_FRAMING.get(request.task)
        if framing is not None:
            messages.append({"role": "system", "content": framing})
        messages.extend(
            {"role": message.role, "content": message.content} for message in request.messages
        )
        completion = await self._client.complete(
            request.task,
            messages,
            json_mode=False,
            max_tokens=request.max_tokens,
            temperature=request.temperature if request.temperature is not None else 0.0,
        )
        return Generation(
            text=completion.text,
            usage=completion.usage,
            provenance=self._provenance(completion),
        )

    async def stream(self, request: GenerateRequest) -> AsyncIterator[str]:
        """Yield the whole generated text once (the endpoint is not streamed here)."""
        yield (await self.generate(request)).text


def _match_option(value: str, options: list[str]) -> str | None:
    """Map a model answer onto an option, ignoring whitespace, surrounding quotes and case.

    Returns the matching option only when the normalised answer matches exactly one option, so an
    ambiguous answer (two options differing only by case) is still rejected.
    """
    candidate = value.strip()
    while len(candidate) >= 2 and candidate[0] == candidate[-1] and candidate[0] in "\"'`":
        candidate = candidate[1:-1].strip()
    matches = [option for option in options if option.lower() == candidate.lower()]
    return matches[0] if len(matches) == 1 else None


def _probability(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(number) or number < 0:
        return 0.0
    return number
