"""Where a drawn pair goes, and the one local run it may share (#773 §18, H02, H08, H10).

The sampler decides whether a request the API is answering may also be asked of the local engine.
This module is the answer to "then what": it holds the pairs, starts the second leg without making
the owner wait for it, and keeps the result for a comparison that does not exist yet.

Three rules shape it, and each one is a way a shadow run could hurt the reply it shadows.

*One shadow at a time.* A local model answering twice at once splits the machine that is also
serving the foreground, and the doc's rule is that a shadow that cannot start is **skipped, not
queued** — the owner's reply never waits behind a comparison, and a queue of pending shadows would
only grow into work nobody asked for. So the second offer while one is running is answered
"busy" and dropped, with a count that says so.

*Bounded, and forgotten on time.* Pairs hold the owner's own words, so they live in memory only,
behind a limit and a time-to-live: the oldest pair is dropped when the store is full, and every
pair expires a day after it was drawn. Nothing is written to disk and nothing is logged but ids and
task names (H08), so a log or a crash dump is not a copy of the owner's traffic.

*One pair per request.* A retry, a re-read or a second draw of the same request never becomes a
second pair (H10), because two records of one request would weigh twice in any average computed
from them.

*A pair belongs to one space.* §18.3 says private samples of different users/spaces are by default
not mixed, so a pair is keyed by the space it was drawn in as well as by its id (§20 A06). Two
spaces whose adapter reuses one session name are two cases rather than one duplicate, and a pair
drawn in one space is never matched to an ask in another, however identical the two requests read.

*An answer already on its way is the backup.* A shadow is normally the owner's invisible second
opinion, but §13 point 7 gives it one more job: when the API is tried first and fails, the local run
already going — or already finished — for the same request is the qualified backup, so it is
promoted into the reply instead of sending the question to the local engine again. That is why the
store keeps each record findable by its request, wakes a waiter when the run settles, and moves the
spend of a promoted record into the reply's own count (line 452): the tokens were spent once and are
charged once, while the pair stops being an independent sample because it is the reply now.

*What a run cost stays counted.* A finished run reports what it spent, and that number is kept
apart from the pair: the words can be forgotten — a switch turned off, a full store, a day gone by
— while the tokens the comparison already burned are still a fact about the machine (§20 B07,
B08). The count is taken when the run settles, which is after the reply it shadowed was already
answered, so it is late by construction and can never be folded into that reply's accounting.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from ppma.hyper_agent.adapters.agents.replay import ask_request_key
from ppma.hyper_agent.adapters.agents.shadow_compare import compare
from ppma.hyper_agent.ports.ask import Agent, AskRequest
from ppma.hyper_agent.ports.shadow_pair import (
    DIFFERS,
    EQUIVALENT,
    UNCOMPARABLE,
    ShadowPair,
    ShadowRecord,
)
from ppma.hyper_agent.ports.types import Usage

logger = logging.getLogger(__name__)

STORED = "stored"
"""The pair was kept and its local run started."""

DUPLICATE = "duplicate"
"""This request already has a pair, so the offer was dropped (H10)."""

BUSY = "busy"
"""A local shadow is still running, so this one is skipped rather than queued (H02)."""

CLOSED = "closed"
"""Shadow learning was turned off or the process is leaving, so nothing new starts (H08)."""

DEFAULT_PAIR_LIMIT = 200
"""How many pairs are held at once; older ones are dropped first."""

DEFAULT_TTL_SECONDS = 24 * 60 * 60.0
"""A pair is forgotten a day after it was drawn, whether or not anything compared it."""

UNSTATED_ENGINE = "unstated"
"""The row a pair with no recorded identity is counted under (§20 H10).

A pair kept before this build named its engines cannot say which model answered it, so it is
counted as unknown rather than attributed to whichever model happens to be bound when someone
reads the number.
"""

UNSTATED_SPACE = "unstated"
"""The row a pair with no stated space is counted under, and the space of an ask that names none.

