"""#773 §13 point 7: a shadow the API's failure may use, without a second local send.

The case this file exists for is the one the doc calls promotion. With the API preferred, its
failure leaves one qualified backup: the local shadow already running — or already finished — for
the *same* version, input and labels. Asking the local engine again would send one question twice,
so the run is promoted into the reply instead.

The §20 cases this file carries by name: R15 (an API failure with a local shadow for the same
request in flight promotes that run and never sends local twice), R16 (a shadow that has already
failed counts as the local target tried, so it is not re-run and the switch limit is not reset),
and B09 (a promoted run is one physical request: it is counted once, in the foreground's ledger,
and the part of the learning spend a reply consumed is kept apart from the rest).

Offline: the local leg is a stand-in, so "one physical send" is the number of times it was asked.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.shadow_pairs import STORED, ShadowPairs
from ppma.hyper_agent.ports.ask import Agent, AskAnswer, AskRequest, JsonShape
from ppma.hyper_agent.ports.errors import TransientInferenceError
from ppma.hyper_agent.ports.settings import (
    LocalEngineView,
    RoutingSettings,
    RoutingView,
    ShadowSettings,
)
from ppma.hyper_agent.ports.shadow_pair import ShadowPair, ShadowRecord
from ppma.hyper_agent.ports.types import Usage
from tests.hyper_agent.adapters.agents.test_local_router import (
    NOW,
    Clock,
    Leg,
    Spends,
    _ask,
    _router,
)

POLICY = "p-2026-10-24"


class NamedLeg(Leg):
    """A leg that also names its request and reports a spend, which a pair has to carry."""

    def __init__(
        self,
        label: str,
        *,
        error: BaseException | None = None,
        request_id: str | None = None,
        usage: Usage | None = None,
    ) -> None:
        super().__init__(label, error=error)
        self.request_id = request_id
        self.usage = usage or Usage()

    async def ask(self, request: AskRequest) -> AskAnswer:
        answer = await super().ask(request)
        return replace(
            answer,
            usage=self.usage,
            provenance=replace(answer.provenance, request_id=self.request_id),
        )


class Held(NamedLeg):
    """A local leg that does not answer until the test lets it, so a run is in flight.

    ``started`` counts the sends that reached the engine even while they are still blocked, which
    is what "one physical local request" means when nothing has answered yet.
    """

    def __init__(self, label: str, **kwargs: object) -> None:
        super().__init__(label, **kwargs)  # type: ignore[arg-type]
        self.release = asyncio.Event()
        self.started = 0

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.started += 1
        await self.release.wait()
        return await super().ask(request)


class JsonLeg(NamedLeg):
    """A leg that answers in the JSON shape, so a pair is two objects rather than two texts."""

    async def ask(self, request: AskRequest) -> AskAnswer:
        answer = await super().ask(request)
        return replace(answer, text=None, json={"decision": "approve"})


def _view(*, policy_version: str = POLICY, strictness: int = 99) -> RoutingView:
    """The API preferred, every request sampled, under a named policy version."""
    return RoutingView(
        settings=RoutingSettings(
            enabled=True,
            strictness=strictness,
            interactive_deadline_seconds=30.0,
            policy_version=policy_version,
            shadow=ShadowSettings(enabled=True, warmup_sample_rate=1.0, steady_sample_rate=1.0),
        ),
        local=LocalEngineView(
            deployment_mode="external",
            base_url="http://127.0.0.1:11434/v1",
            model="qwen3:4b",
        ),
        api_ready=True,
    )


def _run[T](scenario: Coroutine[Any, Any, T]) -> T:
    """Run one scenario to completion: the store's shadow run is a task in the same loop."""
    return asyncio.run(scenario)


