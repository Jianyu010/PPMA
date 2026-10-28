"""Cancellable native Ollama chat behind the existing completion interface (ADR-0050).

One request, no policy retry, no proxy/redirect, no tools. Native final counters supply
generation tokens/s and explicit per-request context avoids an external daemon's 4K default.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from ppma.hyper_agent.adapters.agents._hard_money import refuse_unverified_client_cost
from ppma.hyper_agent.adapters.agents.llm_client import (
    MAX_RESPONSE_BYTES,
    Completion,
    LLMClient,
    LLMError,
    LLMTransientError,
)
from ppma.hyper_agent.adapters.agents.local_policy import LocalRoutingDisabled
from ppma.hyper_agent.adapters.local.catalog import CATALOG, MEMORY_HEADROOM
from ppma.hyper_agent.adapters.local.peak import memory_requirement
from ppma.hyper_agent.adapters.local.performance import PerformanceObserver
from ppma.hyper_agent.adapters.local.slot import LocalInferenceSlot
from ppma.hyper_agent.ports import Usage

MAX_EVENT_BYTES = 128 * 1024


def local_context_window(model: str, memory_bytes: int | None = None) -> int:
    """A requested window fitting reviewed geometry, not a claimed measurement of usable room."""
    if memory_bytes is None:
        try:
            memory_bytes = int(os.sysconf("SC_PHYS_PAGES")) * int(os.sysconf("SC_PAGE_SIZE"))
        except (OSError, ValueError, AttributeError):
            memory_bytes = 0
    candidate = next((c for c in CATALOG if c.model == model), None)
    if candidate is None or not memory_bytes:
        return 4096
    for window in (40960, 32768, 16384, 8192, 4096):
        if (
            window <= candidate.context_tokens
            and memory_requirement(candidate, context_tokens=window)
            <= memory_bytes * MEMORY_HEADROOM
        ):
            return window
    return 4096


def _native_url(base_url: str) -> str:
    url = urlsplit(base_url)
    if (
        url.scheme != "http"
        or url.hostname not in {"127.0.0.1", "localhost", "::1"}
        or url.username
        or url.password
        or url.query
        or url.fragment
    ):
        raise ValueError("native Ollama requires a loopback HTTP endpoint")
    prefix = url.path.rstrip("/")
    if prefix.endswith("/v1"):
        prefix = prefix[:-3]
    return urlunsplit((url.scheme, url.netloc, prefix + "/api/chat", "", ""))


def _messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    for message in messages:
        content = message.get("content")
        if isinstance(content, str):
            result.append({"role": message["role"], "content": content})
            continue
        if not isinstance(content, list):
            raise LLMError("local message content is unsupported")
        text, images = [], []
        for part in content:
            if part.get("type") == "text":
                text.append(part["text"])
            elif part.get("type") == "image_url":
                value = part.get("image_url", {}).get("url", "")
                if (
                    not isinstance(value, str)
                    or ";base64," not in value
                    or not value.startswith("data:image/")
                ):
                    raise LLMError("local images must be inline image bytes")
                images.append(value.split(";base64,", 1)[1])
            else:
                raise LLMError("local message attachment is unsupported")
        row = {"role": message["role"], "content": "\n".join(text)}
        if images:
            row["images"] = images
        result.append(row)
    return result


class LocalTimeoutError(LLMTransientError, TimeoutError):
    """A native timeout remains recognizable to routing statistics."""


class LocalQueueTimeoutError(LocalTimeoutError):
    """No physical send started before the existing attempt deadline."""


class OllamaClient(LLMClient):
    """Use OpenAIAgent's formatting/shape checks with native cancellable transport."""

    @property
    def adapter_name(self) -> str:
        return "ollama"

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        context_tokens: int,
        observer: PerformanceObserver | None = None,
        allowed: Callable[[], bool] = lambda: True,
        transport: httpx.AsyncBaseTransport | None = None,
        slot: LocalInferenceSlot | asyncio.Semaphore | None = None,
    ) -> None:
        super().__init__(base_url=base_url, model=model)
        self._url = _native_url(base_url)
        self.context_tokens = context_tokens
        self._observer, self._allowed, self._transport = observer, allowed, transport
        self._slot = slot if slot is not None else LocalInferenceSlot()

    async def complete(
        self,
        task: str,
        messages: list[dict[str, Any]],
        *,
        json_mode: bool,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        enable_thinking: bool | None = None,
        temperature: float = 0.0,
        timeout: float | None = None,
        max_cost_usd: float | None = None,
    ) -> Completion:
        # A direct client call, like ``LLMClient.complete``: there is no ``AskRequest`` here,
        # so no admission holds the cap and the client-level guard is the honest one (#157).
        refuse_unverified_client_cost(max_cost_usd)
        seconds = timeout if timeout is not None else self.timeout
        options: dict[str, Any] = {"temperature": temperature, "num_ctx": self.context_tokens}
        if max_tokens is not None:
            options["num_predict"] = max_tokens
        body: dict[str, Any] = {
            "model": self._model,
            "messages": _messages(messages),
            "stream": True,
            "options": options,
        }
        if json_mode:
            body["format"] = "json"
        if enable_thinking is not None:
            # Ollama spells this switch ``think``: it is the same feature on this engine, so an
            # explicit choice wins over the graded heuristic below, and a model without thinking
            # refuses at the server instead of answering as if it had thought.
            body["think"] = enable_thinking
        elif reasoning_effort in {"low", "medium", "high", "xhigh"} and self._model.startswith(
            "qwen3:"
        ):
            # Qwen3's native switch is Boolean, not the API's graded effort. In particular,
            # "medium" must not accidentally become its full default thinking mode.
            body["think"] = reasoning_effort in {"high", "xhigh"}
        final: dict[str, Any] | None = None
        observed = False
        sent = False
        try:
            position = (
                self._slot.use(task) if isinstance(self._slot, LocalInferenceSlot) else self._slot
            )
            async with asyncio.timeout(seconds), position:
                if not self._allowed():
                    raise LocalRoutingDisabled("local inference is disabled by the owner's mode")
                if self._observer is not None:
                    self._observer.start()
                    observed = True
                sent = True
                final, content = await self._chat(body, seconds)
        except (TimeoutError, httpx.TimeoutException) as exc:
            kind = LocalTimeoutError if sent else LocalQueueTimeoutError
            timeout_error = kind(f"local chat task={task} timed out: {type(exc).__name__}")
            timeout_error.calls = 1 if sent else 0
            raise timeout_error from None
        except (httpx.TransportError, OSError) as exc:
            error = LLMTransientError(f"local chat task={task} failed: {type(exc).__name__}")
            error.calls = 1 if sent else 0
            raise error from None
        finally:
            if observed and self._observer is not None:
                self._observer.finish(final)
        model = final.get("model")
        return Completion(
            text=content,
            model=model if isinstance(model, str) else self._model,
            request_id=None,
            truncated=final.get("done_reason") == "length",
            usage=Usage(
                input_tokens=_count(final.get("prompt_eval_count")),
                output_tokens=_count(final.get("eval_count")),
                cache_read_tokens=_optional_count(final.get("prompt_eval_cached_count")),
            ),
        )

    async def _chat(self, body: dict[str, Any], seconds: float) -> tuple[dict[str, Any], str]:
        parts: list[str] = []
        final = None
        received = 0
        buffer = b""
        async with (
            httpx.AsyncClient(
                trust_env=False,
                follow_redirects=False,
                transport=self._transport,
                timeout=seconds,
            ) as client,
            client.stream("POST", self._url, json=body) as response,
        ):
            if response.status_code != 200:
                kind = (
                    LLMTransientError
                    if response.status_code == 429 or response.status_code >= 500
                    else LLMError
                )
                raise kind(f"local chat failed with HTTP {response.status_code}")
            async for chunk in response.aiter_bytes():
                received += len(chunk)
                if received > MAX_RESPONSE_BYTES:
                    raise LLMError("local response exceeds the byte limit")
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    event = _event(line)
                    if event is not None:
                        _content(event, parts)
                        if event.get("done") is True:
                            return event, "".join(parts)
                if len(buffer) > MAX_EVENT_BYTES:
                    raise LLMError("local response event exceeds the byte limit")
            if buffer.strip():
                event = _event(buffer)
                if event is not None:
                    _content(event, parts)
                    if event.get("done") is True:
                        final = event
        if final is None:
            raise LLMTransientError("local response ended before completion")
        return final, "".join(parts)


def _event(line: bytes) -> dict[str, Any] | None:
    if not line.strip():
        return None
    if len(line) > MAX_EVENT_BYTES:
        raise LLMError("local response event exceeds the byte limit")
    try:
        value = json.loads(line)
    except (ValueError, RecursionError):
        raise LLMError("local response contains invalid JSON") from None
    if not isinstance(value, dict):
        raise LLMError("local response event is not an object")
    if "error" in value:
        raise LLMError("local runtime reported an inference error")
    return value


def _content(event: dict[str, Any], parts: list[str]) -> None:
    message = event.get("message")
    if isinstance(message, dict):
        text = message.get("content")
        if isinstance(text, str):
            parts.append(text)
        if message.get("tool_calls"):
            raise LLMError("local tool execution is unsupported")


def _optional_count(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _count(value: Any) -> int:
    return _optional_count(value) or 0
