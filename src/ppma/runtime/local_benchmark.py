"""The install's synthetic test: what to ask, and what the answers have to show (#773 §8.4, D13).

``local_install_runner`` walks the record; this module decides what "it works here" means. It is
pure: it builds the synthetic questions, judges one measurement at a time and folds the results
into a :class:`~ppma.hyper_agent.ports.local_benchmark.BenchmarkProfile`. No socket, no clock and no
record is touched, so every rule about a slow, cut-off or unusable answer is testable on its own.

``plan()`` asks four different things, because "it answered" does not answer the four questions an
install has to settle: can it answer at all, twice, so the cold and the warm number are both known;
can it return a JSON object, which is the shape every question from the Core arrives in; does it
stop at an answer-length cap and does the runtime say so; and does a long input still get an answer.
All of it is synthetic — no entry, event or question of the owner's is ever sent (D14).

Two judgements are deliberately not made here. A number is never a grade: ``WARM_TARGET_SECONDS``
decides whether the install *says it is slow*, never whether the answers are good. And a model that
answers slowly is not rejected: the install still finishes and the profile says which model would
suit the machine better, because buying or downloading another one is the owner's decision, never
this build's (§8.4, D13). The only verdict that ends an install is ``unsuitable``: a model that
cannot answer what the install must prove is not a working local engine.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from ppma.hyper_agent.ports.local_benchmark import (
    BenchmarkProfile,
    BenchmarkVerdict,
    CheckOutcome,
    CheckResult,
    Measurement,
    MemoryPressure,
    SyntheticAsk,
    SyntheticCheck,
)
from ppma.hyper_agent.ports.local_runtime import PROBE_PROMPT, LocalRuntimeError

WARM_TARGET_SECONDS = 10.0
"""A warm answer slower than this reads as slow for an interactive reply (§8.4's measured target).

It is a *reporting* threshold, not a rejection: the handoff asks for warm answers inside ten seconds
with p95 under twenty, and the confirmed hard limit for a whole reply is thirty (§8.1). A model
above this line still installs; the profile says a lighter one would answer sooner.
"""

TEXT_TOKENS = 16
"""One word is the answer, so a cap this small is enough for a model that answers at all."""

JSON_TOKENS = 64
"""Enough for a small object, and small enough that a runaway generation is still bounded."""

TRUNCATION_TOKENS = 16
"""The cap the truncation check wants to see enforced, and reported as enforced."""

WINDOW_TOKENS = 32
"""The long-input answer is short; the cost of that check is reading the input, not writing."""

WINDOW_FILLER = "The quick brown fox jumps over the lazy dog. " * 110
"""Synthetic filler for the long-input check: 4,950 characters, measured at 1,126-1,141 tokens.

It is repeated prose rather than one enormous sentence, so a model that answers from the tail of the
prompt can still be asked a question about the head. Nothing in it comes from the owner.
"""

WINDOW_QUESTION = (
    "\nHow many times does the word fox appear above? Answer with the number and nothing else."
)

DETAIL_CHARS = 160
"""One bounded sentence per check; a runtime's message is never forwarded whole."""

_MEMORY_NEEDLES = (
    "out of memory",
    "out-of-memory",
    "not enough memory",
    "cannot allocate",
    "memory pressure",
    "oom",
    "killed",
)
"""How a runtime names a memory shortage. Matched on the runtime's own words, never guessed."""

_CHECK_LABEL = {
    SyntheticCheck.TEXT: "short-answer",
    SyntheticCheck.JSON: "JSON",
    SyntheticCheck.TRUNCATION: "answer-length",
    SyntheticCheck.WINDOW: "long-input",
}


def plan() -> tuple[SyntheticAsk, ...]:
    """The four checks and their repeat, in the order an install asks them.

    The two text questions come first because they are the cheapest and the first of them is the
    cold answer, which includes loading the weights. The long input closes the run: if memory is
    going to run out, it happens there, after the cheaper checks have said what already works.
    """
    return (
        SyntheticAsk(check=SyntheticCheck.TEXT, prompt=PROBE_PROMPT, max_tokens=TEXT_TOKENS),
        SyntheticAsk(check=SyntheticCheck.TEXT, prompt=PROBE_PROMPT, max_tokens=TEXT_TOKENS),
        SyntheticAsk(
            check=SyntheticCheck.JSON,
            prompt='Output only this JSON object and nothing else: {"status": "ok", "count": 2}',
            max_tokens=JSON_TOKENS,
            json_object=True,
        ),
        SyntheticAsk(
            check=SyntheticCheck.TRUNCATION,
            prompt="List the integers from 1 to 100, one per line, no other words.",
            max_tokens=TRUNCATION_TOKENS,
        ),
        SyntheticAsk(
            check=SyntheticCheck.WINDOW,
            prompt=WINDOW_FILLER + WINDOW_QUESTION,
            max_tokens=WINDOW_TOKENS,
        ),
    )


class BenchmarkRun:
    """The checks a job has run so far, and the profile they add up to.

    A run is recorded as it goes, so a check that fails leaves the ones before it on the record:
    the owner learns that short answers worked and the long input did not, rather than only that the
    install failed.
    """

    def __init__(self, asks: Sequence[SyntheticAsk] | None = None) -> None:
        self._asks: tuple[SyntheticAsk, ...] = tuple(plan() if asks is None else asks)
        self._results: list[CheckResult] = []
        self._failures: list[tuple[SyntheticCheck, str, bool]] = []

    # ------------------------------------------------------------------ asking

    def asks(self) -> tuple[SyntheticAsk, ...]:
        """Every ask this run still intends to send, in order."""
        return self._asks

    def next_ask(self) -> SyntheticAsk | None:
        """The ask the run has not recorded a result for yet; ``None`` when it is complete."""
        return self._asks[len(self._results)] if len(self._results) < len(self._asks) else None

    # ------------------------------------------------------------------ recording

    def record(self, ask: SyntheticAsk, measurement: Measurement) -> CheckResult:
        """Judge one answered check and keep it."""
        outcome, detail = _judge(ask, measurement)
        result = CheckResult(
            check=ask.check,
            cold=self._is_first(),
            outcome=outcome,
            seconds=measurement.seconds,
            prompt_tokens=measurement.prompt_tokens,
            output_tokens=measurement.output_tokens,
            stopped_at_token_cap=measurement.stopped_at_token_cap,
            detail=detail,
        )
        self._results.append(result)
        return result

    def record_failure(self, ask: SyntheticAsk, error: LocalRuntimeError) -> None:
        """Record a check whose call did not complete, so the run can say which one it was."""
        message = " ".join(str(error).split())[:DETAIL_CHARS]
        self._failures.append((ask.check, message, bool(error.unreachable)))
        self._results.append(
            CheckResult(
                check=ask.check,
                cold=self._is_first(),
                outcome=CheckOutcome.FAILED,
                seconds=0.0,
                detail=message or None,
            )
        )

    # ------------------------------------------------------------------ judging

    def profile(self) -> BenchmarkProfile:
        """Fold what was recorded into the profile the job keeps."""
        verdict, advice = self._verdict()
        return BenchmarkProfile(
            checks=tuple(self._results),
            verdict=verdict,
            memory=self._memory(),
            cold_seconds=self._text_time(cold=True),
            warm_seconds=self._text_time(cold=False),
            advice=advice,
        )

    def sentence(self) -> str:
        """One bounded line for the record: which check did not pass, and what happened."""
        failed = next(
            (result for result in self._results if result.outcome is CheckOutcome.FAILED), None
        )
        if failed is not None:
            said = f": {failed.detail}" if failed.detail else "."
            return f"The {_CHECK_LABEL[failed.check]} check did not complete{said}"
        refused = next(
            (
                result
                for result in self._results
                if result.outcome is CheckOutcome.REFUSED
                and result.check in (SyntheticCheck.TEXT, SyntheticCheck.WINDOW)
            ),
            None,
        )
        if refused is not None:
            said = f" {refused.detail}" if refused.detail else ""
            return f"The {_CHECK_LABEL[refused.check]} check did not pass.{said}".strip()
        return "The model did not answer what an install has to prove."

    # ------------------------------------------------------------------ internals

    def _is_first(self) -> bool:
        return not self._results

    def _result(self, which: SyntheticCheck, *, cold: bool | None = None) -> CheckResult | None:
        for result in self._results:
            if result.check is which and (cold is None or result.cold is cold):
                return result
        return None

    def _text_time(self, *, cold: bool) -> float | None:
        result = self._result(SyntheticCheck.TEXT, cold=cold)
        return None if result is None else result.seconds

    def _memory(self) -> MemoryPressure:
        if not self._results:
            return MemoryPressure.UNKNOWN
        if any(
            needle in detail.lower()
            for _check, detail, _unreachable in self._failures
            for needle in _MEMORY_NEEDLES
        ):
            return MemoryPressure.NAMED_BY_RUNTIME
        if any(unreachable for _check, _detail, unreachable in self._failures):
            return MemoryPressure.SERVICE_LOST
        if self._failures:
            # A failure this build cannot attribute is not evidence that memory was fine.
            return MemoryPressure.UNKNOWN
        return MemoryPressure.NONE_OBSERVED

    def _verdict(self) -> tuple[BenchmarkVerdict, str | None]:
        """The one thing the profile can say, with the sentence that goes with it (§8.4)."""
        if not self._results or any(
            result.outcome is CheckOutcome.FAILED for result in self._results
        ):
            return BenchmarkVerdict.UNSUITABLE, _LIGHTER_MODEL.format(
                reason="The local service did not finish the checks."
            )
        unusable = next(
            (
                result
                for result in self._results
                if result.check in (SyntheticCheck.TEXT, SyntheticCheck.WINDOW)
                and result.outcome is CheckOutcome.REFUSED
            ),
            None,
        )
        if unusable is not None:
            return BenchmarkVerdict.UNSUITABLE, _LIGHTER_MODEL.format(
                reason=f"It did not answer the {_CHECK_LABEL[unusable.check]} check."
            )
        limited = self._limited_reason()
        if limited is not None:
            return BenchmarkVerdict.LIMITED, _OTHER_MODEL.format(reason=limited)
        slow = self._slow_seconds()
        if slow is not None:
            return BenchmarkVerdict.SLOW, _LIGHTER_MODEL.format(
                reason=(
                    f"A warm answer took {slow:.1f} s, longer than an interactive reply can afford "
                    "here."
                )
            )
        return BenchmarkVerdict.READY, None

    def _limited_reason(self) -> str | None:
        """Why a working install is not a plainly good one, if it is not (D13)."""
        shaped = self._result(SyntheticCheck.JSON)
        if shaped is not None and shaped.outcome is not CheckOutcome.ANSWERED:
            return "It did not return a JSON object, which this app's typed questions need."
        capped = self._result(SyntheticCheck.TRUNCATION)
        if capped is not None and capped.outcome is CheckOutcome.REFUSED:
            return "It kept writing past the answer-length cap, so a reply could run away."
        if capped is not None and capped.outcome is CheckOutcome.UNPROVEN:
            return (
                "This runtime does not say whether an answer was cut off, so the answer-length "
                "cap is unproven here."
            )
        texts = (
            self._result(SyntheticCheck.TEXT, cold=True),
            self._result(SyntheticCheck.TEXT, cold=False),
        )
        if any(result is not None and result.stopped_at_token_cap is True for result in texts):
            return (
                "A one-word question used its whole answer budget, so every reply spends tokens "
                "thinking before it answers."
            )
        return None

    def _slow_seconds(self) -> float | None:
        """The warm time, when it is past the reporting threshold; the cold one is only shown."""
        warm = self._text_time(cold=False)
        return warm if warm is not None and warm > WARM_TARGET_SECONDS else None


# Two advice sentences, because D13 names a lighter model for the resource-shaped failures (it did
# not answer, it was slow, the service went away) and only "not this one" for the shape-shaped ones
# (no JSON object, ran past the cap). Neither ever names a model or downloads one.
_LIGHTER_MODEL = (
    "{reason} A lighter model would suit this machine better; PPMA downloads another one only if "
    "you choose it."
)
_OTHER_MODEL = (
    "{reason} Another model may suit this machine better; PPMA downloads one only if you choose it."
)


def _judge(ask: SyntheticAsk, measurement: Measurement) -> tuple[CheckOutcome, str | None]:
    """What one synthetic answer shows, in the terms its own check asks (§8.4)."""
    if ask.check is SyntheticCheck.TRUNCATION:
        return _judge_truncation(ask, measurement)
    text = measurement.text.strip()
    if not text:
        # A blank answer to a one-word question is a different fact when the cap cut it: the model
        # was still deliberating, which is why the truncation check exists at all (measured on
        # qwen3:4b, where a 16-token budget went entirely to reasoning).
        if measurement.stopped_at_token_cap is True:
            return (
                CheckOutcome.REFUSED,
                "The length cap cut it off before it answered anything.",
            )
        return CheckOutcome.REFUSED, "It answered nothing."
    if ask.check is SyntheticCheck.JSON and not _is_json_object(text):
        return CheckOutcome.REFUSED, "It answered something that is not a JSON object."
    return CheckOutcome.ANSWERED, None


def _judge_truncation(
    ask: SyntheticAsk, measurement: Measurement
) -> tuple[CheckOutcome, str | None]:
    """Whether the cap was enforced *and* reported, which is what the check is for."""
    if measurement.output_tokens is not None and measurement.output_tokens > ask.max_tokens:
        return CheckOutcome.REFUSED, "It wrote past the answer-length cap."
    if measurement.stopped_at_token_cap is True:
        return CheckOutcome.ANSWERED, None
    if measurement.stopped_at_token_cap is False:
        return CheckOutcome.REFUSED, "It had already stopped, so the cap was not tested."
    return CheckOutcome.UNPROVEN, (
        "This runtime does not report whether the answer was cut off at the cap."
    )


def _is_json_object(text: str) -> bool:
    """Whether the answer is a JSON object, fenced or bare — the shape every typed ask needs."""
    for candidate in (text, _between_braces(text)):
        if candidate is None:
            continue
        try:
            decoded = json.loads(candidate)
        except (ValueError, RecursionError):
            continue
        if isinstance(decoded, dict):
            return True
    return False


def _between_braces(text: str) -> str | None:
    """The outermost ``{...}`` in an answer, so a fenced object still counts as one."""
    start, end = text.find("{"), text.rfind("}")
    return text[start : end + 1] if 0 <= start < end else None