def test_an_api_failure_takes_the_shadow_that_already_answered() -> None:
    # R15, B09: the pair was drawn when the API answered; the API then fails on a retry of the same
    # question and the finished local run answers, so the local engine is asked exactly once.
    async def scenario() -> tuple[AskAnswer, list[int], AskAnswer]:
        api = NamedLeg("api", request_id="call-1")
        local = NamedLeg("local", usage=Usage(input_tokens=7, output_tokens=3))
        store = ShadowPairs(clock=Clock())
        router = _router(api, local, _view(), shadow=store)
        request = _ask()
        first = await router.ask(request)
        await store.idle()
        # A retry carries a new deadline for the same words: the clock is not part of the identity.
        retry = replace(request, deadline=NOW + timedelta(seconds=20))
        api.error = TransientInferenceError("the API is down")
        answer = await router.ask(retry)
        return first, [len(api.seen), len(local.seen)], answer

    first, sends, answer = _run(scenario())
    assert first.provenance.adapter == "api"
    assert sends == [2, 1], "one physical local send: the run that was already made"
    assert answer.text == "from local"
    assert answer.provenance.adapter == "local", "the winner names the engine that answered"
    assert answer.provenance.model == "local"


def test_the_promoted_spend_enters_the_reply_once_and_is_kept_apart() -> None:
    # B09: the same physical run is charged once, to the reply, and the store reports which part of
    # what its local legs spent was used by a reply (line 452).
    async def scenario() -> tuple[AskAnswer, Usage, int, int]:
        api = NamedLeg("api", request_id="call-1")
        local = NamedLeg("local", usage=Usage(input_tokens=7, output_tokens=3))
        store = ShadowPairs(clock=Clock())
        router = _router(api, local, _view(), shadow=store)
        request = _ask()
        await router.ask(request)
        await store.idle()
        api.error = TransientInferenceError("the API is down")
        answer = await router.ask(request)
        counts = store.counts()
        return answer, answer.usage, counts.promoted, counts.promoted_input_tokens

    _answer, usage, promoted, promoted_input = _run(scenario())
    assert usage == Usage(input_tokens=7, output_tokens=3), "the reply reports the run's own spend"
    assert promoted == 1
    assert promoted_input == 7


def test_a_shadow_still_running_is_waited_for_instead_of_asked_again() -> None:
    # R15, the in-flight half: the API fails while the pair's local run is still going, so the reply
    # waits for that run within the remaining slice rather than starting a second one.
    async def scenario() -> tuple[AskAnswer, list[int]]:
        api = NamedLeg("api", request_id="call-1")
        local = Held("local", usage=Usage(input_tokens=5, output_tokens=2))
        store = ShadowPairs(clock=Clock())
        router = _router(api, local, _view(), shadow=store)
        request = _ask()
        await router.ask(request)
        assert store.busy, "the shadow is still in flight"
        api.error = TransientInferenceError("the API is down")
        pending = asyncio.create_task(router.ask(request))
        await asyncio.sleep(0.01)
        local.release.set()
        answer = await pending
        return answer, [len(api.seen), len(local.seen)]

    answer, sends = _run(scenario())
    assert answer.provenance.adapter == "local"
    assert sends == [2, 1], "the running run is the backup; no second local send"


def test_a_shadow_that_failed_is_not_run_again() -> None:
    # R16: the local target counts as tried, so the reply ends with the API's failure instead of
    # sending the question to an engine that just failed on it.
    async def scenario() -> list[int]:
        api = NamedLeg("api", request_id="call-1")
        local = NamedLeg("local", error=TransientInferenceError("the model is unloaded"))
        store = ShadowPairs(clock=Clock())
        router = _router(api, local, _view(), shadow=store)
        request = _ask()
        await router.ask(request)
        await store.idle()
        assert store.counts().failed == 1
        api.error = TransientInferenceError("the API is down")
        with pytest.raises(TransientInferenceError):
            await router.ask(request)
        return [len(api.seen), len(local.seen)]

    assert _run(scenario()) == [2, 1], "a failed shadow is not a reason to ask local again"


