"""OpenAI-compatible chat-completions client (PPMA#79, shared facts §1).

One small client, standard library only (``urllib.request`` + ``json``), run off the event loop
with ``asyncio.to_thread``; ``OpenAIAgent`` (``agents.openai_compat``) answers every ``ask``
through it. The HTTP call is injectable (``post_json``) so tests never open sockets. Every
completion carries the response's model and id for provenance (invariant 9); the API key never
appears in an error. No vendor SDK is imported (invariant 5; AGENTS.md §8).
"""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from ppma.hyper_agent.ports import (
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

    @property
    def base_url(self) -> str:
        """The endpoint's base URL (where requests go; the trust level reads its host)."""
        return self._base_url

    async def complete(
        self,
        task: str,
        messages: list[dict[str, Any]],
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