Spelled like :data:`UNSTATED_ENGINE` for the same reason: a count that silently merged the pairs
whose space nobody named into the pairs of a real space would describe neither, so the unknown ones
get their own row rather than being attributed to whichever space is read first.
"""


PairKey = tuple[str | None, str]
"""A pair's identity here: the space it was drawn in, then the request's own id (§20 A06)."""


def pair_key(pair: ShadowPair) -> PairKey:
    """What makes two pairs one case: the space it was drawn in and the request's id (§20 A06).

    The id alone is not enough. An adapter names a request by its own session, and a session is
    reused across the owner's spaces: two spaces asking the same thing in one session would
    otherwise collapse into a single record, which counts one space's case twice and the other's not
    at all. Including the space keeps "one pair per request" (H10) a rule about a request *in a
    place*, and keeps the two spaces' private samples apart (§18.3). ``None`` is a space nobody
    named, and it only ever matches another ``None``.
    """
    return (pair.request.space, pair.request_id)


@dataclass(frozen=True, slots=True)
class ShadowCounts:
    """What the store has done, so a card or a report can say why pairs are missing (H03)."""

    stored: int
    """Pairs kept since this process started, which is the numerator of coverage (H03)."""
    held: int
    settled: int
    answered: int
    failed: int
    duplicates: int
    busy_skips: int
    dropped: int
    closed_skips: int
    pending: int
    skips: dict[str, int]
    local_input_tokens: int
    """Prompt tokens the local legs reported spending since this process started (§20 B08)."""
    local_output_tokens: int
    """Tokens the local legs reported writing since this process started."""
    costed: int
    """Settled runs that reported a spend, which is the denominator of the two sums above."""
    promoted: int
    """Runs whose answer the foreground used instead of asking again (§13 point 7, line 452).

    Such a run is still an answered shadow, but it is no longer an *independent* sample: the reply
    is its answer, so a comparison that wants two opinions has to leave these out.
    """
    promoted_input_tokens: int
    """The part of ``local_input_tokens`` a reply consumed, kept apart so it is charged once."""
    promoted_output_tokens: int
    """The part of ``local_output_tokens`` a reply consumed."""
    uncosted: int
    """Settled runs that reported nothing — a failure, or an engine that does not count.

    Kept because a total computed from ``costed`` runs is only a floor: without this, "the
    comparisons cost 4 000 tokens" could not be told apart from "the comparisons spent nothing at
    all", and a run that never reported would read as free (H05, §20 B07).
    """
    equivalent: int
    """Settled pairs whose two answers are mechanically the same (§18.2 first row, §18.3)."""
    differs: int
    """Settled pairs whose two answers are not the same; never read as "the API won" (§18.2)."""
    uncomparable: int
    """Settled pairs nothing here can judge, so the judged count is below the reference count."""
    verdict_reasons: dict[str, int]
    """Why pairs went unjudged, by short reason, so a coverage gap has a denominator (§18.5)."""
    by_local_model: dict[str, int]
    """Settled pairs per local engine, keyed by ``EngineIdentity.key`` (§20 H10, E04).

    One row per model, never one blended number: when the owner swaps models the old pairs are
    evidence about an engine that is no longer installed. §20 E04 says an old profile lapses
    rather than inheriting another model's score, and adding those pairs to the new model's
    count would be exactly that inheritance. A pair whose model name is unknown is its own row
    (``provider/unstated``) rather than being spread across the models that happen to be known.
    """
    by_space: dict[str, int]
    """Settled pairs per space, keyed by the space's name, or ``unstated`` (§20 A06, §18.3).

    §18.3 keeps one bucket of counts per sample and forbids mixing the private samples of different
    users/spaces, so a reader can see how much of a total came from one space without the pairs of
    another being added in. A total is still reported above — it counts traffic, which the store
    really does hold — but no per-space number is ever derived from a sum that includes another
    space's pairs.
    """


def _by_space(settled: list[ShadowRecord]) -> dict[str, int]:
    """How many settled pairs were drawn in each space, ``unstated`` for none (§20 A06)."""
    counts: dict[str, int] = {}
    for record in settled:
        key = record.pair.request.space or UNSTATED_SPACE
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items()))


def _by_local_model(settled: list[ShadowRecord]) -> dict[str, int]:
    """How many settled pairs belong to each local engine, by ``EngineIdentity.key`` (§20 E04).

    Settled rather than answered: a failed run is evidence about a model too — the technical
    failures are the worst rows of any comparison — so the failures stay in the row of the engine
    that produced them instead of vanishing from it. A record with no identity at all is counted
    under the provider-less key ``unstated``, because a pair kept before this build named its
    engines says nothing about which model answered it.
    """
    counts: dict[str, int] = {}
    for record in settled:
        identity = record.pair.local_engine
        key = identity.key if identity is not None else UNSTATED_ENGINE
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items()))


class ShadowPairs:
    """The bounded pair store, and the single local run it allows at a time.

    The clock is injected because the time-to-live is a rule worth testing without waiting a day;
    nothing else here is time-dependent.
    """

    def __init__(
        self,
        *,
        limit: int = DEFAULT_PAIR_LIMIT,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._limit = max(limit, 1)
        self._ttl = timedelta(seconds=ttl_seconds)
        self._clock = clock
        self._records: list[ShadowRecord] = []
        self._ids: set[PairKey] = set()
        self._busy = False
        self._closed = False
        self._task: asyncio.Task[None] | None = None
        self._duplicates = 0
        self._busy_skips = 0
        self._dropped = 0
        self._closed_skips = 0
        self._stored = 0
        # What the local legs spent, accumulated rather than derived from the held pairs: a pair's
        # words may be forgotten, but the tokens the comparison already burned are still spent.
        self._local_input = 0
        self._local_output = 0
        self._costed = 0
        self._uncosted = 0
        # Requests the router never offered, by short reason: the denominator coverage needs (H03).
        self._skips: dict[str, int] = {}
        # One event per held pair, set when the run settles: the only way a promoted shadow can be
        # waited for, and it is per record so a second pair never releases the first (H02).
        self._events: dict[PairKey, asyncio.Event] = {}
        # Pairs a reply already used, so the same spend is never charged twice (line 452).
        self._promoted_ids: set[PairKey] = set()
        self._promoted = 0
        self._promoted_input = 0
        self._promoted_output = 0

    # ------------------------------------------------------------------ reading

    def collected(self) -> int:
        """How many pairs are held, which is what selects the sampler's warmup or steady rate."""
        # Expired pairs count as gone: the rate a request is drawn at should follow the pairs that
        # still exist, not the ones this store has forgotten but not yet swept (H08).
        self._expire()
        return len(self._records)

    def records(self) -> tuple[ShadowRecord, ...]:
        """Every held pair, oldest first, after forgetting the ones that outlived their day."""
        self._expire()
        return tuple(self._records)

    def counts(self) -> ShadowCounts:
        """What this store has done so far; counters, never content."""
        records = self.records()
        settled = [record for record in records if record.settled]
        verdicts = [record.verdict for record in settled if record.verdict is not None]
        reasons: dict[str, int] = {}
        for verdict in verdicts:
            if verdict.reason:
                reasons[verdict.reason] = reasons.get(verdict.reason, 0) + 1
        return ShadowCounts(
            held=len(records),
            settled=len(settled),
            answered=sum(1 for record in settled if record.answered),
            failed=sum(1 for record in settled if record.failure is not None),
            duplicates=self._duplicates,
            busy_skips=self._busy_skips,
            dropped=self._dropped,
            closed_skips=self._closed_skips,
            stored=self._stored,
            pending=len(records) - len(settled),
            skips=dict(self._skips),
            local_input_tokens=self._local_input,
            local_output_tokens=self._local_output,
            costed=self._costed,
            uncosted=self._uncosted,
            equivalent=sum(1 for verdict in verdicts if verdict.name == EQUIVALENT),
            differs=sum(1 for verdict in verdicts if verdict.name == DIFFERS),
            uncomparable=sum(1 for verdict in verdicts if verdict.name == UNCOMPARABLE),
            verdict_reasons=dict(sorted(reasons.items())),
            by_local_model=_by_local_model(settled),
            by_space=_by_space(settled),
            promoted=self._promoted,
            promoted_input_tokens=self._promoted_input,
            promoted_output_tokens=self._promoted_output,
        )

    def note_skip(self, reason: str) -> None:
        """Count one request that got no shadow run. The reason is a word, never a request."""
        self._skips[reason] = self._skips.get(reason, 0) + 1

    @property
    def busy(self) -> bool:
        """Whether a shadow run is in flight, which is why a new one would be skipped."""
        return self._busy

    def shadow_for(self, request: AskRequest, *, policy_version: str) -> ShadowRecord | None:
        """The pair already kept for this exact request under this policy, if there is one (§13.7).

        The request's identity is its own content — task, instructions, question, shape, context,
        tools, attachments, labels and history — and not its clock: a retry of the same question
        carries a new deadline and must still find the run the first attempt started. The policy
        version is compared too, because a pair drawn under another policy is a different ask.

        The space is compared as well, and it comes first in the thinking even though it comes last
        in the code: a turn in one of the owner's spaces is that space's private sample, and §18.3
        forbids mixing different spaces' private samples by default. Two spaces can produce the same
        content key — an empty surface and the same words is a real case — and a pair from one of
        them is not an answer to the other's ask, so it is never found here (§20 A06).

        When several pairs match, the one that answered is preferred, then one still running, and a
        failed one last: a failure is only read as "the local target was already tried" when there
        is nothing better for the same question.
        """
        self._expire()
        wanted = ask_request_key(request)
        matches = [
            record
            for record in self._records
            if record.pair.policy_version == policy_version
            and record.pair.request.space == request.space
            and ask_request_key(record.pair.request) == wanted
        ]
        answered = [
            record for record in matches if record.answered and record.local_provenance is not None
        ]
        pending = [record for record in matches if not record.settled]
        failed = [record for record in matches if record.settled and record.failure is not None]
        for group in (answered, pending, failed):
            if group:
                # Newest first: the latest state of the same question is the one to trust.
                return max(group, key=lambda record: record.pair.created_at)
        return None

    def _current(self, key: PairKey) -> ShadowRecord | None:
        """The record this store holds for one pair identity right now, settled or not."""
        for record in self._records:
            if pair_key(record.pair) == key:
                return record
        return None

    # ------------------------------------------------------------------ offering

    async def offer(self, pair: ShadowPair, agent: Agent) -> str:
        """Keep ``pair`` and start its local run, or answer why it was not kept.

        Returns immediately: the run continues as a task, because the caller is answering the owner
        and must not wait for a comparison (H02). Every refusal is a normal outcome — a full store,
        a busy engine, a closed switch — and never an exception the reply would have to handle.
        """
        self._expire()
        if self._closed:
            self._closed_skips += 1
            return CLOSED
        key = pair_key(pair)
        if key in self._ids:
            self._duplicates += 1
            return DUPLICATE
        if self._busy:
            self._busy_skips += 1
            return BUSY
        record = ShadowRecord(pair=pair)
        self._records.append(record)
        self._ids.add(key)
        self._trim()
        self._busy = True
        self._stored += 1
        self._events[key] = asyncio.Event()
        self._task = asyncio.get_running_loop().create_task(self._run(record, agent))
        # The id and the task only: a pair's words are the owner's and never reach a log (H08).
        logger.debug("shadow: started %s for task %s", pair.request_id, pair.task)
        return STORED

    def cancel_pending(self) -> None:
        """Forget the held pairs and cancel the run in flight without waiting for it.

        The switch can be turned off from a request handler that cannot await the shadow it is
        cancelling, so the cancellation itself is synchronous; ``stop`` is the awaiting form for
        the paths that can wait. Forgetting the pairs is part of it: they belong to a configuration
        the owner has just left.
        """
        self._records.clear()
        self._ids.clear()
        self._events.clear()
        task, self._task = self._task, None
        self._busy = False
        if task is not None and not task.done():
            task.cancel()

    # ------------------------------------------------------------------ promotion

    async def settle(self, record: ShadowRecord, *, timeout: float) -> ShadowRecord | None:
        """Wait up to ``timeout`` for a pending run, and answer with it if it settled (§13.7)."""
        if record.settled:
            return record
        key = pair_key(record.pair)
        event = self._events.get(key)
        if event is None:
            # The pair was dropped or cancelled before the reply arrived: nothing is coming for it.
            return None
        try:
            await asyncio.wait_for(event.wait(), timeout=max(timeout, 0.0))
        except TimeoutError:
            # Still running: its spend stays counted, and the caller must not send the question a
            # second time while that run is alive (H02, §13 point 7).
            return None
        return self._current(key)

    def promote(self, record: ShadowRecord) -> Usage:
        """Hand a settled record to the reply using it, and charge its spend exactly once."""
        key = pair_key(record.pair)
        usage = record.local_usage
        if not record.settled or key in self._promoted_ids:
            return Usage()
        self._promoted_ids.add(key)
        self._promoted += 1
        if usage is None:
            # The run reported nothing, so the reply reports nothing it does not know (§20 B07).
            return Usage()
        self._promoted_input += max(usage.input_tokens, 0)
        self._promoted_output += max(usage.output_tokens, 0)
        return usage

    async def stop(self) -> None:
        """Cancel the run in flight and forget the held pairs, but keep taking new ones.

        This is what turning the shadow switch off, or detaching the engine it would ask, does
        (§8.2: disabling local stops its shadow work). It is deliberately not final: the owner may
        switch it back on in the same session, and the store then starts from empty rather than
        from pairs that belong to a configuration that no longer exists.
        """
        task = self._task
        self.cancel_pending()
        await self._join(task)

    async def close(self) -> None:
        """Stop accepting pairs and cancel the run in flight, so nothing outlives the switch."""
        self._closed = True
        await self.stop()

    async def idle(self) -> None:
        """Wait for the run in flight, if any; the foreground never calls this."""
        await self._join(self._task)

    @staticmethod
    async def _join(task: asyncio.Task[None] | None) -> None:
        """Wait for one shadow run to finish, whether it answered or was cancelled."""
        if task is not None and not task.done():
            with contextlib.suppress(asyncio.CancelledError):
                await task

    # ------------------------------------------------------------------ internals

    async def _run(self, record: ShadowRecord, agent: Agent) -> None:
        """Ask the local engine the frozen request, and settle the record either way."""
        pair = record.pair
        try:
            answer = await agent.ask(pair.request)
        except Exception as exc:  # a shadow failure is a datum, never a failure of the reply
            # Nothing was reported about what the failed leg spent, so it is counted as unknown
            # rather than as a free run (§20 B07).
            self._cost(None)
            self._settle(record, record.with_failure(type(exc).__name__, self._clock()))
            logger.info("shadow: %s did not answer (%s)", pair.request_id, type(exc).__name__)
            return
        finally:
            # Only a run that is still the current one clears the busy flag: a cancelled run that
            # has already been replaced must not open the door for a second shadow (H02).
            if self._task is asyncio.current_task():
                self._busy = False
                self._task = None
        text = answer.text
        if text is None and answer.json is None and answer.options is None:
            # An answer with nothing in it is a failure, not an empty answer: the shape the request
            # asked for is absent, so there is nothing to compare and nothing to promote (H05).
            self._cost(answer.usage)
            self._settle(
                record,
                record.with_failure("answered with nothing", self._clock(), usage=answer.usage),
            )
            return
        # Compare before settling, so the record carries its verdict from the moment it is visible
        # to a reader: an answered pair with no verdict would read as "nobody looked" (§18.5).
        verdict = compare(pair, answer)
        self._cost(answer.usage)
        settled = (
            record.with_answer(
                text, self._clock(), usage=answer.usage, provenance=answer.provenance
            )
            if text is not None
            else record.with_structured_answer(
                self._clock(), usage=answer.usage, provenance=answer.provenance
            )
        )
        self._settle(record, settled.with_verdict(verdict))
        logger.info("shadow: %s answered (%s)", pair.request_id, verdict.name)

    def _cost(self, usage: Usage | None) -> None:
        """Count what one settled run spent, whether or not its pair is still held (§20 B08).

        A run that reported nothing is counted as unknown, never as free: the two sums are only a
        floor, and this is how a caller says so.
        """
        if usage is None:
            self._uncosted += 1
            return
        self._costed += 1
        # A daemon that reports a negative count is not believed; a negative total would let one
        # bad run refund the spend of the good ones.
        self._local_input += max(usage.input_tokens, 0)
        self._local_output += max(usage.output_tokens, 0)

    def _settle(self, record: ShadowRecord, settled: ShadowRecord) -> None:
        """Replace the pending record with its settled form, where it still exists.

        The waiting event is set whether or not the pair is still held: a reply that is waiting to
        promote this run must learn that it finished, and a pair dropped by the limit or the day
        since the wait began would otherwise leave it waiting for the whole slice.
        """
        self._release(pair_key(record.pair))
        for index, held in enumerate(self._records):
            if held is record:
                self._records[index] = settled
                return

    def _release(self, key: PairKey) -> None:
        """Wake whoever is waiting for this pair, and forget the event."""
        event = self._events.pop(key, None)
        if event is not None:
            event.set()

    def _trim(self) -> None:
        """Drop the oldest pairs beyond the limit, counting each one so a report can say so."""
        while len(self._records) > self._limit:
            dropped = self._records.pop(0)
            self._ids.discard(pair_key(dropped.pair))
            self._events.pop(pair_key(dropped.pair), None)
            self._dropped += 1
        # A record that is gone can never be promoted again, so the set of promoted ids is bounded
        # by the pairs held rather than by the number of promotions this process has ever done.
        self._promoted_ids &= self._ids

    def _expire(self) -> None:
        """Forget pairs older than the time-to-live; they hold the owner's words."""
        if not self._records:
            self._promoted_ids.clear()
            return
        oldest = self._clock() - self._ttl
        kept = [record for record in self._records if record.pair.created_at >= oldest]
        if len(kept) != len(self._records):
            self._ids = {pair_key(record.pair) for record in kept}
            self._events = {
                pair_key(record.pair): event
                for record in kept
                if (event := self._events.get(pair_key(record.pair))) is not None
            }
            self._records = kept
            self._promoted_ids &= self._ids
