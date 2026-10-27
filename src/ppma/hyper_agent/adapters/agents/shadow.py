"""``ShadowAgent``: sample a System-1 question onto a System-2 engine, out of the live path (#160).

The wrapper answers from ``inner`` exactly as it would without it and returns that answer before
any shadow work runs: a shadow ask is a background task, so it can delay nothing and can fail
without the Core ever seeing it. What it produces is a ``ShadowRecord`` — the S1 answer, the S2
answer (or the class of its failure) and, later, the outcome — appended through a ``ShadowLog``.

Sampling is decided by the question's own content, never by a counter or a clock, so a replayed
take shadows the same questions and a re-run rewrites the same records instead of duplicating
them. The shadow's spend is bounded by its ``ShadowPolicy``: an ask is admitted only when the
reserved ceiling still fits the day's cap, one shadow is charged its ceiling until it settles
(an unreported cost is never cheaper than the ceiling), and at most ``concurrency`` shadows are in
flight — the rest are skipped rather than queued, since a queue of shadow work would grow exactly
when the engines are slow.
"""

import asyncio
import hashlib
import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from ppma.hyper_agent.ports.ask import Agent, AskAnswer, AskBudget, AskRequest
from ppma.hyper_agent.ports.shadow import ShadowedAnswer, ShadowLog, ShadowPolicy, ShadowRecord

_log = logging.getLogger(__name__)


def question_id(request: AskRequest) -> str:
    """A stable id for the question ``request`` asks, independent of any counter or clock.

    The task, framing, question, answer shape, context blocks and attachments decide it: two asks
    with the same rendered content are the same question, so a replayed or retried take lands on
    the record it already wrote. Sensitivity labels are excluded — the same question is the same
    record whether or not the engine it is asked of is cleared for it.
    """
    digest = hashlib.blake2b(digest_size=16)
    for part in (
        request.task,
        request.instructions,
        request.question,
        "\x1f".join(getattr(request.shape, "options", ())),
    ):
        digest.update(part.encode("utf-8"))
        digest.update(b"\x00")
    for block in request.context:
        digest.update(f"{block.label}:{block.media_type}:".encode())
        digest.update(block.content.encode("utf-8"))
        digest.update(b"\x00")
    for attachment in request.attachments:
        digest.update(f"{attachment.name}:{attachment.mime_type}:".encode())
        digest.update(attachment.data if attachment.data is not None else b"")
        digest.update((attachment.uri or "").encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()


class ShadowAgent:
    """An ``Agent`` that shadows a sample of its asks on a second engine, never waited on."""

    def __init__(
        self,
        inner: Agent,
        shadow: Agent,
        log: ShadowLog,
        *,
        policy: ShadowPolicy,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._inner = inner
        self._shadow = shadow
        self._log = log
        self._policy = policy
        self._clock = clock
        # Strong references, so a running shadow is not collected before it writes its record.
        self._pending: set[asyncio.Task[None]] = set()
        self._in_flight = 0
        self._day: datetime | None = None
        self._spent = 0.0
        self._reserved = 0.0

    @property
    def name(self) -> str:
        """The wrapped agent's name: shadowing changes nothing the caller can see."""
        return self._inner.name

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Answer from ``inner``; start a shadow of this question when one is due."""
        answer = await self._inner.ask(request)
        if self._admit(request):
            # Take the slot and its ceiling here, before the task ever runs: an admission that
            # only counts once the shadow starts would let a burst of live asks all fit the cap.
            record_id = question_id(request)
            self._in_flight += 1
            self._reserved += self._policy.per_ask_usd
            task = asyncio.create_task(self._shadowed(request, answer, record_id))
            self._pending.add(task)
            task.add_done_callback(self._pending.discard)
        return answer

    async def aclose(self) -> None:
        """Wait for the shadows in flight, so a shutdown does not truncate a record."""
        if self._pending:
            await asyncio.gather(*tuple(self._pending), return_exceptions=True)

    def _admit(self, request: AskRequest) -> bool:
        """Whether this ask is shadowed now: opted in, inside the cap and the bound, sampled."""
        if not self._policy.enabled or not self._policy.shadows(request.task):
            return False
        if self._in_flight >= self._policy.concurrency:
            return False
        self._roll(self._clock())
        if self._spent + self._reserved + self._policy.per_ask_usd > self._policy.daily_cap_usd:
            return False
        return self._sampled(question_id(request))

    def _sampled(self, record_id: str) -> bool:
        """The deterministic sample: the id's own bytes against the rate, no RNG involved."""
        if self._policy.sample_rate >= 1.0:
            return True
        draw = int.from_bytes(bytes.fromhex(record_id[:16]), "big") / float(1 << 64)
        return draw < self._policy.sample_rate

    def _roll(self, now: datetime) -> None:
        """Start a new UTC day's shadow budget when the clock has crossed midnight."""
        day = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        if self._day != day:
            self._day = day
            self._spent = 0.0

    async def _shadowed(self, request: AskRequest, answer: AskAnswer, record_id: str) -> None:
        """Ask the shadow engine the same question under the shadow's own budget, then record it."""
        now = self._clock()
        s2: ShadowedAnswer
        try:
            shadow_request = replace(
                request,
                budget=AskBudget(
                    max_seconds=self._policy.ask_seconds,
                    max_tokens=self._policy.max_tokens,
                    # No cost ceiling on the wire: a live adapter refuses an unverifiable hard cap
                    # before egress (#157 B3), so naming one here would make every production
                    # shadow a failed record. The shadow's own cap is bookkeeping — admission
                    # reserves ``per_ask_usd`` and an unreported cost is charged it (#1770 F1).
                    max_cost_usd=None,
                ),
                deadline=now + timedelta(seconds=self._policy.ask_seconds),
                # The shadow is not the Dispatch's egress: it spends the shadow's own cap and
                # must never reserve against, or settle into, the Core's ledger (#157, #160).
                money=None,
            )
            s2 = ShadowedAnswer.of(await self._shadow.ask(shadow_request))
        except asyncio.CancelledError:
            s2 = ShadowedAnswer.failed(
                adapter=self._shadow.name, at=self._clock(), error=asyncio.CancelledError()
            )
            self._release(s2)
            await self._write(record_id, request.task, now, answer, s2)
            raise
        except Exception as exc:
            # A shadow failure is a record, never an error the live path could see.
            s2 = ShadowedAnswer.failed(adapter=self._shadow.name, at=self._clock(), error=exc)
        self._release(s2)
        await self._write(record_id, request.task, now, answer, s2)

    def _release(self, s2: ShadowedAnswer | None) -> None:
        """Give the slot back and charge what the shadow cost, or its ceiling when unreported."""
        self._in_flight -= 1
        self._reserved -= self._policy.per_ask_usd
        usage = s2.usage if s2 is not None else None
        self._spent += (
            usage.cost_usd
            if usage is not None and usage.cost_known and usage.cost_usd >= 0
            else self._policy.per_ask_usd
        )

    async def _write(
        self,
        record_id: str,
        task: str,
        at: datetime,
        answer: AskAnswer,
        s2: ShadowedAnswer,
    ) -> None:
        """Append the joined record; a store failure is logged, never raised."""
        try:
            await self._log.append(
                ShadowRecord(id=record_id, task=task, at=at, s1=ShadowedAnswer.of(answer), s2=s2)
            )
        except Exception:
            _log.warning("shadow: could not record %s", record_id, exc_info=True)