def test_a_structured_shadow_answer_is_still_the_local_target_tried() -> None:
    # §18.2 decided that a JSON answer is a compared answer rather than a failure (H05), so the
    # pair is now "answered" — and an answered pair is exactly what §13 point 7 calls the local
    # target already tried. It cannot be promoted (the reply path rebuilds a text answer), so the
    # reply ends with the API's failure instead of sending the same question to local twice.
    async def scenario() -> tuple[list[int], tuple[int, int, int]]:
        api = JsonLeg("api", request_id="call-1")
        local = JsonLeg("local", usage=Usage(input_tokens=7, output_tokens=3))
        store = ShadowPairs(clock=Clock())
        router = _router(api, local, _view(), shadow=store)
        request = replace(_ask(), shape=JsonShape(schema={"type": "object"}))
        await router.ask(request)
        await store.idle()
        counts = store.counts()
        api.error = TransientInferenceError("the API is down")
        with pytest.raises(TransientInferenceError):
            await router.ask(request)
        return [len(api.seen), len(local.seen)], (counts.answered, counts.failed, counts.equivalent)

    sends, counted = _run(scenario())
    assert sends == [2, 1], "a structured shadow is not a reason to ask local again"
    assert counted == (1, 0, 1), "the local engine answered the same object, not a failure"


def test_a_pair_drawn_under_another_policy_is_not_promoted() -> None:
    # §13 point 7 says "the same version": a policy change makes the pair a different ask, so the
    # ordinary switch to local happens instead of reusing it.
    async def scenario() -> list[int]:
        api = NamedLeg("api", request_id="call-1")
        local = NamedLeg("local", usage=Usage(input_tokens=7, output_tokens=3))
        store = ShadowPairs(clock=Clock())
        request = _ask()
        await _router(api, local, _view(policy_version="p-1"), shadow=store).ask(request)
        await store.idle()
        api.error = TransientInferenceError("the API is down")
        answer = await _router(api, local, _view(policy_version="p-2"), shadow=store).ask(request)
        assert answer.provenance.adapter == "local"
        return [len(api.seen), len(local.seen)]

    assert _run(scenario()) == [2, 2], "one shadow run and one ordinary backup"


def test_a_question_with_other_words_is_not_served_by_the_pair() -> None:
    # The other half of "the same input and labels": a different question never matches a pair.
    async def scenario() -> list[int]:
        api = NamedLeg("api", request_id="call-1")
        local = NamedLeg("local", usage=Usage(input_tokens=7, output_tokens=3))
        store = ShadowPairs(clock=Clock())
        router = _router(api, local, _view(), shadow=store)
        await router.ask(_ask())
        await store.idle()
        api.error = TransientInferenceError("the API is down")
        other = replace(_ask(), question="what did I say last time?")
        answer = await router.ask(other)
        assert answer.provenance.adapter == "local"
        return [len(api.seen), len(local.seen)]

    assert _run(scenario()) == [2, 2], "another question is asked, not answered from the pair"


def test_a_pair_answers_the_space_it_was_drawn_in_and_no_other() -> None:
    # A06 (§18.3 "different users/spaces are by default not mixed"): a pair is a private sample of
    # the space its turn happened in. An API failure on a turn in another space is not served by
    # it — that turn's question goes to the local engine as the ordinary backup — while the space
    # the run was made in still promotes it instead of sending the same question twice.
    async def scenario() -> tuple[list[str], list[int], int]:
        api = NamedLeg("api", request_id="call-1")
        local = NamedLeg("local", usage=Usage(input_tokens=7, output_tokens=3))
        store = ShadowPairs(clock=Clock())
        router = _router(api, local, _view(), shadow=store)
        thesis = replace(_ask(), space="thesis")
        await router.ask(thesis)
        await store.idle()
        api.error = TransientInferenceError("the API is down")
        elsewhere = await router.ask(replace(_ask(), space="home"))
        again = await router.ask(thesis)
        adapters = [elsewhere.provenance.adapter, again.provenance.adapter]
        return adapters, [len(api.seen), len(local.seen)], store.counts().promoted

    adapters, sends, promoted = _run(scenario())
    assert adapters == ["local", "local"]
    assert sends == [3, 2], "the other space asked local; the same space reused its own run"
    assert promoted == 1, "one promotion, in the space that made the run"


