"""OpenAI-compatible chat-completions client (PPMA#79, shared facts §1).

One small client, standard library only (``urllib.request`` + ``json``), run off the event loop
with ``asyncio.to_thread``; ``OpenAIAgent`` (``agents.openai_compat``) answers every ``ask``
through it. The HTTP call is injectable (``post_json``) so tests never open sockets. Every
completion carries the response's model and id for provenance (invariant 9); the API key never
appears in an error. No vendor SDK is imported (invariant 5; AGENTS.md §8).

An ask's output budget (#688) travels as the optional ``max_tokens`` and ``reasoning_effort``
fields. Not every endpoint takes them (OpenAI's reasoning models want ``max_completion_tokens``;
other models reject ``reasoning_effort``): an HTTP 400 to a request that carried them is sent
once more without them, and when that succeeds the client stops sending them.
A money-capped request is always refused before either POST: neither this endpoint
nor the fallback proves an enforceable physical-call dollar ceiling (#157 B3).
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from ppma.common.profiling import UsageStatus
from ppma.hyper_agent.adapters.agents._hard_money import refuse_unverified_client_cost
from ppma.hyper_agent.ports import (
    TransientInferenceError,
    Usage,
)

logger = logging.getLogger(__name__)

PostJson = Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]]
"""Injected transport: one POST returning the decoded JSON object (no vendor SDK)."""


MAX_RESPONSE_BYTES = 8 * 1024 * 1024
"""Maximum accepted bytes for one HTTP chat-completions response (8 MiB)."""


class LLMError(Exception):
    """A chat-completions call failed; the message carries the task and status, never the key."""

    calls: int = 1  # One physical POST unless the HTTP 400 compatibility path sent more.


class LLMTransientError(LLMError, TransientInferenceError):
    """A chat-completions transport failure worth retrying: timeout, connection error, 429/5xx.

    It is both an ``LLMError`` (the adapter's own failure type) and a ``TransientInferenceError``
    (the port vocabulary), so HyperAgent's call policy retries it (ADR-0028 §6, #157).
    """


@dataclass(frozen=True, slots=True)
class ProviderUsage:
    """One real POST's usage exactly as the provider reported it (#1530 §8.2).

    A field the provider did not report is ``None``. The ``Usage`` dataclass defaults to 0 so old
    counters keep working, so an observer that read that default could not tell "reported zero"
    from "reported nothing"; this object is built from the raw response block instead, before any
    default is applied. It carries no prompt, answer, attachment or error text.
    """

    input_tokens: int | None
    output_tokens: int | None
    cache_read_tokens: int | None
    cache_write_tokens: int | None
    status: UsageStatus
    model_label: str | None = None
    engine_kind: str = "openai"


UsageObserver = Callable[[ProviderUsage], None]
"""Where a host records one real call's atom; the client only hands it bounded numbers."""


@dataclass(frozen=True, slots=True)
class Completion:
    """One chat-completions answer: text plus the model, id and usage for provenance."""

    text: str
    model: str | None
    request_id: str | None
    usage: Usage
    truncated: bool = False
    """The endpoint stopped at the output limit (``finish_reason: length``): the text is cut."""

    calls: int = 1
    """Number of physical HTTP requests, including an HTTP 400 compatibility retry."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Fail closed: a completion request must never forward bearer keys or bodies by redirect.

    The base handler parses ``Location`` before ``redirect_request`` is consulted, so a malformed
    ``Location`` (``http://[::1``) raises ``ValueError`` and leaks the response before any refusal.
    Refuse in the error handlers instead: no URL is parsed, and the raised ``HTTPError`` carries
    the response that ``post_json`` closes.
    """

    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None

    def http_error_302(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str | None = None,
    ) -> None:
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)

    http_error_301 = http_error_302
    http_error_303 = http_error_302
    http_error_307 = http_error_302
    http_error_308 = http_error_302


def post_json(
    url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
) -> dict[str, Any]:
    """Default transport: a single stdlib POST returning the decoded JSON object."""
    return _post(url, headers, body, timeout, direct=False)


def post_json_direct(
    url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
) -> dict[str, Any]:
    """The same single POST, never through a proxy: for a loopback engine (#773 §12).

    A local model on ``127.0.0.1`` is not reachable through an HTTP proxy, and honoring
    ``HTTP_PROXY``/``HTTPS_PROXY``/``ALL_PROXY`` would hand the owner's prompts to that proxy.
    Redirects are refused exactly as on the default transport.
    """
    return _post(url, headers, body, timeout, direct=True)


