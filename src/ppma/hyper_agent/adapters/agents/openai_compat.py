"""``OpenAIAgent``: the ``ask`` port over the existing OpenAI-compatible ``LLMClient``.

One chat completion per ask: the instructions as the system message, each history message as its
own message in order, and the rendered body (context sections, attachments, tools, question,
shape) as the last user message; JSON mode for a
``JsonShape``. A shape failure is re-asked once with the previous answer and the prompts doc §9
text appended to the conversation (spec §15). ``LLMTransientError`` passes through (it is a
``TransientInferenceError``); every other ``LLMError`` is permanent. Attachments are resolved
first (``_media.resolve_attachments``: a ``data:`` URI becomes inline bytes, so a text one is
shown inline). An inline picture of a type endpoints accept (``IMAGE_TYPES``), within
``IMAGE_BUDGET`` bytes per ask, is sent as an ``image_url`` part (a base64 ``data:`` URL) after
the text, which then carries the generic picture instruction (#370). PDF attachments are not
supported by this adapter and fail before network egress, including when mixed with an image;
other unsupported binaries are described, never sent.
``ModelProvenance.opened`` stays ``None``: a chat model sees what it is sent, and nothing reports
what it looked at. Stdlib only (invariant 5).
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ppma.common.profiling import NO_PROFILING, Component, ProfilingWiring
from ppma.hyper_agent.adapters.agents._hard_money import refuse_unverified_hard_cost
from ppma.hyper_agent.adapters.agents._media import FileResolver, resolve_attachments
from ppma.hyper_agent.adapters.agents._render import (
    RawAnswer,
    ReAsk,
    answer_with_reask,
    is_picture,
    is_text_attachment,
    render_body,
)
from ppma.hyper_agent.adapters.agents.llm_client import (
    Completion,
    LLMClient,
    LLMError,
    LLMTransientError,
)
from ppma.hyper_agent.ports import (
    DEFAULT_ASK_SECONDS,
    AskAnswer,
    AskRequest,
    Attachment,
    AttachmentError,
    JsonShape,
    ModelProvenance,
    PermanentInferenceError,
)

if TYPE_CHECKING:
    from ppma.hyper_agent.ports import Agent


TEXT_BUDGET = 256 * 1024
"""Bytes of attachment text one chat message may carry inline; the rest is named, not shown."""


def _within_text_budget(request: AskRequest) -> AskRequest:
    """Keep inline text attachments within ``TEXT_BUDGET`` in total (a chat model has one context:
    an import of several large JSON exports must not become a prompt no endpoint accepts)."""
    left = TEXT_BUDGET
    kept: list[Attachment] = []
    for attachment in request.attachments:
        size = len(attachment.data or b"")
        if attachment.data is None or not is_text_attachment(attachment) or size <= left:
            left -= size if attachment.data is not None and is_text_attachment(attachment) else 0
            kept.append(attachment)
            continue
        note = f"[{size} bytes not shown: more text than this agent takes in one question]"
        kept.append(Attachment(attachment.name, "text/plain", data=note.encode("utf-8")))
    return replace(request, attachments=tuple(kept))


IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
"""The image types a chat-completions endpoint accepts as an ``image_url`` part; another picture
(HEIC from a phone) is described, not sent, so the ask is not rejected."""


IMAGE_BUDGET = 8 * 1024 * 1024
"""Bytes of pictures one ask sends as image parts, in total; a picture past it is described."""


def _accepted_image(attachment: Attachment) -> bool:
    return is_picture(attachment) and _mime(attachment) in IMAGE_TYPES


def _mime(attachment: Attachment) -> str:
    return attachment.mime_type.split(";", 1)[0].strip().lower()


def _is_pdf(attachment: Attachment) -> bool:
    """Detect PDFs even when an importer used a generic or missing MIME type."""
    return (
        _mime(attachment) == "application/pdf"
        or b"%PDF-" in (attachment.data or b"")[:1024]
        or (attachment.data is None and attachment.name.lower().endswith(".pdf"))
    )


def _user_content(request: AskRequest) -> str | list[dict[str, Any]]:
    """The user message: the rendered body, plus one ``image_url`` part per inline picture."""
    pictures: dict[int, Attachment] = {}
    left = IMAGE_BUDGET
    for index, attachment in enumerate(request.attachments):
        size = len(attachment.data or b"")
        if attachment.data is not None and _accepted_image(attachment) and 0 < size <= left:
            left -= size
            pictures[index] = attachment
    body = render_body(request, shown=frozenset(pictures))
    if not pictures:
        return body
    parts: list[dict[str, Any]] = [{"type": "text", "text": body}]
    for attachment in pictures.values():
        mime = _mime(attachment)
        encoded = base64.b64encode(attachment.data or b"").decode("ascii")
        parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}})
    return parts


class OpenAIAgent:
    """An OpenAI-compatible chat model as an ``Agent``; see the module docstring."""

    max_calls_per_attempt: int = 2

    def __init__(
        self,
        client: LLMClient,
        *,
        clock: Callable[[], datetime],
        files: FileResolver | None = None,
        profiling: ProfilingWiring = NO_PROFILING,
    ) -> None:
        self._client = client
        self._clock = clock
        self._files = files
        self._profiling = profiling

    @property
    def name(self) -> str:
        """The adapter id."""
        return getattr(self._client, "adapter_name", "openai")

    async def ask(self, request: AskRequest) -> AskAnswer:
        """One chat completion; re-ask once on a shape failure."""
        # B3: reject before resolving attachments, building prompts, or any HTTP POST.
        refuse_unverified_hard_cost(request, bounded_attempt=True)
        request = await asyncio.to_thread(resolve_attachments, request, self._files)
        # Do not claim to have read a PDF: this adapter has no PDF transport.
        # A mixed image+PDF request must not silently send only the image.
        if any(_is_pdf(attachment) for attachment in request.attachments):
            error = AttachmentError(
                "openai: PDF attachments are unsupported; configure a PDF-capable engine"
            )
            error.calls = 0
            raise error
        request = _within_text_budget(request)
        # Each history message is its own chat message, before the request's own, so a
        # gateway prefix cache that matches whole messages hits on them (ADR-0041 point 9).
        base: list[dict[str, Any]] = [
            {"role": "system", "content": request.instructions},
            *({"role": item.role, "content": item.text} for item in request.history),
            {"role": "user", "content": _user_content(request)},
        ]
        json_mode = isinstance(request.shape, JsonShape)

        async def call(reask: ReAsk | None) -> RawAnswer:
            messages = list(base)
            if reask is not None:
                messages.append({"role": "assistant", "content": reask.previous})
                messages.append({"role": "user", "content": reask.text})
            # An unset bound is the deployment's default ask limit: the call policy applies it
            # when this agent sits under one, and a direct call keeps the same wall bound rather
            # than only the client's transport timeout (spec §15, #564).
            timeout = (
                request.budget.max_seconds
                if request.budget.max_seconds is not None
                else DEFAULT_ASK_SECONDS
            )
            if request.deadline is not None:
                remaining = (request.deadline - self._clock()).total_seconds()
                if remaining <= 0:
                    error = PermanentInferenceError(
                        f"openai task={request.task}: deadline already passed"
                    )
                    error.calls = 0  # Preflight, including a shape re-ask, sent no POST.
                    raise error
                timeout = min(timeout, remaining)
            # Omit an unset switch entirely: legacy injected clients need not accept
            # enable_thinking, and a provider without this feature sees the old payload.
            completion_options: dict[str, Any] = {
                "json_mode": json_mode,
                "max_tokens": request.budget.max_tokens,
                "reasoning_effort": request.budget.effort,
                "timeout": timeout,
            }
            if request.budget.thinking is not None:
                completion_options["enable_thinking"] = request.budget.thinking

            # The re-ask is the only place this agent calls twice, so it is the only place the
            # span distinguishes the first POST from the repair one (#1530 §7).
            async def send() -> Completion:
                return await self._client.complete(request.task, messages, **completion_options)

            try:
                if reask is None:
                    completion = await send()
                else:
                    # The one shape-failure re-ask, which spends its own POST (#1530 §7).
                    with self._profiling.profiler.span(
                        "engine.repair", component=Component.HYPER_AGENT
                    ):
                        completion = await send()
            except LLMTransientError:
                raise
            except LLMError as exc:
                error = PermanentInferenceError(str(exc))
                error.calls = exc.calls
                raise error from exc
            return RawAnswer(
                calls=completion.calls,
                text=completion.text,
                truncated=completion.truncated,
                usage=completion.usage,
                provenance=ModelProvenance(
                    adapter=self.name,
                    model=completion.model,
                    at=self._clock(),
                    request_id=completion.request_id,
                    # The response's model names the build that answered, which is what a
                    # `.model` alias does not (#155).
                    model_version=completion.model,
                ),
            )

        return await answer_with_reask(request, call)


if TYPE_CHECKING:
    _check_agent: Agent = OpenAIAgent(
        LLMClient(base_url="http://127.0.0.1", model="m"), clock=datetime.now
    )