def test_an_unshadowed_request_still_asks_local_as_the_backup() -> None:
    # The promotion path must not replace the ordinary switch: with no pair at all, local is tried.
    async def scenario() -> tuple[AskAnswer, list[int]]:
        api = NamedLeg("api", error=TransientInferenceError("the API is down"))
        local = NamedLeg("local")
        store = ShadowPairs(clock=Clock())
        router = _router(api, local, _view(), shadow=store)
        answer = await router.ask(_ask())
        return answer, [len(api.seen), len(local.seen)]

    answer, sends = _run(scenario())
    assert answer.provenance.adapter == "local"
    assert sends == [1, 1]


def test_a_shadow_with_no_time_left_to_wait_for_is_not_asked_again_alongside() -> None:
    # The run is still going and the bound leaves no slice to wait in: the reply ends rather than
    # send the same question to the local engine while that run is using it (H02, R15).
    async def scenario() -> list[int]:
        clock = Clock()

        class DelayedFailure(NamedLeg):
            async def ask(self, request: AskRequest) -> AskAnswer:
                if self.error is not None:
                    clock.now += timedelta(seconds=4)
                return await super().ask(request)

        api = DelayedFailure("api", request_id="call-1")
        local = Held("local", usage=Usage(input_tokens=5, output_tokens=2))
        store = ShadowPairs(clock=clock)
        view = _view().model_copy(
            update={
                "settings": _view().settings.model_copy(
                    update={"interactive_deadline_seconds": 10.0}
                )
            }
        )
        router = _router(api, local, view, shadow=store, clock=clock)
        request = _ask()
        await router.ask(request)
        await asyncio.sleep(0)  # Start the already-queued shadow before the foreground retry.
        api.error = TransientInferenceError("the API is down")
        with pytest.raises(TransientInferenceError):
            await router.ask(request)
        return [len(api.seen), local.started]

    assert _run(scenario()) == [2, 1], "only the run already in flight was sent"


class Unwaited:
    """A store holding one unfinished run for the request, and refusing to be waited on.

    ``settle`` is the only place a reply may wait on a shadow, so this double counts it: the point
    of the test below is that the router does not reach it at all when the bound has no slice left
    to wait in. Every other member is here only to satisfy the port.
    """

    def __init__(self, record: ShadowRecord) -> None:
        self._record = record
        self.settle_calls = 0

    async def offer(self, pair: ShadowPair, agent: Agent) -> str:
        raise AssertionError("the request already has its pair; nothing is offered")

    def collected(self) -> int:
        return 1

    def note_skip(self, reason: str) -> None:
        raise AssertionError(f"nothing was skipped: {reason}")

    def shadow_for(self, request: AskRequest, *, policy_version: str) -> ShadowRecord | None:
        return self._record

    async def settle(self, record: ShadowRecord, *, timeout: float) -> ShadowRecord | None:
        self.settle_calls += 1
        return None

    def promote(self, record: ShadowRecord) -> Usage:
        raise AssertionError("a run that never settled cannot answer the reply")


