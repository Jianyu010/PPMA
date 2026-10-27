"""The shadow store: what it keeps, what it refuses, and what it never writes down (#773 §18).

The §20 cases this file carries: H01 (the frozen request, by identity), H02 (never waited for, never
queued), H03 (counts, including why nothing was drawn), H05 (a failure is not an empty answer), H08
(bounded, expired, cancelled, and no words in a log), H10 (one request id, one pair, and a pair
that names the engine which answered it, so a swapped model starts its own row), B07 (a leg
that broke spent an unknown amount, never a free one), B08 (a settled run's spend is counted late
and on its own), S04 (a pair keeps the labels it was drawn with, so a private one is refused
rather than sent out relabelled as a comparison), Q02 (a structured answer is compared rather than
discarded as a failure), Q05 (a pair nothing can judge is a verdict with a reason, never a
positive example: an answered run carries `uncomparable` instead of entering `equivalent`), and A06
(a pair belongs to the space it was drawn in: two spaces that name their requests the same way are
two cases, one space's pair is never an answer in another, and a turn turned away as busy is no
case at all).

The store is the only place a shadow run exists. Its tests are therefore about the three ways a
shadow could hurt the reply it shadows — waiting for it, queueing behind it, keeping it for ever —
about the one thing it must never do with the owner's words, which is log them, and about what a
run cost, which stays counted after those words are gone.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from ppma.hyper_agent.adapters.agents.replay import ask_request_key
from ppma.hyper_agent.adapters.agents.shadow_pairs import (
    BUSY,
    CLOSED,
    DEFAULT_PAIR_LIMIT,
    DEFAULT_TTL_SECONDS,
    DUPLICATE,
    STORED,
    UNSTATED_ENGINE,
    ShadowPairs,
)
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.ports.ask import (
    Agent,
    AskAnswer,
    AskBudget,
    AskRequest,
    JsonShape,
    OptionsShape,
    TextShape,
)
from ppma.hyper_agent.ports.shadow_pair import (
    DIFFERS,
    EQUIVALENT,
    REASON_NEEDS_RUBRIC,
    UNCOMPARABLE,
    EngineIdentity,
    ShadowPair,
)
from ppma.hyper_agent.ports.trust import EngineTrust, TrustLevel
from ppma.hyper_agent.ports.types import ModelProvenance, Usage

NOW = datetime(2026, 10, 24, 9, 0, tzinfo=UTC)

ONE_TOKEN_EACH = Usage(input_tokens=1, output_tokens=1)
"""What a leg spends when a test does not care: one token in, one out."""


def _request(question: str = "hello") -> AskRequest:
    return AskRequest(
        task="converse.reply",
        instructions="reply",
        question=question,
        shape=TextShape(),
        budget=AskBudget(max_seconds=30),
    )


def _pair(
    request_id: str = "req-1",
    *,
    at: datetime = NOW,
    question: str = "hello",
    request: AskRequest | None = None,
    api_json: object | None = None,
    api_options: dict[str, float] | None = None,
    local_engine: EngineIdentity | None = None,
) -> ShadowPair:
    return ShadowPair(
        request_id=request_id,
        task="converse.reply",
        probability=1.0,
        window="warmup",
        created_at=at,
        request=_request(question) if request is None else request,
        api_text="from the api",
        api_json=api_json,
        api_options=api_options,
        local_engine=local_engine,
    )


class SlowAgent:
    """An agent that answers only when the test lets it, so "in flight" lasts as long as needed."""

    def __init__(
        self,
        text: str | None = "from the local",
        error: BaseException | None = None,
        usage: Usage = ONE_TOKEN_EACH,
        *,
        answered_json: object | None = None,
        options: dict[str, float] | None = None,
    ):
        self.text = text
        self.error = error
        self.usage = usage
        self.answered_json = answered_json
        self.options = options
        self.seen: list[AskRequest] = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    @property
    def name(self) -> str:
        return "slow"

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.seen.append(request)
        self.started.set()
        await self.release.wait()
        if self.error is not None:
            raise self.error
        return AskAnswer(
            text=self.text,
            json=self.answered_json,
            options=self.options,
            calibrated=False,
            provenance=ModelProvenance(adapter="slow", model="slow", at=NOW),
            usage=self.usage,
        )


class Clock:
    """A clock the test moves by hand, because the time-to-live is a rule worth testing."""

    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


def _store(
    *,
    limit: int = DEFAULT_PAIR_LIMIT,
    ttl_seconds: float = DEFAULT_TTL_SECONDS,
    clock: Callable[[], datetime] | None = None,
) -> ShadowPairs:
    """A store that reads this file's clock, so a frozen pair never ages out of the window.

    The pairs here are drawn at ``NOW``, one fixed moment, and the store forgets a pair a day after
    it was drawn. Left on its default clock the store would compare that moment with the day the
    suite happens to run, which made this file pass while the real date was still inside the day
    after the fixture and expire every pair once it was not. A test that moves time by hand passes
    its own ``Clock`` instead.
    """
    return ShadowPairs(
        limit=limit,
        ttl_seconds=ttl_seconds,
        clock=clock if clock is not None else (lambda: NOW),
    )


def _offer(store: ShadowPairs, pair: ShadowPair, agent: Agent) -> str:
    return asyncio.run(store.offer(pair, agent))


def test_a_drawn_pair_is_kept_with_the_exact_request_the_api_saw() -> None:
    # H01: the pair is the frozen value, not a re-built question, so "same input, shape and
    # labels" is identity rather than a claim the local leg could quietly break.
    async def scenario() -> None:
        agent = SlowAgent()
        store = _store()
        pair = _pair()
        assert await store.offer(pair, agent) == STORED
        agent.release.set()
        await store.idle()
        assert agent.seen == [pair.request]
        assert agent.seen[0] is pair.request
        assert store.collected() == 1
        (record,) = store.records()
        assert record.pair is pair
        assert record.local_text == "from the local"
        assert record.settled

    asyncio.run(scenario())


def test_a_private_pair_is_refused_rather_than_sent_out_as_a_comparison() -> None:
    # S04: the local leg is the pair's own request, so the labels the request was drawn with are
    # what the engine's clearance is checked against — never a name like "comparison" or
    # "diagnostic" that would let the same words out under a softer one. A refused pair settles as
    # a failure, not as an answer, and nothing reaches the engine behind the check.
    async def scenario() -> None:
        inner = SlowAgent()
        # Released up front: the refusal must happen before the agent is asked, so if a relabelled
        # request ever reached it the run would answer and the assertions below would say so
        # instead of hanging on a wait this test never ends.
        inner.release.set()
        store = _store()
        private = replace(_request("what did I spend?"), sensitivity=frozenset({"financial"}))
        pair = _pair(request=private)
        cloud = ClearedAgent(inner, EngineTrust.of(TrustLevel.CLOUD))
        assert await store.offer(pair, cloud) == STORED
        await store.idle()
        (record,) = store.records()
        assert record.failure == "NotClearedError"
        assert record.local_text is None
        assert inner.seen == [], "a refused shadow never reaches the engine"
        assert record.pair.request is private, "the pair keeps the request it was drawn with"
        assert record.pair.request.sensitivity == frozenset({"financial"})
        assert store.counts().answered == 0

        # The same request with an engine that may see financial data is asked normally, and what
        # it is asked is that same frozen value — the labels are what decided, not the store.
        allowed = SlowAgent()
        local = ClearedAgent(allowed, EngineTrust.of(TrustLevel.LOCAL))
        allowed.release.set()
        second = _pair("req-2", request=private)
        assert await store.offer(second, local) == STORED
        await store.idle()
        assert allowed.seen == [private]
        assert allowed.seen[0] is private

    asyncio.run(scenario())


def test_the_foreground_is_not_made_to_wait_for_the_local_leg() -> None:
    # H02: offer returns while the local run is still going, which is what keeps a reply inside
    # its 30 seconds even when the model is slow.
    async def scenario() -> None:
        agent = SlowAgent()
        store = _store()
        assert await store.offer(_pair(), agent) == STORED
        # The offer has returned and the run has not: the reply is not behind it.
        assert not store.records()[0].settled
        assert store.busy
        agent.release.set()
        await store.idle()
        assert store.records()[0].settled
        assert not store.busy

    asyncio.run(scenario())


def test_a_second_offer_while_one_runs_is_skipped_rather_than_queued() -> None:
    # H02: a queue of pending shadows would only grow into work nobody asked for, so the second
    # offer is dropped and counted instead (busy_skips).
    async def scenario() -> None:
        first, second = SlowAgent(), SlowAgent()
        store = _store()
        assert await store.offer(_pair("req-1"), first) == STORED
        await first.started.wait()
        assert await store.offer(_pair("req-2"), second) == BUSY
        assert second.seen == []
        assert store.counts().busy_skips == 1
        assert store.collected() == 1
        first.release.set()
        await store.idle()

    asyncio.run(scenario())


def test_one_request_never_becomes_two_pairs() -> None:
    # H10: two records of one request would weigh twice in any average computed from them.
    async def scenario() -> None:
        agent = SlowAgent()
        store = _store()
        assert await store.offer(_pair("req-1"), agent) == STORED
        agent.release.set()
        await store.idle()
        agent.release.clear()
        assert await store.offer(_pair("req-1"), agent) == DUPLICATE
        assert store.counts().duplicates == 1
        assert store.collected() == 1

    asyncio.run(scenario())


def test_a_full_store_drops_the_oldest_pair_and_says_so() -> None:
    # H08: bounded in memory, with a count, so "why is this sample missing" has an answer.
    async def scenario() -> None:
        agent = SlowAgent()
        store = _store(limit=2)
        for index, request_id in enumerate(("req-1", "req-2")):
            agent.release.set()
            assert await store.offer(_pair(request_id), agent) == STORED
            await store.idle()
            agent.release.clear()
            assert index >= 0
        assert [record.pair.request_id for record in store.records()] == ["req-1", "req-2"]

        agent.release.set()
        assert await store.offer(_pair("req-3"), agent) == STORED
        await store.idle()
        assert [record.pair.request_id for record in store.records()] == ["req-2", "req-3"]
        assert store.counts().dropped == 1

    asyncio.run(scenario())


def test_a_pair_is_forgotten_when_it_outlives_its_day() -> None:
    # H08: the owner's words are not kept for ever, and the forgetting needs no request to read
    # them — it happens on the next look, because a shadow run is not a store for later.
    async def scenario() -> None:
        clock = Clock()
        agent = SlowAgent()
        store = _store(ttl_seconds=60.0, clock=clock)
        agent.release.set()
        assert await store.offer(_pair("req-1"), agent) == STORED
        await store.idle()
        assert store.collected() == 1
        clock.now = NOW + timedelta(seconds=61)
        assert store.collected() == 0
        assert store.records() == ()
        # Forgotten means forgotten: the same id may be drawn again rather than counted a
        # duplicate of a pair nobody holds.
        agent.release.clear()
        assert await store.offer(_pair("req-1", at=clock.now), agent) == STORED

    asyncio.run(scenario())


def test_the_owners_words_never_reach_a_log(caplog: pytest.LogCaptureFixture) -> None:
    # H08: a log or a crash dump is not a copy of the owner's traffic. The id and the task are
    # routing facts; the question and both answers are not.
    async def scenario() -> None:
        agent = SlowAgent(text="a private answer")
        store = _store()
        with caplog.at_level(logging.DEBUG, logger="ppma.hyper_agent.adapters.agents.shadow_pairs"):
            agent.release.set()
            assert await store.offer(_pair(question="a private question"), agent) == STORED
            await store.idle()

    asyncio.run(scenario())
    logged = caplog.text
    assert "req-1" in logged
    assert "converse.reply" in logged
    assert "a private question" not in logged
    assert "a private answer" not in logged
    assert "from the api" not in logged


def test_a_local_failure_is_recorded_as_a_failure_not_as_an_empty_answer() -> None:
    # H05: "the model broke" must not read as "the model said nothing", or a failed run would
    # teach whatever an empty answer teaches.
    async def scenario() -> None:
        agent = SlowAgent(error=RuntimeError("connection refused"))
        store = _store()
        agent.release.set()
        assert await store.offer(_pair(), agent) == STORED
        await store.idle()
        (record,) = store.records()
        assert record.failure == "RuntimeError"
        assert record.local_text is None
        assert record.settled
        counts = store.counts()
        assert (counts.answered, counts.failed) == (0, 1)

    asyncio.run(scenario())


def test_a_structured_answer_is_an_answer_with_a_verdict_not_a_failure() -> None:
    # §18.2/§18.3: a model that answered correctly in JSON did not fail. Counting it as a failure
    # would make the local target look broken for a reason that belongs to the comparison, so a
    # JSON answer is answered, and the verdict says whether the two objects agree.
    async def scenario() -> None:
        request = AskRequest(
            task="converse.reply",
            instructions="reply",
            question="hello",
            shape=JsonShape(schema={"type": "object"}),
            budget=AskBudget(max_seconds=30),
        )
        agent = SlowAgent(text=None, answered_json={"decision": "yes", "confidence": 0.5})
        store = _store()
        agent.release.set()
        assert (
            await store.offer(
                _pair(request=request, api_json={"confidence": 0.5, "decision": "yes"}), agent
            )
            == STORED
        )
        await store.idle()
        (record,) = store.records()
        assert record.local_text is None
        assert record.failure is None
        assert record.answered
        assert record.verdict is not None
        assert record.verdict.name == EQUIVALENT
        counts = store.counts()
        assert (counts.answered, counts.failed, counts.equivalent) == (1, 0, 1)
        assert counts.uncomparable == 0

    asyncio.run(scenario())


def test_a_structured_answer_that_disagrees_differs_and_never_blames_the_local_engine() -> None:
    # §18.2: "不能默认 API 赢". The two targets disagreed, and nothing in this build may say which
    # of them was right, so the verdict is a difference and the local run is still an answered one.
    async def scenario() -> None:
        request = AskRequest(
            task="converse.reply",
            instructions="reply",
            question="hello",
            shape=OptionsShape(options=("yes", "no")),
            budget=AskBudget(max_seconds=30),
        )
        agent = SlowAgent(text=None, options={"yes": 0.2, "no": 0.8})
        store = _store()
        agent.release.set()
        assert (
            await store.offer(_pair(request=request, api_options={"yes": 0.9, "no": 0.1}), agent)
            == STORED
        )
        await store.idle()
        (record,) = store.records()
        assert record.verdict is not None
        assert record.verdict.name == DIFFERS
        counts = store.counts()
        assert (counts.answered, counts.failed, counts.differs) == (1, 0, 1)

    asyncio.run(scenario())


def test_a_text_pair_is_answered_but_uncomparable_until_a_rubric_exists() -> None:
    # §18.4: the one check available for free text is "both are non-empty", and the doc names it as
    # the thing a first version must not pass off as validation. So the pair is an answered sample
    # and the verdict says the comparison is missing, which is a fact about this build.
    async def scenario() -> None:
        agent = SlowAgent()
        store = _store()
        agent.release.set()
        assert await store.offer(_pair(), agent) == STORED
        await store.idle()
        (record,) = store.records()
        assert record.answered
        assert record.verdict is not None
        assert record.verdict.name == UNCOMPARABLE
        assert record.verdict.reason == REASON_NEEDS_RUBRIC
        counts = store.counts()
        assert (counts.answered, counts.uncomparable) == (1, 1)
        assert counts.verdict_reasons == {REASON_NEEDS_RUBRIC: 1}

    asyncio.run(scenario())


def test_the_three_verdicts_are_counted_apart_so_an_unjudged_pair_is_no_positive() -> None:
    # Q05: "unknown counts as coverage, never as a positive". The verdict layer says so - a pair
    # nothing can judge is `uncomparable` with a reason - but the diagnostics block is the thing
    # readers and the owner's screen actually publish, and there `equivalent` is the positive
    # number. One store holding all three kinds is the only shape that can catch a counter which
    # folds the unjudged pairs into the agreed ones: with one pair of each kind, `equivalent` can
    # only read 1 if the verdicts are counted apart, and the three numbers have to add up to the
    # number of verdicts rather than to more.
    async def scenario() -> None:
        store = _store()
        agree = SlowAgent(text=None, answered_json={"decision": "yes", "confidence": 0.5})
        agree.release.set()
        assert (
            await store.offer(
                _pair(
                    "req-agree",
                    request=AskRequest(
                        task="converse.reply",
                        instructions="reply",
                        question="hello",
                        shape=JsonShape(schema={"type": "object"}),
                        budget=AskBudget(max_seconds=30),
                    ),
                    api_json={"confidence": 0.5, "decision": "yes"},
                ),
                agree,
            )
            == STORED
        )
        await store.idle()
        disagree = SlowAgent(text=None, options={"yes": 0.2, "no": 0.8})
        disagree.release.set()
        assert (
            await store.offer(
                _pair(
                    "req-disagree",
                    request=AskRequest(
                        task="converse.reply",
                        instructions="reply",
                        question="hello",
                        shape=OptionsShape(options=("yes", "no")),
                        budget=AskBudget(max_seconds=30),
                    ),
                    api_options={"yes": 0.9, "no": 0.1},
                ),
                disagree,
            )
            == STORED
        )
        await store.idle()
        unjudged = SlowAgent()
        unjudged.release.set()
        assert await store.offer(_pair("req-unjudged"), unjudged) == STORED
        await store.idle()

        counts = store.counts()
        assert (counts.equivalent, counts.differs) == (1, 1), "each verdict keeps its own counter"
        assert counts.uncomparable == 1, "the unjudged pair is coverage, not agreement"
        assert counts.answered == 3, "all three answered; only one of them agreed"
        assert counts.equivalent + counts.differs + counts.uncomparable == counts.settled
        assert counts.verdict_reasons == {REASON_NEEDS_RUBRIC: 1}

    asyncio.run(scenario())


def test_an_answer_with_nothing_in_it_is_still_a_failure() -> None:
    # H05: an answer whose every shape field is empty is a failure, not an empty answer, and it has
    # no verdict because there is nothing to compare.
    async def scenario() -> None:
        agent = SlowAgent(text=None)
        store = _store()
        agent.release.set()
        assert await store.offer(_pair(), agent) == STORED
        await store.idle()
        (record,) = store.records()
        assert record.failure == "answered with nothing"
        assert not record.answered
        assert record.verdict is None
        assert store.counts().answered == 0

    asyncio.run(scenario())


def test_turning_the_switch_off_cancels_the_run_that_is_already_going() -> None:
    # §8.2/H08: "stop" stops the shadow work, not just the next offer. The pair is dropped too,
    # because it belongs to a configuration the owner has just left.
    async def scenario() -> None:
        agent = SlowAgent()
        store = _store()
        assert await store.offer(_pair(), agent) == STORED
        await agent.started.wait()
        await store.stop()
        assert not store.busy
        assert store.records() == ()
        assert store.collected() == 0
        # Not final: the owner may switch it back on in the same session.
        agent.release.set()
        assert await store.offer(_pair("req-2"), agent) == STORED

    asyncio.run(scenario())


def test_after_a_close_nothing_new_starts() -> None:
    # H08: the process is leaving, so nothing outlives it — no task, no held pair, no new offer.
    async def scenario() -> None:
        agent = SlowAgent()
        store = _store()
        assert await store.offer(_pair(), agent) == STORED
        await agent.started.wait()
        await store.close()
        assert store.records() == ()
        assert await store.offer(_pair("req-2"), agent) == CLOSED
        assert store.counts().closed_skips == 1

    asyncio.run(scenario())


def test_a_request_the_router_never_offered_is_counted_with_its_reason() -> None:
    # H03/H05: without a denominator "no pairs answered" cannot be told from "no pairs drawn".
    store = _store()
    store.note_skip("switched-off")
    store.note_skip("switched-off")
    store.note_skip("no-local")
    counts = store.counts()
    assert counts.skips == {"switched-off": 2, "no-local": 1}
    assert counts.stored == 0, "a skipped request is not a pair"
    assert counts.held == 0


def test_the_store_counts_a_pair_it_kept_even_after_it_is_dropped() -> None:
    # H03: "stored" is what was sampled; "held" is what survives. Coverage needs the first.
    async def scenario() -> None:
        agent = SlowAgent()
        store = _store(limit=1)
        for request_id in ("req-1", "req-2"):
            agent.release.set()
            assert await store.offer(_pair(request_id), agent) == STORED
            await store.idle()
            agent.release.clear()
        counts = store.counts()
        assert (counts.stored, counts.held, counts.dropped) == (2, 1, 1)

    asyncio.run(scenario())


def test_a_pair_is_pending_until_its_local_run_ends() -> None:
    # H03: pending is not settled; a report that showed only settled pairs would understate work.
    async def scenario() -> None:
        agent = SlowAgent()
        store = _store()
        assert await store.offer(_pair(), agent) == STORED
        counts = store.counts()
        assert (counts.pending, counts.settled) == (1, 0)
        agent.release.set()
        await store.idle()
        counts = store.counts()
        assert (counts.pending, counts.settled) == (0, 1)

    asyncio.run(scenario())


def test_a_reader_sees_the_same_counts_as_the_store() -> None:
    # H03: the counts are what a card or a report can say about coverage; nothing here is content.
    async def scenario() -> None:
        agent = SlowAgent()
        store = _store()
        agent.release.set()
        assert await store.offer(_pair(), agent) == STORED
        await store.idle()
        counts = store.counts()
        assert (counts.held, counts.settled, counts.answered, counts.failed) == (1, 1, 1, 0)
        assert store.collected() == counts.held

    asyncio.run(scenario())


def test_a_settled_run_counts_what_it_spent() -> None:
    # B08: the local leg reports its own tokens, and the store keeps them as the comparison's
    # price on this machine — never folded into the reply the API already answered.
    async def scenario() -> None:
        agent = SlowAgent(usage=Usage(input_tokens=11, output_tokens=7))
        store = _store()
        agent.release.set()
        assert await store.offer(_pair(), agent) == STORED
        await store.idle()
        counts = store.counts()
        assert (counts.local_input_tokens, counts.local_output_tokens) == (11, 7)
        assert (counts.costed, counts.uncosted) == (1, 0)
        # The pair carries its own price too, so a comparison can read one run's cost without
        # summing a store that may have forgotten its neighbours since.
        assert store.records()[0].local_usage == Usage(input_tokens=11, output_tokens=7)

    asyncio.run(scenario())


def test_two_runs_add_up_and_one_request_cannot_be_charged_twice() -> None:
    # B08 with H10: a re-draw of a request that already has a pair spends nothing, because no
    # second run happens; a total that grew on a duplicate would double-count one request.
    async def scenario() -> None:
        agent = SlowAgent(usage=Usage(input_tokens=5, output_tokens=2))
        store = _store()
        for request_id in ("req-1", "req-2"):
            agent.release.set()
            assert await store.offer(_pair(request_id), agent) == STORED
            await store.idle()
            agent.release.clear()
        before = store.counts()
        assert await store.offer(_pair("req-2"), agent) == DUPLICATE
        after = store.counts()
        assert (before.local_input_tokens, before.local_output_tokens) == (10, 4)
        assert (after.local_input_tokens, after.local_output_tokens) == (10, 4)
        assert after.costed == 2

    asyncio.run(scenario())


def test_a_failed_run_is_counted_as_unknown_and_not_as_free() -> None:
    # B07: a leg that broke reported nothing about what it burned, so it is counted as uncosted.
    # Reading that silence as zero would let a run that spent tokens lower the average.
    async def scenario() -> None:
        agent = SlowAgent(error=TimeoutError())
        store = _store()
        agent.release.set()
        assert await store.offer(_pair(), agent) == STORED
        await store.idle()
        counts = store.counts()
        assert (counts.failed, counts.answered) == (1, 0)
        assert (counts.costed, counts.uncosted) == (0, 1)
        assert (counts.local_input_tokens, counts.local_output_tokens) == (0, 0)

    asyncio.run(scenario())


def test_a_non_text_answer_still_counts_the_tokens_it_burned() -> None:
    # H05 with B08: an answer this slice cannot compare is still a run the machine paid for, so
    # the comparison count stays honest even though the pair can never be scored.
    async def scenario() -> None:
        agent = SlowAgent(text=None, usage=Usage(input_tokens=30, output_tokens=9))
        store = _store()
        agent.release.set()
        assert await store.offer(_pair(), agent) == STORED
        await store.idle()
        counts = store.counts()
        assert (counts.answered, counts.failed) == (0, 1)
        assert (counts.local_input_tokens, counts.local_output_tokens) == (30, 9)
        assert (counts.costed, counts.uncosted) == (1, 0)

    asyncio.run(scenario())


def test_forgetting_the_pairs_keeps_what_the_comparison_already_cost() -> None:
    # B08: the words go when the switch is turned off (§8.2), but the spend is a fact about the
    # machine and stays counted; a store that reset it would make every session look free.
    async def scenario() -> None:
        agent = SlowAgent(usage=Usage(input_tokens=8, output_tokens=3))
        store = _store()
        agent.release.set()
        assert await store.offer(_pair(), agent) == STORED
        await store.idle()
        await store.stop()
        counts = store.counts()
        assert (counts.held, counts.answered) == (0, 0)
        assert (counts.local_input_tokens, counts.local_output_tokens) == (8, 3)
        assert counts.costed == 1

    asyncio.run(scenario())


def test_the_spend_is_late_so_a_reply_is_never_held_back_for_it() -> None:
    # H02 with B08: the offer has already returned when the local leg is still running, so at the
    # moment the owner's reply exists the comparison has not been charged yet — the count appears
    # only when the shadow settles, which is why it can never inflate the reply it shadows.
    async def scenario() -> None:
        agent = SlowAgent(usage=Usage(input_tokens=4, output_tokens=4))
        store = _store()
        assert await store.offer(_pair(), agent) == STORED
        await agent.started.wait()
        during = store.counts()
        assert (during.costed, during.uncosted) == (0, 0)
        assert (during.local_input_tokens, during.local_output_tokens) == (0, 0)
        agent.release.set()
        await store.idle()
        after = store.counts()
        assert (after.local_input_tokens, after.local_output_tokens) == (4, 4)
        assert after.costed == 1

    asyncio.run(scenario())


def test_a_daemon_that_reports_a_negative_count_cannot_refund_the_others() -> None:
    # B08: the totals are a floor on what was spent. A broken daemon reporting -100 must not be
    # able to spend down the tokens a good run already cost.
    async def scenario() -> None:
        store = _store()
        good = SlowAgent(usage=Usage(input_tokens=10, output_tokens=2))
        bad = SlowAgent(usage=Usage(input_tokens=-100, output_tokens=-100))
        for request_id, agent in (("req-1", good), ("req-2", bad)):
            agent.release.set()
            assert await store.offer(_pair(request_id), agent) == STORED
            await store.idle()
        counts = store.counts()
        assert (counts.local_input_tokens, counts.local_output_tokens) == (10, 2)
        assert (counts.costed, counts.uncosted) == (2, 0)

    asyncio.run(scenario())


def test_an_engine_is_named_short_enough_to_sit_beside_a_number() -> None:
    # H10: a count is a claim about a model, so the row has to say which one. The digest is cut to
    # twelve characters for the same reason the install record shows short hashes: enough to tell
    # two builds of the same tag apart, not sixty-four characters for a reader to compare by eye.
    assert EngineIdentity(provider="ollama", model="qwen3:4b").key == "ollama/qwen3:4b"
    pinned = EngineIdentity(provider="ollama", model="qwen3:4b", digest="a" * 64)
    assert pinned.key == f"ollama/qwen3:4b@{'a' * 12}"


def test_an_engine_with_no_model_name_says_so_instead_of_borrowing_one() -> None:
    # E04: an attached runtime the owner started may answer without ever telling PPMA its model.
    # "unstated" is a fact about this build; an empty string would read as a model with no name,
    # and a name filled in from whatever is bound now would attribute an old pair to a new model.
    assert EngineIdentity(provider="ollama").key == "ollama/unstated"
    assert EngineIdentity(provider="ollama", model="").key == "ollama/unstated"


def test_pairs_from_two_local_models_are_counted_apart() -> None:
    # H10/E04: swapping the model leaves the old pairs as evidence about an engine that is no
    # longer installed. Blending them into one number would be exactly the inheritance E04
    # forbids, so each engine keeps its own row and the rows still account for every settled pair.
    async def scenario() -> None:
        store = _store()
        engines = (
            EngineIdentity(provider="ollama", model="llama3.2:3b"),
            EngineIdentity(provider="ollama", model="qwen3:4b", digest="f" * 64),
        )
        for index, engine in enumerate(engines):
            agent = SlowAgent()
            agent.release.set()
            assert await store.offer(_pair(f"req-{index}", local_engine=engine), agent) == STORED
            await store.idle()
        counts = store.counts()
        assert counts.by_local_model == {
            "ollama/llama3.2:3b": 1,
            f"ollama/qwen3:4b@{'f' * 12}": 1,
        }
        assert sum(counts.by_local_model.values()) == counts.settled == 2

    asyncio.run(scenario())


def test_a_pair_that_names_no_engine_is_its_own_row_not_spread_across_models() -> None:
    # E04: a pair kept before this build stamped pairs says nothing about which model answered it.
    # Counting it as unknown keeps the total honest; putting it in a model's row would credit that
    # model with a sample it may not have produced.
    async def scenario() -> None:
        store = _store()
        engine = EngineIdentity(provider="ollama", model="qwen3:4b")
        for request_id, named in (("req-1", None), ("req-2", engine)):
            agent = SlowAgent()
            agent.release.set()
            assert await store.offer(_pair(request_id, local_engine=named), agent) == STORED
            await store.idle()
        counts = store.counts()
        assert counts.by_local_model == {"ollama/qwen3:4b": 1, UNSTATED_ENGINE: 1}
        assert sum(counts.by_local_model.values()) == counts.settled == 2

    asyncio.run(scenario())


def test_a_failed_run_stays_in_the_row_of_the_engine_that_broke() -> None:
    # H05/E04: the worst rows of any comparison are the runs that never answered, so a failure is
    # evidence about its engine rather than a gap in it. Counting only answered runs would make an
    # engine that breaks half the time look sampled as often as one that never does.
    async def scenario() -> None:
        store = _store()
        engine = EngineIdentity(provider="ollama", model="llama3.2:3b")
        agent = SlowAgent(error=RuntimeError("connection refused"))
        agent.release.set()
        assert await store.offer(_pair(local_engine=engine), agent) == STORED
        await store.idle()
        counts = store.counts()
        assert (counts.answered, counts.failed) == (0, 1)
        assert counts.by_local_model == {"ollama/llama3.2:3b": 1}

    asyncio.run(scenario())


def test_a_dropped_pair_takes_its_engine_row_with_it() -> None:
    # H08/H10: the store is bounded, so a pair the bound throws away may not leave a row behind:
    # that would attribute a sample to a model for evidence no longer held.
    async def scenario() -> None:
        store = _store(limit=1)
        for request_id, model in (("req-1", "llama3.2:3b"), ("req-2", "qwen3:4b")):
            agent = SlowAgent()
            agent.release.set()
            pair = _pair(request_id, local_engine=EngineIdentity(provider="ollama", model=model))
            assert await store.offer(pair, agent) == STORED
            await store.idle()
        counts = store.counts()
        assert (counts.held, counts.dropped) == (1, 1)
        assert counts.by_local_model == {"ollama/qwen3:4b": 1}

    asyncio.run(scenario())


def test_two_spaces_that_name_a_request_the_same_way_are_two_cases() -> None:
    # A06: an adapter names a request by its session, and a session outlives the space a turn
    # happened in. Keying a pair by that name alone would make the second space's request a
    # duplicate of the first's and drop it — one space's case counted twice and the other's never —
    # so the space is part of what makes two pairs one case (§18.3, H10).
    async def scenario() -> None:
        store = _store()
        for space in ("thesis", "home"):
            agent = SlowAgent()
            agent.release.set()
            pair = _pair("session-7", request=replace(_request(), space=space))
            assert await store.offer(pair, agent) == STORED
            await store.idle()
        counts = store.counts()
        assert counts.duplicates == 0, "a reused request name is not a duplicate across spaces"
        assert counts.by_space == {"home": 1, "thesis": 1}
        assert sum(counts.by_space.values()) == counts.settled == 2

        # Within one space the old rule still holds: the same request twice is one pair, and the
        # deduplication now says which space it was a repeat in.
        agent = SlowAgent()
        agent.release.set()
        again = _pair("session-7", request=replace(_request(), space="home"))
        assert await store.offer(again, agent) == DUPLICATE
        assert store.counts().duplicates == 1

    asyncio.run(scenario())


def test_a_run_in_one_space_does_not_consume_another_spaces_case() -> None:
    # A06, H02: only one local run goes at a time, so a turn in a second space is turned away as
    # busy rather than queued. That skip must leave the second space's request free: a skip is not
    # a case, and recording its id would lose that space's turn for good while counting it against
    # the space that was already running.
    async def scenario() -> tuple[str, str, dict[str, int], int]:
        store = _store()
        held = SlowAgent()
        thesis = _pair("session-7", request=replace(_request(), space="thesis"))
        assert await store.offer(thesis, held) == STORED
        home = _pair("session-7", request=replace(_request(), space="home"))
        skipped = await store.offer(home, SlowAgent())
        held.release.set()
        await store.idle()

        # The same turn, once the other space's run is done: stored, not a duplicate of it.
        after = SlowAgent()
        after.release.set()
        again = await store.offer(home, after)
        await store.idle()
        counts = store.counts()
        return skipped, again, counts.by_space, counts.duplicates

    skipped, again, by_space, duplicates = asyncio.run(scenario())
    assert skipped == BUSY, "the second space was turned away, not queued behind the first"
    assert again == STORED, "the skip consumed nothing: that space's case is still its own"
    assert by_space == {"home": 1, "thesis": 1}
    assert duplicates == 0


def test_a_pair_answers_only_the_space_it_was_drawn_in() -> None:
    # A06, §18.3: a turn's pair is that space's private sample. Two spaces can produce the very
    # same request — an empty surface and the same words is a real case — and the pair from one of
    # them is not an answer to the other's ask, so promotion never finds it there.
    async def scenario() -> tuple[bool, bool, bool]:
        store = _store()
        agent = SlowAgent()
        agent.release.set()
        pair = _pair("req-1", request=replace(_request(), space="thesis"))
        assert await store.offer(pair, agent) == STORED
        await store.idle()
        other = store.shadow_for(replace(_request(), space="home"), policy_version="")
        same = store.shadow_for(replace(_request(), space="thesis"), policy_version="")
        unstated = store.shadow_for(_request(), policy_version="")
        return other is not None, same is not None, unstated is not None

    in_the_other_space, in_its_own_space, with_no_space = asyncio.run(scenario())
    assert (in_the_other_space, in_its_own_space, with_no_space) == (False, True, False)


def test_a_pair_with_no_space_is_not_a_named_spaces_sample() -> None:
    # A06: "no space stated" is a fact about the ask, not a wildcard. A pair drawn from an ask that
    # named none may only answer another ask that named none, or a reply in the first space that
    # does name itself would publish words collected somewhere else.
    async def scenario() -> tuple[bool, bool]:
        store = _store()
        agent = SlowAgent()
        agent.release.set()
        assert await store.offer(_pair("req-1", request=_request()), agent) == STORED
        await store.idle()
        named = store.shadow_for(replace(_request(), space="thesis"), policy_version="")
        unnamed = store.shadow_for(_request(), policy_version="")
        return named is not None, unnamed is not None

    found_in_a_named_space, found_by_an_unnamed_ask = asyncio.run(scenario())
    assert (found_in_a_named_space, found_by_an_unnamed_ask) == (False, True)


def test_the_space_is_not_part_of_the_replay_key() -> None:
    # A06: the space is routing metadata, not prompt material. If it were folded into the replay
    # key, every recorded answer for those words would stop matching — a cassette identity is about
    # what the model was asked, and the model is never told the space (see ``AskRequest.space``).
    stated = replace(_request(), space="thesis")
    assert ask_request_key(stated) == ask_request_key(_request())
