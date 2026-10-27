"""``JiuwenSwarmAgent``: the ``ask`` port over a JiuwenSwarm A2A gateway (#807).

JiuwenSwarm is an agent system, not a model vendor. This adapter lets an owner who has both
opted into the gateway's A2A channel and attested its deployment profile use it as PPMA's main
agent: each ask is one ``SendMessage`` carrying the rendered prompt as text, and only the final
``response`` artifact is read back (never working-state, reasoning or tool traces). A fresh
message and context identity is used for every physical attempt, so no dispatch inherits another
one's conversation.

Only an inline text attachment can travel with that part; a picture, a binary file or a URI the
remote would have to fetch is refused before rendering rather than answered without it.

The transport applies its own admission policy (``jiuwenswarm_http``): a pinned address, no
redirects, a bounded response and an explicit deployment attestation (tools disabled/read-only,
reasoning not exposed). Remote usage is unknown, so the answer reports ``Usage()`` rather than
zero cost. A caller's hard monetary ceiling is refused before egress; an output-token hint the
gateway cannot enforce is ignored rather than represented as enforced.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from ppma.hyper_agent.adapters.agents._hard_money import refuse_unverified_hard_cost
from ppma.hyper_agent.adapters.agents._render import (
    RawAnswer,
    answer_with_reask,
    is_text_attachment,
    render_prompt,
)
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_a2a import (
    build_message,
    encode_request,
    parse_final_response,
)
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_http import (
    A2AEgressError,
    LazyA2AHttpTransport,
)
from ppma.hyper_agent.ports import (
    DEFAULT_ASK_SECONDS,
    AskAnswer,
    AskRequest,
    AttachmentError,
    PermanentInferenceError,
)
from ppma.hyper_agent.ports.types import ModelProvenance, Usage

MAX_ASK_BYTES = 1_048_576
"""The most prompt text one ask may send: a bound, not a target.

A Core ask renders the surface and its context into one prompt, so it can be far larger than a
mission's small JSON body. One MiB keeps a runaway surface from becoming an unbounded request
while still admitting a real PPMA prompt.
"""


class JiuwenSwarmAgent:
    """One A2A ``SendMessage`` per ask, with the existing one-re-ask shape contract."""

    def __init__(
        self,
        transport: LazyA2AHttpTransport | Callable[[Mapping[str, Any]], Awaitable[object]],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
        new_id: Callable[[], str] = lambda: uuid4().hex,
        model: str | None = None,
    ) -> None:
        self._transport = transport
        self._clock = clock
        self._monotonic = monotonic
        self._new_id = new_id
        self._model = model

    @property
    def name(self) -> str:
        """The adapter id recorded in provenance."""
        return "jiuwenswarm-a2a"

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Render the ask once, send it once per attempt, and parse the requested shape."""
        # The swarm behind the A2A endpoint spends on its own account and reports nothing back,
        # so a held attempt ceiling is not a bound on what this ask is billed (#157 review F6).
        refuse_unverified_hard_cost(request, bounded_attempt=False)
        # This adapter sends one text part: an inlined text attachment is part of the prompt, but
        # a picture or a binary file would only be described, never seen, and a URI would ask the
        # remote to fetch. Refuse those before rendering rather than answer uninformed (#807 F2).
        if any(item.data is None or not is_text_attachment(item) for item in request.attachments):
            refusal = AttachmentError(
                "jiuwenswarm-a2a cannot send a picture, a binary file or a fetched attachment; "
                "configure an engine that can read it"
            )
            refusal.calls = 0
            raise refusal
        prompt = render_prompt(request)
        wall_seconds = (
            request.budget.max_seconds
            if request.budget.max_seconds is not None
            else DEFAULT_ASK_SECONDS
        )
        started = self._monotonic()

        def remaining_timeout() -> float:
            # The deadline is shared by both shape attempts, never renewed on re-ask.
            remaining = wall_seconds - (self._monotonic() - started)
            if request.deadline is not None:
                remaining = min(remaining, (request.deadline - self._clock()).total_seconds())
            if remaining <= 0:
                error = PermanentInferenceError(
                    f"jiuwenswarm-a2a task={request.task}: deadline or wall budget exhausted"
                )
                error.calls = 0
                raise error
            return remaining

        async def call(reask: Any) -> RawAnswer:
            # Refuse before allocating a second identity if the first reply used the budget.
            remaining_timeout()
            text = prompt
            if reask is not None:
                text = (
                    f"{prompt}\n\n### PREVIOUS ANSWER\n{reask.previous}\n\n"
                    f"### CORRECTION\n{reask.text}"
                )
            request_id = self._new_id()
            if (
                not isinstance(request_id, str)
                or not request_id.isascii()
                or not request_id.isalnum()
            ):
                error = PermanentInferenceError(
                    "jiuwenswarm-a2a request identity must be ASCII alphanumeric"
                )
                error.calls = 0
                raise error
            context_id = f"ppma-{request_id}"
            payload = build_message(text, request_id, context_id)
            encode_request(payload, limit=MAX_ASK_BYTES)
            # Encoding itself takes time; re-check immediately before the physical POST.
            remaining = remaining_timeout()
            try:
                response = await asyncio.wait_for(self._transport(payload), timeout=remaining)
            except A2AEgressError as exc:
                if exc.calls == 0:
                    raise
                raise PermanentInferenceError(
                    "JiuwenSwarm A2A submission outcome ambiguous; "
                    "reconcile remotely, never auto-resubmit"
                ) from None
            except asyncio.CancelledError:
                raise
            except Exception:
                # The POST may already have been accepted. Never let a retry send it twice.
                raise PermanentInferenceError(
                    "JiuwenSwarm A2A submission outcome ambiguous; "
                    "reconcile remotely, never auto-resubmit"
                ) from None
            report = parse_final_response(response, request_id, context_id)
            return RawAnswer(
                text=report,
                usage=Usage(),
                provenance=ModelProvenance(
                    adapter=self.name,
                    model=self._model,
                    at=self._clock(),
                    request_id=request_id,
                    opened=(),
                ),
            )

        return await answer_with_reask(request, call)


__all__ = ["MAX_ASK_BYTES", "JiuwenSwarmAgent"]