def test_a_shadow_with_no_slice_left_is_not_even_waited_on() -> None:
    # R15 with the bound nearly spent: waiting on the unfinished run would eat the reserve the final
    # answer needs, so the promotion is refused before the wait starts — and the local engine is
    # still not asked the same question twice (§13 point 7). This is the other half of the in-flight
    # case above: that one has a slice to wait in, this one has none.
    async def scenario() -> tuple[list[int], int]:
        clock = Clock()
        api = Spends(
            "api", clock=clock, seconds=4, error=TransientInferenceError("the API is down")
        )
        local = NamedLeg("local")
        record = ShadowRecord(
            pair=ShadowPair(
                request_id="call-1",
                task="converse.reply",
                probability=1.0,
                window="steady",
                created_at=NOW,
                request=_ask(),
                policy_version=POLICY,
            )
        )
        store = Unwaited(record)
        view = _view().model_copy(
            update={
                "settings": _view().settings.model_copy(
                    update={"interactive_deadline_seconds": 10.0}
                )
            }
        )
        router = _router(api, local, view, shadow=store, clock=clock)
        with pytest.raises(TransientInferenceError):
            await router.ask(_ask())
        return [len(api.seen), len(local.seen)], store.settle_calls

    sends, settle_calls = _run(scenario())
    assert sends == [1, 0], "the pair is the local target already tried, so local is not asked"
    assert settle_calls == 0, "no slice to wait in, so the wait is not even started"


def test_settling_gives_up_on_a_run_that_outlives_its_slice_and_still_counts_it() -> None:
    # B08, B09: a run that is not ready in time is not cancelled, not double-counted and not sent
    # again; its spend is counted when it finally settles, on its own late ledger entry.
    async def scenario() -> tuple[ShadowRecord | None, bool, Usage, int, int]:
        local = Held("local", usage=Usage(input_tokens=5, output_tokens=2))
        store = ShadowPairs(clock=Clock())
        pair = ShadowPair(
            request_id="pair-1",
            task="converse.reply",
            probability=1.0,
            window="steady",
            created_at=NOW,
            request=_ask(),
            policy_version=POLICY,
        )
        await store.offer(pair, local)
        (pending,) = store.records()
        settled = await store.settle(pending, timeout=0.01)
        pending_promotion = store.promote(pending)
        local.release.set()
        await store.idle()
        (record,) = store.records()
        counts = store.counts()
        return (
            settled,
            record.settled,
            pending_promotion,
            counts.promoted,
            counts.local_input_tokens,
        )

    settled, settled_after, pending_promotion, promoted, local_input = _run(scenario())
    assert settled is None, "the slice ran out before the run did"
    assert settled_after is True, "the run was left alone and settled on its own"
    assert pending_promotion == Usage(), "a pending record is not promoted"
    assert promoted == 0, "nothing was promoted, so nothing is charged twice"
    assert local_input == 5, "the late run's spend is still counted"


def test_promoting_the_same_run_twice_charges_it_once() -> None:
    # B09: a promoted run is one physical request. A retry of the same question whose API leg
    # failed again finds the same settled pair, so `promote` is handed that one record twice -
    # and the second hand-over must report nothing to charge. Without that, one local run would
    # be counted twice in the learning spend and `promoted_input_tokens` would stop naming the
    # part of it a reply consumed, which is the figure §18.3 line 452 publishes.
    async def scenario() -> tuple[Usage, Usage, int, int]:
        local = NamedLeg("local", usage=Usage(input_tokens=7, output_tokens=3))
        store = ShadowPairs(clock=Clock())
        pair = ShadowPair(
            request_id="pair-1",
            task="converse.reply",
            probability=1.0,
            window="steady",
            created_at=NOW,
            request=_ask(),
            policy_version=POLICY,
        )
        assert await store.offer(pair, local) == STORED
        await store.idle()
        (record,) = store.records()
        first = store.promote(record)
        second = store.promote(record)
        counts = store.counts()
        return first, second, counts.promoted, counts.promoted_input_tokens

    first, second, promoted, promoted_input = _run(scenario())
    assert first == Usage(input_tokens=7, output_tokens=3), "the first hand-over is the run's spend"
    assert second == Usage(), "the same run is not charged a second time"
    assert (promoted, promoted_input) == (1, 7)
