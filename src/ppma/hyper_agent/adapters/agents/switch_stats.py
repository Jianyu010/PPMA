"""Counting how asks were answered and why an engine was abandoned (#773 §16).

The router switches engines, and a switch that leaves no trace is indistinguishable from a
routing bug: the owner cannot tell "the API was down, the local model answered" from "everything
is fine". These counters are that trace, and they are deliberately poor in information — which
engine was tried first, which one answered, how often the other one had to answer instead, how
often the local model was passed over before it was asked at all, and the reason kept for the
latest of those. No request id, task text, label, prompt or answer is stored, so the numbers are
safe to show and cannot reconstruct what was asked.

They are process-local and never persisted: a restart starts from zero, and nothing here feeds a
routing decision — this is a mirror of what happened, not a policy input. The lock is a short
critical section around integer increments; no I/O happens while it is held.
"""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime

from ppma.hyper_agent.ports.ask import AskAnswer
from ppma.hyper_agent.ports.errors import BudgetExhaustedError, NotClearedError
from ppma.hyper_agent.ports.settings import RouteTarget, RoutingCounts, SwitchReason


def reason_for(error: BaseException) -> SwitchReason:
    """The switch reason a failed attempt names, from the error that ended it.

    Ordered from the most specific: a budget or timeout error is about time, a clearance refusal
    is about permission, a socket error is about reachability, and everything else switchable is
    a plain failure. An error the router would not switch on is not passed here.
    """
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, OSError):
        return "unreachable"
    if isinstance(error, NotClearedError):
        return "not-cleared"
    if isinstance(error, BudgetExhaustedError):
        return "out-of-time"
    return "error"


class SwitchStats:
    """One process's counts of routed asks: who answered, and why the other did not."""

    def __init__(self, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._asks = 0
        self._first: Counter[str] = Counter()
        self._answered: Counter[str] = Counter()
        self._switched = 0
        self._not_asked = 0
        self._failed = 0
        self._reasons: Counter[str] = Counter()
        self._last_reason: SwitchReason | None = None
        self._last_at: datetime | None = None
        self._last_latency_ms: int | None = None
        self._local_only_answers = 0
        self._estimated_api_tokens_saved = 0
        self._unestimated_answers = 0

    def record_local_answer(self, answer: AskAnswer) -> None:
        """Estimate the API work a direct local reply replaced, never an actual API bill.

        The caller proves no API attempt was made and an API peer exists. Replays and shadows
        are not savings. A repaired/retried total cannot identify the final answer's own usage,
        so it is counted as unestimated; zero usage defaults are likewise not measured zeroes.
        Local and API tokenizers/cache discounts differ, so the UI must label this an estimate.
        """
        if answer.provenance.adapter.startswith("replay:"):
            return
        tokens = (answer.usage.input_tokens, answer.usage.output_tokens)
        known = (
            answer.calls == 1
            and all(type(value) is int and value >= 0 for value in tokens)
            and sum(tokens) > 0
        )
        with self._lock:
            self._local_only_answers += 1
            if known:
                self._estimated_api_tokens_saved += sum(tokens)
            else:
                self._unestimated_answers += 1

    def savings(self) -> dict[str, int]:
        """Content-free cumulative estimates since this process started; restart resets them."""
        with self._lock:
            return {
                "local_only_answers": self._local_only_answers,
                "estimated_api_tokens_saved": self._estimated_api_tokens_saved,
                "unestimated_answers": self._unestimated_answers,
            }

    def record(
        self,
        *,
        first: RouteTarget,
        answered: RouteTarget | None,
        reason: SwitchReason | None = None,
        not_asked: bool = False,
        latency_ms: int | None = None,
    ) -> None:
        """Count one ask: ``first`` was tried first, ``answered`` answered (``None``: nobody).

        ``reason`` says why the ask did not go to the local model: the failure that ended the first
        attempt, or one of the step-2 filters that kept the local model from being asked at all
        (§20 R13). A filter is recorded although nothing failed: ``first`` is the dial's target
        rather than the engine that was tried, the local one is dropped from the order before the
        bound starts, and the API answering it therefore counts as a switch.

        ``not_asked`` says a filter is what dropped it. It is an argument of its own rather than
        something read off ``reason`` because the two part company when the API then fails: the
        failure is what ``reason`` records, and the filter before it would leave no trace at all.

        ``latency_ms`` is how long this ask took, in whole milliseconds, between the moment the
        router started its first attempt and this record - the reply's own latency, measured
        against the same origin as the bound it had to stay inside (§16). ``None`` means the
        caller did not measure it. It is written on every ask rather than only when a value
        arrives: the field describes the last ask, so an untimed one has to clear it instead of
        leaving the previous reply's duration beside a newer ``last_at``.
        """
        with self._lock:
            self._asks += 1
            self._first[first] += 1
            if not_asked:
                self._not_asked += 1
            if answered is None:
                self._failed += 1
            else:
                self._answered[answered] += 1
                if answered != first:
                    self._switched += 1
            if reason is not None:
                self._reasons[reason] += 1
                self._last_reason = reason
            self._last_at = self._clock()
            self._last_latency_ms = latency_ms

    def snapshot(self) -> RoutingCounts:
        """A consistent copy of the counts, named the way the API and the GUI read them."""
        with self._lock:
            return RoutingCounts(
                asks=self._asks,
                first_api=self._first["api"],
                first_local=self._first["local"],
                answered_api=self._answered["api"],
                answered_local=self._answered["local"],
                switched=self._switched,
                not_asked=self._not_asked,
                failed=self._failed,
                reasons=dict(self._reasons),
                last_reason=self._last_reason,
                last_at=self._last_at,
                last_latency_ms=self._last_latency_ms,
            )