def _post(
    url: str,
    headers: dict[str, str],
    body: dict[str, Any],
    timeout: float,
    *,
    direct: bool,
) -> dict[str, Any]:
    """One stdlib POST; ``direct`` drops every proxy handler instead of reading the environment."""
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    # urllib's default 301/302/303 handler forwards Authorization to the Location host.
    # Even same-origin redirects are rejected to keep one POST bound to one endpoint (#1062).
    handlers: list[Any] = [_NoRedirect()]
    if direct:
        # An empty map beats ``no_proxy``: no environment variable can re-enable a proxy here.
        handlers.append(urllib.request.ProxyHandler({}))
    try:
        response = urllib.request.build_opener(*handlers).open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        # A refused 3xx, like any error response, carries an open socket: release it here so a
        # redirecting endpoint cannot leak one handle per attempt through the exception chain.
        exc.close()
        raise
    with response:
        # Count actual bytes rather than trusting Content-Length (which may be absent or false).
        # Bounded reads include a one-byte overflow probe at exactly the limit.
        chunks: list[bytes] = []
        remaining = MAX_RESPONSE_BYTES
        while remaining:
            chunk = response.read(min(64 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        if remaining == 0 and response.read(1):
            raise LLMError("chat-completions response exceeds 8 MiB limit")
        try:
            decoded = json.loads(b"".join(chunks).decode("utf-8"))
        except (ValueError, RecursionError):
            raise LLMError("chat-completions response contains invalid JSON or UTF-8") from None
    if not isinstance(decoded, dict):
        raise LLMError("chat-completions response is not a JSON object")
    return decoded


def _retry_after(exc: urllib.error.HTTPError) -> float | None:
    """The delay in seconds a ``Retry-After`` header names; ``None`` if absent or not a number.

    The HTTP-date form is ignored: the call policy's own backoff applies then.
    """
    headers = exc.headers
    raw = headers.get("Retry-After") if headers is not None else None
    if raw is None:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


class LLMClient:
    """A minimal OpenAI-compatible ``/chat/completions`` client: one POST per call, no retry.

    HTTP 429/5xx, timeouts and connection errors raise ``LLMTransientError``; the call policy
    (``agents.call_policy``) decides whether to try again, the client never does (ADR-0028 §6).
    Every other failure (other HTTP 4xx, malformed JSON, an empty answer) raises a plain
    ``LLMError``, which is permanent. The API key is only sent when configured and never appears
    in an error message.
    """

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | None = None,
        timeout: float = 120.0,
        post: PostJson = post_json,
        on_usage: UsageObserver | None = None,
    ) -> None:
        self._on_usage = on_usage
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._api_key = api_key
        self._timeout = timeout
        self._post = post
        self._budget_fields = True
        """Whether this endpoint takes ``max_tokens`` / ``reasoning_effort`` (see the module)."""

    @property
    def adapter_name(self) -> str:
        return "openai"

    @property
    def timeout(self) -> float:
        """The transport timeout a call that names none uses."""
        return self._timeout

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
        """One JSON-mode-aware chat completion: one POST, or two when the endpoint rejects the
        budget fields (module docstring).

        A transport failure (timeout, connection error, HTTP 429 or 5xx) raises
        ``LLMTransientError``; any other failure raises ``LLMError``.
        """
        # Direct-client callers are guarded too, before the first POST and any
        # HTTP 400 fallback that would drop output budget fields.
        refuse_unverified_client_cost(max_cost_usd)
        body: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "temperature": temperature,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        if enable_thinking is not None:
            # Qwen-compatible endpoints accept this; unsupported endpoints refuse explicitly.
            # It survives a 400 compatibility resend of effort/max_tokens, never silently on.
            body["enable_thinking"] = enable_thinking
        budget: dict[str, Any] = {}
        if max_tokens is not None:
            budget["max_tokens"] = max_tokens
        if reasoning_effort is not None:
            budget["reasoning_effort"] = reasoning_effort
        if budget and self._budget_fields:
            try:
                return await self._send(task, {**body, **budget}, timeout)
            except LLMError as exc:
                cause = exc.__cause__
                if not isinstance(cause, urllib.error.HTTPError) or cause.code != 400:
                    raise
                first_calls = exc.calls
            # The compatibility resend is another physical POST, not a policy retry.
            try:
                completion = await self._send(task, body, timeout)
            except LLMError as exc:
                exc.calls += first_calls
                raise
            self._budget_fields = False
            return replace(completion, calls=completion.calls + first_calls)
        return await self._send(task, body, timeout)

    async def _send(self, task: str, body: dict[str, Any], timeout: float | None) -> Completion:
        url = f"{self._base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        effective_timeout = timeout if timeout is not None else self._timeout
        try:
            payload = await asyncio.to_thread(self._post, url, headers, body, effective_timeout)
        except urllib.error.HTTPError as exc:
            # The POST reached the endpoint: it is a call, even though it bought no answer.
            self._observe_failure()
            transient = exc.code == 429 or 500 <= exc.code < 600
            error_type = LLMTransientError if transient else LLMError
            error = error_type(f"chat-completions task={task} failed with HTTP {exc.code}")
            if isinstance(error, LLMTransientError):
                error.retry_after = _retry_after(exc)
            raise error from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            self._observe_failure()
            raise LLMTransientError(
                f"chat-completions task={task} failed: {type(exc).__name__}"
            ) from exc
        except asyncio.CancelledError:
            # Cancelling the await does not cancel the worker thread: the request may well have
            # left, so its call is counted as unknown instead of disappearing (#1530 §8.2).
            self._observe_failure()
            raise
        except LLMError:
            # The transport raises this only after the POST went out and the body came back
            # unusable — invalid JSON/UTF-8, over the 8 MiB cap, or not an object. The call was
            # made and cost what it cost, so it is one unknown atom, not a missing one (#1530 F27).
            self._observe_failure()
            raise
        return self._parse(payload)

    def _observe(self, usage: ProviderUsage) -> None:
        """Hand one atom to the host; a broken observer never fails the answer."""
        if self._on_usage is None:
            return
        try:
            self._on_usage(usage)
        except Exception:
            logger.exception("usage observer failed")

    def _observe_failure(self) -> None:
        """One unknown atom for a POST that left the process without a usable answer.

        The transport owns the atoms while collection is on, so a failure recorded nowhere would
        vanish from the profile: the call spent tokens nobody can see. Nothing is guessed here —
        the atom counts the one call and reports no numbers, which is all that is known.
        """
        self._observe(
            ProviderUsage(
                input_tokens=None,
                output_tokens=None,
                cache_read_tokens=None,
                cache_write_tokens=None,
                status=UsageStatus.UNKNOWN,
                model_label=self._model,
            )
        )

    def _parse(self, payload: dict[str, Any]) -> Completion:
        raw_usage = payload.get("usage")
        usage = raw_usage if isinstance(raw_usage, dict) else {}
        model = payload.get("model")
        request_id = payload.get("id")
        model_label = model if isinstance(model, str) else None
        # One real POST, one atom: this is the only place where the provider's own block is
        # still intact (#1530 §8.2). Recorded before the answer is validated, because a response
        # that arrives with unusable text still spent the tokens it reports.
        self._observe(_provider_usage(usage, model_label))
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMError("chat-completions response has no choices")
        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        truncated = isinstance(first, dict) and first.get("finish_reason") == "length"
        if content is None and truncated:
            content = ""  # a reasoning model that spent the whole cap thinking: re-asked shorter
        if not isinstance(content, str):
            raise LLMError("chat-completions response has no text content")
        return Completion(
            truncated=truncated,
            text=content,
            model=model_label,
            request_id=request_id if isinstance(request_id, str) else None,
            usage=Usage(
                input_tokens=_count(usage.get("prompt_tokens")),
                output_tokens=_count(usage.get("completion_tokens")),
                cache_read_tokens=_cache_read(usage),
            ),
        )


def _provider_usage(usage: dict[str, Any], model: str | None) -> ProviderUsage:
    """The provider's own numbers, with ``None`` for a field it did not report."""
    prompt = _optional_count(usage.get("prompt_tokens"))
    completion = _optional_count(usage.get("completion_tokens"))
    if prompt is not None and completion is not None:
        status = UsageStatus.REPORTED
    elif prompt is not None or completion is not None:
        status = UsageStatus.PARTIAL
    else:
        status = UsageStatus.UNKNOWN
    return ProviderUsage(
        input_tokens=prompt,
        output_tokens=completion,
        cache_read_tokens=_cache_read(usage),
        # No provider speaking this API reports a cache *write*: DeepSeek's
        # ``prompt_cache_miss_tokens`` is the uncached remainder of ``prompt_tokens`` — the
        # complement of a hit, not a write — so mapping it here would invent spend. A future
        # write field is read when one exists, never guessed.
        cache_write_tokens=None,
        status=status,
        model_label=model,
    )


def _optional_count(value: Any) -> int | None:
    """A reported count, or ``None`` when the field is absent or malformed (never a zero)."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


def _cache_read(usage: dict[str, Any]) -> int | None:
    """The part of ``prompt_tokens`` read from the provider's prompt cache, if reported (#776).

    OpenAI reports ``prompt_tokens_details.cached_tokens``; DeepSeek's own field is
    ``prompt_cache_hit_tokens``. Chat completions report no cache writes.
    """
    details = usage.get("prompt_tokens_details")
    candidates = (
        details.get("cached_tokens") if isinstance(details, dict) else None,
        usage.get("prompt_cache_hit_tokens"),
    )
    # The first well-formed count; a malformed one is unknown, not a trusted zero.
    for cached in candidates:
        if isinstance(cached, int) and not isinstance(cached, bool) and cached >= 0:
            return cached
    return None


def _count(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0
