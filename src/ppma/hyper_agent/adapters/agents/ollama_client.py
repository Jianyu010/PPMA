"""Cancellable native Ollama chat behind the existing completion interface (ADR-0052).

One request, no policy retry, no proxy/redirect, no tools. Native final counters supply
generation tokens/s. The per-request context is sent only when this build actually knows it: a
window the runtime reports, or one the reviewed catalog sizes for this machine's memory. When
neither answers, ``num_ctx`` is omitted and the daemon runs on its own default, because a guess
sent as ``num_ctx`` is not a neutral number - it *is* the window the engine enforces, and a 4K
guess cuts a prompt the model would otherwise have read (#2113).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from ppma.hyper_agent.adapters.agents._hard_money import refuse_unverified_client_cost
from ppma.hyper_agent.adapters.agents.latency import note_inference
from ppma.hyper_agent.adapters.agents.llm_client import (
    MAX_RESPONSE_BYTES,
    Completion,
    LLMClient,
    LLMError,
    LLMTransientError,
)
from ppma.hyper_agent.adapters.agents.local_policy import LocalRoutingDisabled
from ppma.hyper_agent.adapters.harnesses.roster import parse_parameter_tier, record_detected_tier
from ppma.hyper_agent.adapters.local.catalog import CATALOG, MEMORY_HEADROOM
from ppma.hyper_agent.adapters.local.hardware import total_memory
from ppma.hyper_agent.adapters.local.peak import memory_requirement
from ppma.hyper_agent.adapters.local.performance import PerformanceObserver
from ppma.hyper_agent.adapters.local.slot import LocalInferenceSlot
from ppma.hyper_agent.ports import Usage
from ppma.hyper_agent.ports.types import EngineIdentity

logger = logging.getLogger(__name__)

MAX_EVENT_BYTES = 128 * 1024

RUNTIME_QUERY_SECONDS = 10.0
"""How long ``/api/show`` may take: a metadata read from the loopback daemon, never an inference."""


def local_context_window(model: str, memory_bytes: int | None = None) -> int | None:
    """The window the reviewed catalog sizes for this machine, or ``None`` when it cannot say.

    ``None`` replaces the old 4096 answer for the two cases that were not measurements at all
    (#2113): a model the shipped catalog does not list, and a platform that would not report its
    memory — every Windows box, until :func:`total_memory` read ``GlobalMemoryStatusEx``. Returning
    the smallest number instead made the caller send ``num_ctx: 4096`` to the engine, so the engine
    really ran at 4K and the router refused every background ask for want of an 8192-token room.

    A catalogued model on a machine whose memory is known keeps the reviewed answer unchanged,
    4096 included: there the number is not a stand-in for "unknown" but the smallest window the
    reviewed geometry allows, and changing it would change every POSIX install's behaviour for a
    reason this issue does not name. The runtime query in :meth:`OllamaClient._ask_runtime_window`
    answers the cases the table cannot.
    """
    if memory_bytes is None:
        memory_bytes = total_memory()
    candidate = next((c for c in CATALOG if c.model == model), None)
    if candidate is None or not memory_bytes:
        return None
    for window in (40960, 32768, 16384, 8192, 4096):
        if (
            window <= candidate.context_tokens
            and memory_requirement(candidate, context_tokens=window)
            <= memory_bytes * MEMORY_HEADROOM
        ):
            return window
    # Known model, known memory, nothing fits: the smallest reviewed window is still the answer, as
    # it was before #2113 - this branch is a judgement about a machine, not an unknown.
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
    """No physical send started before the existing attempt deadline.

    Not retryable (#2125): the ``LocalInferenceSlot`` was busy, so nothing was sent and trying again
    inside the same slice would queue behind the same send that held it. The router switches to the
    other engine instead, which is the only target that can answer now.
    """

    retryable = False


_UNRESOLVED = object()
"""``self._runtime_window`` before the daemon was asked: distinct from an unknown answer."""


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
        context_tokens: int | None = None,
        observer: PerformanceObserver | None = None,
        allowed: Callable[[], bool] = lambda: True,
        transport: httpx.AsyncBaseTransport | None = None,
        slot: LocalInferenceSlot | asyncio.Semaphore | None = None,
    ) -> None:
        super().__init__(base_url=base_url, model=model)
        self._url = _native_url(base_url)
        # What the catalog sized for this machine, or ``None`` when it could not (#2113). A window
        # the runtime reports is asked for lazily, once, and only when this is ``None``.
        self.context_tokens = context_tokens
        self._runtime_window: object = _UNRESOLVED
        self._logged_window = False
        self._observer, self._allowed, self._transport = observer, allowed, transport
        self._slot = slot if slot is not None else LocalInferenceSlot()

    async def _window(self) -> int | None:
        """The window to request, and the one-line record of which source produced it (#2113).

        Three sources, in the order this build can trust them: the reviewed catalog sized against
        real memory, the runtime's own ``/api/show`` report, and nothing. ``None`` is an answer -
        it means the caller must not send ``num_ctx`` at all, so the daemon keeps whatever window
        it was configured with instead of being squeezed into a guess.
        """
        if self.context_tokens is not None:
            self._log_window("catalog+memory", self.context_tokens)
            return self.context_tokens
        if self._runtime_window is _UNRESOLVED:
            self._runtime_window = await self._ask_runtime_window()
        window = self._runtime_window
        answer = window if isinstance(window, int) else None
        self._log_window("runtime" if answer is not None else "unknown", answer)
        return answer

    def _log_window(self, source: str, window: int | None) -> None:
        """Say once per binding which source produced the window, so a 4K engine is visible."""
        if self._logged_window:
            return
        self._logged_window = True
        if window is None:
            logger.info(
                "local window for model=%s: unknown (%s); num_ctx is omitted",
                self._model,
                source,
            )
        else:
            logger.info("local window for model=%s: %d tokens (%s)", self._model, window, source)

    async def _ask_runtime_window(self) -> int | None:
        """Ask the daemon for the model's own context length; ``None`` when it does not answer.

        ``/api/show`` reports the geometry the loaded model was built with, which is the only fact
        about a model the shipped catalog has never seen - an owner's own pull, a fine-tune, a new
        tag (#2113). Best effort: a daemon that is down, slow or answers something unexpected leaves
        the window unknown, and an unknown window costs nothing but the omission of ``num_ctx``.
        """
        url = self._url[: -len("/api/chat")] + "/api/show"
        try:
            async with httpx.AsyncClient(
                trust_env=False,
                follow_redirects=False,
                transport=self._transport,
                timeout=RUNTIME_QUERY_SECONDS,
            ) as client:
                response = await client.post(url, json={"model": self._model})
            if response.status_code != 200:
                return None
            document = response.json()
        except (httpx.HTTPError, ValueError, RecursionError):
            return None
        if isinstance(document, Mapping):
            details = document.get("details")
            if isinstance(details, Mapping):
                tier = parse_parameter_tier(details.get("parameter_size"))
                if tier is not None:
                    record_detected_tier(EngineIdentity(provider="ollama", model=self._model), tier)
        info = document.get("model_info") if isinstance(document, Mapping) else None
        if not isinstance(info, Mapping):
            return None
        for key, value in info.items():
            # Ollama names it after the architecture (``llama.context_length`` and the like), so
            # the suffix is the stable part.
            if (
                isinstance(key, str)
                and key.endswith(".context_length")
                and type(value) is int
                and value > 0
            ):
                return value
        return None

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
        options: dict[str, Any] = {"temperature": temperature}
        window = await self._window()
        if window is not None:
            # Only a window this build knows is sent: an unknown one is not 4096, and sending a
            # guess would impose it on the engine (#2113).
            options["num_ctx"] = window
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
        loop = asyncio.get_running_loop()
        inference_started: float | None = None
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
                # The span starts here, after the slot was acquired (#2116): the time this send
                # spent queued behind another is not a property of the engine, so the router's
                # latency forecast must not be charged for it. ``note_inference`` is a no-op
                # outside a span scope, which is every call the router does not time.
                inference_started = loop.time()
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
            if inference_started is not None:
                note_inference(loop.time() - inference_started)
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
