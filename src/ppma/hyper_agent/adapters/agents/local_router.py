"""Optional local/API routing for admitted asks (ADR-0052, #773).

HyperAgent preserves the original request and clearance checks. Conversation, gate, extraction
can use a technically eligible local engine; other tasks retain their existing
chain. The local leg waits the owner's interactive 120 s or, for background work nobody bounded,
300 s; the API leg is not measured against either (§8.3.3).

The one switch is all there is: on prefers local and permits one API backup, off is API-only
including outages (§8.3.1). The frozen request/budget governs both legs, while a later owner mode
can revoke a local send.
Shape repair stays bounded; reported usage and physical sends include failed/repaired legs.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import statistics
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from ppma.hyper_agent.adapters.agents._media import TEXT, media_classes
from ppma.hyper_agent.adapters.agents._render import (
    add_known,
    is_picture,
    is_text_attachment,
    with_unmeasured,
)
from ppma.hyper_agent.adapters.agents._schema import verifiable
from ppma.hyper_agent.adapters.agents.call_policy import LOCAL_RETRY, CallPolicyAgent
from ppma.hyper_agent.adapters.agents.latency import LocalSpans, observing, p95, timed_send
from ppma.hyper_agent.adapters.agents.local_policy import (
    BACKGROUND_TASKS,
    CORE_TASKS,
    LocalRoutingDisabled,
    local_allowed,
    routed_task,
)
from ppma.hyper_agent.adapters.agents.openai_compat import _within_text_budget
from ppma.hyper_agent.adapters.agents.switch_stats import SwitchStats, reason_for
from ppma.hyper_agent.ports.ask import Agent, AskAnswer, AskRequest, JsonShape, OptionsShape
from ppma.hyper_agent.ports.errors import (
    AnswerShapeError,
    BudgetExhaustedError,
    InferenceError,
    NotClearedError,
    TransientInferenceError,
)
from ppma.hyper_agent.ports.settings import (
    RouteTarget,
    RoutingSettings,
    RoutingView,
    SwitchReason,
)
from ppma.hyper_agent.ports.tasks import Task
from ppma.hyper_agent.ports.types import EngineIdentity, Usage

logger = logging.getLogger(__name__)

BACKGROUND_LOCAL_SECONDS = 300.0
"""What a background local wait is worth when nobody bounded it (§8.3.3)."""
FINALIZE_RESERVE_SECONDS = 5.0
"""Time kept back from the local wait for the checks and the final answer."""
MIN_SLICE_SECONDS = 2.0
"""Below this an attempt cannot answer, so it is not started at all."""

MIN_ESTIMATE_SAMPLES = 5
"""Below this many observations the multiplier is exactly 1.0 (no behaviour change, #2121)."""

ESTIMATE_WINDOW = 32
"""How many recent actual/estimate observations one process remembers (#2121)."""

ESTIMATE_CEILING = 3.0
"""The maximum correction multiplier applied to static estimates (#2121)."""

MIN_SAMPLE_ESTIMATE_TOKENS = 64
"""Below this many estimated tokens a sample is dropped so template overhead is not amplified."""

Target = RouteTarget


INTERACTIVE_TASKS: tuple[str, ...] = (Task.CONVERSE_REPLY.value,)
"""Tasks sharing Runtime's interactive deadline and local latency cohort.

Background admission is separate (``local_policy``), so longer task budgets are preserved.
"""


def _is_interactive(task: str) -> bool:
    """Whether ``task`` is an interactive reply, in either spelling the runtime puts on an ask.

    A request carrying a picture is stamped ``<task>@<media>`` (``hyper_agent/ports/tasks.py``), and
    that is still the user waiting for one reply, so it is routed like the plain form; the media
    itself is weighed where it belongs, by the window and media checks that hold back an ask the
    local model could not read (R13).
    """
    return task.partition("@")[0] in INTERACTIVE_TASKS


_SWITCHABLE: tuple[type[BaseException], ...] = (
    AnswerShapeError,
    LocalRoutingDisabled,
    TransientInferenceError,
    NotClearedError,
    TimeoutError,
    OSError,
)
"""Failures the *other* target could survive: a timeout, a transport error, a refusal.

Anything else is a defect or a permanent configuration error and propagates at once: switching
would only pay twice for the same failure. Nothing here is ever retried by this adapter — each
leg's own call policy owns retries (ADR-0028 §6), so one switch means at most one second target.

An exhausted budget is deliberately not here (§20 R09). Money, tokens and the ask's own time are
the owner's policy, not the engine's availability: a leg that refuses for want of budget has not
failed to answer, and asking the other target would either spend a second budget or dress a
refusal up as an outage. The reason travels to the Core, which decides what to tell the owner.

The one exception is a *local* leg that used the slice this router granted it (#2125). That slice
is the router's own reservation, not the caller's budget, and running out of it is exactly the
"this engine is too slow" case §20 B12 describes - the same failure the adapter used to raise as
a timeout before the leg had a retry level bound to the same instant. :func:`_survivable` states
it; every other budget refusal stays terminal, wherever it came from.
"""


def _survivable(error: BaseException, target: Target, *, slice_spent: bool) -> bool:
    """Whether the other target could survive this failure (§20 R03/R07/R09, #2125).

    ``_SWITCHABLE`` plus the one budget refusal that is really about speed: a local leg that ran
    out of the slice this router granted it. ``CallPolicyAgent`` bounds the local leg's retried
    sequence with the same instant its adapter is cut at, so a leg that uses the whole slice is
    usually ended by the policy's own timeout scope and surfaces as ``BudgetExhaustedError``; left
    terminal, a merely slow local model would end the ask instead of letting the API answer, which
    is what the leg did before it had a policy at all.

    ``slice_spent`` is the distinction that keeps §20 R09 intact: a budget refusal that arrives
    while the router's slice still has time left came from the ask's own bound or the engine's own
    policy, not from this leg being slow, and stays terminal. That is the money refusal B05 is
    about - it must reach the owner instead of being laundered through the other engine.
    """
    if isinstance(error, BudgetExhaustedError):
        return target == "local" and slice_spent
    return isinstance(error, _SWITCHABLE)


class LocalSends:
    """How many local sends are in flight, so an uninstall can wait for them (§8.2, D15).

    Deleting a model while a reply is being written turns that reply into a failure the owner did
    not cause, so the delete reads this first and gives the sends already running a bounded chance
    to finish. The count lives here because this adapter is the one place a local send is
    dispatched; the binding is forgotten before the wait, so no *new* send can join it.
    """

    def __init__(self) -> None:
        self._count = 0
        self._idle = asyncio.Event()
        self._idle.set()

    @property
    def count(self) -> int:
        """How many local sends are being written right now."""
        return self._count

    def begin(self) -> None:
        """Count one send as started."""
        self._count += 1
        self._idle.clear()

    def end(self) -> None:
        """Count one send as finished, waking a waiting uninstall when the last one does."""
        self._count = max(self._count - 1, 0)
        if self._count == 0:
            self._idle.set()

    async def wait_idle(self, seconds: float) -> bool:
        """Wait up to ``seconds`` for every send to finish; ``False`` when one is still running."""
        if self._count == 0:
            return True
        try:
            await asyncio.wait_for(self._idle.wait(), timeout=max(seconds, 0.0))
        except TimeoutError:
            return False
        return True


def local_wait(request: AskRequest, settings: RoutingSettings) -> float:
    """How long the local leg may take before the API gets its own turn (§8.3.3).

    The owner's own figures, not a split of them: 120 s for an interactive reply, 300 s for a
    background ask nobody bounded, and a caller's own budget or deadline can only shorten it.

    This used to be half of a budget the two legs shared, and the arithmetic is what produced the
    fixed 25 s the handoff forbids: a 120 s reply gave the local engine 90 s and left the API the
    remainder. §8.3.3 fixes the local wait on its own and says the local phase's spend must not
    decide what the API has left, so the two are computed from different things now - the owner's
    setting here, the caller's own bound (or the engine's default) for the API, in ``_dispatch``.
    """
    if _is_interactive(request.task):
        seconds = settings.interactive_deadline_seconds
    else:
        # The owner's figure is the base here too, so the ``min`` below can only shorten it. Using
        # the caller's budget as the base made that ``min`` a no-op and let a 600 s budget hold a
        # background pass for twice the 300 s window the owner configured (#2033).
        seconds = settings.local_background_deadline_seconds or BACKGROUND_LOCAL_SECONDS
    if request.budget.max_seconds is not None:
        seconds = min(seconds, request.budget.max_seconds)
    return seconds


def attempt_window(seconds: float) -> float:
    """``seconds`` less the time kept back for the checks and the final answer.

    Zero when nothing usable is left, which the caller must read as "do not start this attempt".
    """
    return max(0.0, seconds - FINALIZE_RESERVE_SECONDS)


def _bounded(request: AskRequest, now: datetime, seconds: float) -> AskRequest:
    """``request`` ending at the attempt's slice, never later than the caller's own bound (#2124).

    Both bounds are stamped, and both are the same number: the absolute deadline the router stops
    waiting at, and ``budget.max_seconds``, which is what the transport turns into its own read
    timeout. Stamping only the deadline was the bug - ``OpenAIAgent`` computes
    ``min(budget.max_seconds or DEFAULT_ASK_SECONDS, remaining)``, so a background ask whose slice
    is 295 s still reached the socket with the 120 s default and died there, looking like a
    transient timeout the router then switched to the API (§8.3.3, #2033). A caller's own smaller
    bound or earlier deadline still wins: this only tightens what was already there.
    """
    expiry = now + timedelta(seconds=seconds)
    deadline = (
        request.deadline if request.deadline is not None and request.deadline <= expiry else expiry
    )
    budget = request.budget
    if budget.max_seconds is None or budget.max_seconds > seconds:
        budget = replace(budget, max_seconds=seconds)
    return replace(request, deadline=deadline, budget=budget)


def _read_text(request: AskRequest) -> tuple[str, ...]:
    """Every string the engine reads for this request, except the files travelling with it.

    Attachments are left out on purpose and that makes the estimate a floor, not a ceiling: an
    image is bytes rather than characters, and a byte count divided by four would be a number about
    nothing. What this does cover is where an interactive reply actually grows — the surface and the
    question — plus the schema a shape makes the engine read.
    """
    pieces = [request.instructions, request.question]
    pieces.extend(block.content for block in request.context)
    pieces.extend(message.text for message in request.history)
    for tool in request.tools:
        pieces.extend((tool.name, tool.description, _json(tool.schema)))
    if isinstance(request.shape, JsonShape):
        pieces.append(_json(request.shape.schema))
    elif isinstance(request.shape, OptionsShape):
        pieces.extend(request.shape.options)
    return tuple(pieces)


def _json(value: object) -> str:
    """``value`` as stable JSON text, so the same schema always costs the same estimate."""
    return json.dumps(value, sort_keys=True, default=str)


_DENSE_CHARS = 200
"""Below this many characters a text is priced flat rather than classified.

A short text cannot fill a window, and the statistics a classifier reads mean nothing on a
paragraph's worth of characters: a four-character id has no spaces and is not therefore dense. The
threshold is where a text first becomes long enough for the question to have an answer.
"""

_DENSE_PUNCTUATION_SHARE = 10
"""Percent of ASCII punctuation above which a text is priced a token a character (§20 R13)."""

_ASTRAL_TOKENS = 3
"""What one character outside the BMP costs: an emoji measured 2.36 tokens against the flat rule."""

_PICTURE_TOKENS = 730
"""What one attached picture costs the engine, measured rather than assumed (§20 R13).

Measured 2026-10-25 on this build's runtime (Ollama 0.32.4, ``moondream:1.8b``, the daemon's own
4096 window, no ``options`` and no ``num_ctx``) through the body ``OpenAIAgent`` builds: the same
text alone priced 62 prompt tokens, and one picture above it priced 730 -- at 11 022, 377 160 and
1 578 094 bytes (64x64, 512x512, 2048x2048 PNG) all three, so the charge is per picture and is
neither the file's size nor the picture's pixels. Two pictures priced 1 460, exactly twice one, so
the charge adds up per attachment.

It is one engine's number for one model's encoder, which is the honest limit of it: a model whose
encoder tiles a large picture into several crops charges more for the same file, and this constant
would then underprice it. What that leaves is a floor for that model rather than for all of them --
strictly better than pricing the picture at nothing, which is what this check did before.
"""


def _dense(text: str, characters: int) -> bool:
    """Whether this text is one of the shapes the engine charges more than four characters a token.

    Measured 2026-10-25 against the engine's own ``prompt_tokens``, in this build's request shape:
    English prose came out 1.12x the flat estimate, Chinese 1.18x and Python source 1.11x, so those
    three are sound at four ASCII characters a token and keep that price. Punctuation-heavy text
    needed 1.61x, JSON 1.43x, numbers and tables 2.59x, uuid-like ids 2.57x, emoji 2.26x, mixed
    CJK+ASCII 1.59x and base64-like blobs 2.97x; round 75 measured the same direction on ten shapes
    of its own (base64 2.88x, tables 2.46x). One ratio cannot cover that spread without charging
    prose three times its room, so the shapes are told apart by cheap statistics and the dense ones
    are priced at the bound the record names: about a token a character.

    The thresholds are fitted to those twenty measurements. Measured again on 2026-10-27 on
    fifteen shapes that were not among them, none was under-counted — the narrowest was English
    prose at 1.22x — so a shape whose statistics read as prose while the engine charges more than
    four characters a token is possible, and was simply not among the fifteen.
    """
    if characters < _DENSE_CHARS:
        return False
    if text.count(" ") * 10 < characters:
        return True
    digits = 0
    punctuation = 0
    for character in text:
        if character.isascii():
            if character.isdigit():
                digits += 1
            elif not character.isalnum() and character != " ":
                punctuation += 1
    many_digits = digits * 100 > characters * 15
    many_mark = punctuation * 100 > characters * _DENSE_PUNCTUATION_SHARE
    return many_digits or many_mark


def _text_tokens(text: str) -> int:
    """One string's price: the flat rule, or the dense bound when the text is one of those shapes.

    An emoji is priced at three tokens whatever the text's statistics say, because that is what
    the engine charged for it: a mixed sample of astral emoji, one BMP emoji and spaces needed
    2.36 tokens a character against the one-token rule, and the charge belongs to the character
    rather than to the text, so a short emoji-only ask is priced the same way a long one is.
    """
    characters = len(text)
    if characters == 0:
        return 0
    wide = 0
    astral = 0
    for character in text:
        if not character.isascii():
            wide += 1
            if ord(character) > 0xFFFF:
                astral += 1
    astral_tokens = _ASTRAL_TOKENS * astral
    rest = characters - astral
    wide_rest = wide - astral
    if _dense(text, characters):
        return rest + astral_tokens
    return math.ceil((rest - wide_rest) / 4) + wide_rest + astral_tokens


def request_tokens(request: AskRequest) -> int:
    """A cautious size estimate for one ask, in tokens, from what the engine will read.

    Four ASCII characters to a token and one token per non-ASCII character, which is sound for
    prose and for Chinese (measured 1.12x and 1.18x of the engine's own count). Text that is not
    prose is priced differently, because the engine charges it differently: :func:`_dense` prices
    punctuation-heavy text, JSON, tables and numbers, ids, emoji and base64-like blobs at about a
    token a character, and the price of an emoji is three tokens rather than one. The
    Core's slices count ``chars / 4`` (``core.surface.render.estimate_tokens``), which is right in
    English and far too small in Chinese; this adapter may not import the Core, and copying the
    ratio that does not hold would be worse than counting again. Sizing from the generous side is
    deliberate: an over-estimate sends one ask to the API that local could have read, while an
    under-estimate hands the local engine a prompt it cuts — and a cut prompt answers confidently,
    so nothing downstream can tell it from a good answer (§20 R13). Attachments stay out of it, so
    this is a floor rather than a ceiling (§20 R13).
    """
    return sum(_text_tokens(text) for text in _read_text(request))


def _picture_tokens(request: AskRequest) -> int:
    """What the pictures travelling with this ask cost, at the charge measured per picture.

    Pictures only: a text file is priced by :func:`_inline_text_tokens` at its own characters,
    which is a different measurement of a different thing. The old wording here said a text
    attachment "is read inline and stays the floor :func:`request_tokens` documents", which read
    the floor as covering inline text too — it does not, and round 89 prices it. A PDF never
    reaches a local engine, because :meth:`LocalRouterAgent._lacking_media` refuses one for every
    model whose entry does not declare it and no entry does. A picture the adapter ends up
    describing rather than sending — one past ``IMAGE_BUDGET`` bytes, or a type a chat endpoint does
    not take as an image part — is still priced here, which errs toward the API rather than toward
    a cut prompt.
    """
    return _PICTURE_TOKENS * sum(1 for attachment in request.attachments if is_picture(attachment))


def _inline_text_tokens(request: AskRequest) -> int:
    """What the text files travelling with this ask cost, at the price their own characters carry.

    A chat adapter shows a text attachment inline, and this is the one attachment the estimate
    could have read: :func:`request_tokens` leaves attachments out for a reason that holds for
    bytes and not for characters — "a byte count divided by four would be a number about nothing"
    — so a text file was left out of the window check by an argument that never applied to it.
    That made it the same hole as a picture's, and a wider one: ``_within_text_budget`` lets one
    message carry 256 KiB of text, which is at least 65 536 tokens by this module's own price,
    against a room of about 2050 — 32 times the largest ask the engine was measured to read whole.

    Measured 2026-10-25 on this build's runtime (Ollama 0.32.4, ``llama3.2:3b``, the served 4096
    window, the body ``OpenAIAgent`` builds, read from ``usage.prompt_tokens``): an ask carrying a
    text file of 2 000, 4 000 and 6 000 characters was priced 23 tokens by :func:`request_tokens`
    and 495, 922 and 1 348 by the engine; at 262 144 characters — exactly the budget — it still
    priced 23 and arrived as 262 280 characters, which the engine evaluated to 2050 and cut, then
    answered as if the rest had been read.

    The price is :func:`_text_tokens`, the same one the prompt text is charged, applied to the
    bytes :func:`_within_text_budget` actually leaves shown, so the note that replaces an
    over-budget file is priced as the note rather than as the file. A text attachment carrying a
    ``uri`` is shown as that reference and never inlined, so it costs nothing here.
    """
    priced = 0
    for attachment in _within_text_budget(request).attachments:
        if attachment.uri is not None or not is_text_attachment(attachment):
            continue
        priced += _text_tokens((attachment.data or b"").decode("utf-8", errors="replace"))
    return priced


def _ask_tokens(request: AskRequest) -> int:
    """The whole ask as the window check weighs it: its text, its pictures, its text files.

    Three measurements rather than one, because they are three different facts:
    :func:`request_tokens` prices the prompt text and is a floor by design,
    :func:`_picture_tokens` prices a picture at the charge the engine was measured to make for one,
    and :func:`_inline_text_tokens` prices a text file at what its own characters cost.
    """
    return request_tokens(request) + _picture_tokens(request) + _inline_text_tokens(request)


def _local_identity(view: RoutingView) -> EngineIdentity:
    """Which local engine a pair drawn right now belongs to (§20 H10, E04).

    Read from the binding that is about to answer rather than from the install record: an attached
    runtime the owner started leaves that record empty and may have no ``installed_model``, while
    the binding is exactly the thing being asked. The digest comes from the catalog selection when
    the owner chose a managed install, because that is the only place this build knows which build
    of a tag the bytes are — an absent digest stays absent rather than being filled from the tag,
    which can be re-pointed under it.
    """
    selection = view.local.catalog_selection
    return EngineIdentity(
        provider=view.local.provider,
        model=view.local.model,
        digest=selection.digest if selection is not None else None,
    )


class EstimateRatio:
    """A bounded window of observed actual-to-estimate token ratios for one local engine (#2121).

    The router's static token estimate is a fitted table for one tokenizer; the local engine
    reports its real prompt count on every answer (:attr:`Usage.input_tokens`). When a model's
    tokenizer is denser than the fitted one, the static estimate under-counts the prompt, which
    can hand the engine a prompt that exceeds its room and is cut in the middle.

    Bias note (#2121 §4): ``prompt_eval_count`` counts the whole prompt the engine read (its chat
    template and system text included), so raw ``actual`` overstates the text's cost. This
    calibration accepts that the correction is an upper bound rather than claiming precision the
    measurement does not have. To avoid letting constant template overhead on short replies
    inflate the ratio onto large asks (F1), samples with ``estimate < min_estimate`` are dropped.

    This class maintains a sliding window of recent ``(estimate, actual)`` pairs for one
    :class:`EngineIdentity` and runtime build. When at least :data:`MIN_ESTIMATE_SAMPLES` pairs have
    been recorded, :meth:`ratio` returns ``min(max(1.0, median(pairs)), ESTIMATE_CEILING)``.
    Downward correction is deliberately not implemented: the static estimate already errs generously
    for prose and the failure mode is asymmetric.
    """

    def __init__(
        self,
        window: int = ESTIMATE_WINDOW,
        *,
        identity: EngineIdentity | None = None,
        build: str | None = None,
        ceiling: float = ESTIMATE_CEILING,
        min_samples: int = MIN_ESTIMATE_SAMPLES,
        min_estimate: int = MIN_SAMPLE_ESTIMATE_TOKENS,
    ) -> None:
        if window < 1:
            raise ValueError("the estimate window holds at least one observation")
        if not 1 <= min_samples <= window:
            raise ValueError("min_samples must be between 1 and window")
        if ceiling < 1.0:
            raise ValueError("ceiling must be at least 1.0")
        if min_estimate < 1:
            raise ValueError("min_estimate must be at least 1")
        self._window = window
        self._ceiling = ceiling
        self._min_samples = min_samples
        self._min_estimate = min_estimate
        self._identity = identity
        self._build = build
        self._pairs: deque[tuple[int, int]] = deque(maxlen=window)

    def __len__(self) -> int:
        return len(self._pairs)

    @property
    def identity(self) -> EngineIdentity | None:
        """The engine these samples were measured on, when that is known."""
        return self._identity

    @property
    def build(self) -> str | None:
        """The serving runtime's build these samples were measured under, when known."""
        return self._build

    @property
    def pairs(self) -> tuple[tuple[int, int], ...]:
        """The (estimate, actual) pairs currently in the window, oldest first."""
        return tuple(self._pairs)

    def retarget(self, identity: EngineIdentity, build: str | None = None) -> bool:
        """Say which engine the ratio is about, emptying it when that engine has changed (#2121).

        A change of model or runtime build empties the window: §20 E04 lists runtime beside model
        and quantization, and an estimate ratio for one model does not decide for the next.
        Returns whether the window was emptied.
        """
        if self._identity == identity and self._build == build:
            return False
        emptied = bool(self._pairs)
        self._pairs.clear()
        self._identity = identity
        self._build = build
        return emptied

    def record(
        self,
        estimate: int,
        actual: int | None,
        *,
        identity: EngineIdentity | None = None,
        build: str | None = None,
    ) -> None:
        """Keep one ask's actual prompt count; zero, negative or trivial estimates dropped (#2121).

        A prompt count of 0 (from a cached reply or a client that does not report usage) is not
        evidence that the engine read the prompt for free. If ``identity`` is given, it must match
        this window's current target so an in-flight send across an engine change is dropped (F2).
        """
        if actual is None or actual <= 0 or estimate < self._min_estimate:
            return
        if identity is not None and (identity, build) != (self._identity, self._build):
            return
        self._pairs.append((estimate, actual))

    def ratio(self) -> float:
        """The multiplier for token estimates: max(1.0, median(actual/estimate)), clamped to max.

        Below :data:`MIN_ESTIMATE_SAMPLES` observations the multiplier is exactly 1.0 (no change).
        Downward correction is deliberately not implemented: the static estimate already errs
        generously for prose and the failure mode is asymmetric.
        """
        if len(self._pairs) < self._min_samples or not self._pairs:
            return 1.0
        ratios = [actual / estimate for estimate, actual in self._pairs]
        med = statistics.median(ratios)
        return min(max(1.0, float(med)), self._ceiling)


class _TimedSend:
    """One local attempt, timed as a single span unless its client reported the inference (#2125).

    Composed *below* the retry level on purpose: ``CallPolicyAgent`` asks its inner agent once per
    attempt, so what this records is one send rather than the failed send plus its retry. That is
    the figure §20 B12's forecast is about - how long this engine's answers take - and a retry is
    not part of it. Outside an interactive local ask there is no span scope and nothing is timed.
    """

    def __init__(self, inner: Agent, spans: LocalSpans, clock: Callable[[], datetime]) -> None:
        self._inner = inner
        self._spans = spans
        self._clock = clock

    @property
    def name(self) -> str:
        """The wrapped agent's id (provenance names the agent that answered)."""
        return self._inner.name

    async def ask(self, request: AskRequest) -> AskAnswer:
        with timed_send(self._spans, self._clock):
            return await self._inner.ask(request)


class LocalRouterAgent:
    """Try the preferred engine, then at most once the other one, each inside its own wait.

    ``api`` is the engine the install already had (the runtime agent over the main slot);
    ``api_peer`` names the API peer's own binding, which routing asks instead of the runtime
    agent's Options-to-S1 dispatch, so a routed ask has two direct peers and no third engine
    (#773 R11). It returns ``None`` when no main engine is configured, because then there is no
    API peer to fall back to and the local model is the only target. ``local`` reads the current
    local binding, because the owner attaches or detaches it while the process runs. ``state``
    reads the saved preference on every ask, so flipping the switch in the app takes effect on the
    next question with no restart.
    """

    def __init__(
        self,
        api: Agent,
        local: Callable[[], Agent | None],
        *,
        state: Callable[[], RoutingView],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        stats: SwitchStats | None = None,
        sends: LocalSends | None = None,
        api_peer: Callable[[], Agent | None] | None = None,
        spans: LocalSpans | None = None,
        ratio: EstimateRatio | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        # Named ``_inner`` like every other decorator here, so the chain walks through to the
        # runtime agent it wraps (the API leg) without knowing about this adapter. With routing
        # off it is the whole legacy chain, S1 dispatch included (§17.1).
        self._inner = api
        # With routing on, this is the API peer: the main engine's own binding. ``None`` keeps the
        # bare-router case (and every test that wires no runtime) asking the chain below.
        self._peer = api_peer
        self._local = local
        self._state = state
        self._clock = clock
        # Counts of what routing actually did (#773 §16); None keeps a bare router testable.
        self._stats = stats
        # Counts the local sends in flight, which an uninstall waits for before deleting (§8.2).
        self._sends = sends
        # How long this process's own local sends took (§20 B12). Shared through the constructor so
        # a caller can inspect it, and empty on a fresh process: nothing is remembered across
        # restarts, and no measurement means no candidate is filtered on speed.
        self._spans = spans if spans is not None else LocalSpans(clock=clock)
        # Measured prompt count versus static estimate for the local engine (#2121). Empty on a
        # fresh process, retargeted on identity/build change, and only applied above 1.0.
        self._ratio = ratio if ratio is not None else EstimateRatio()
        # Whether the ratio above 1.0 has been logged for the current identity (#2121 Point 5).
        self._ratio_logged = False
        # Whether the B12 filter is keeping the local leg out, so the exclusion and the admission
        # each leave one line in the log rather than one per ask (#2116).
        self._slow_excluded = False
        # Whether the "a caller bound, not the slice, decides this leg" line was already said
        # (#2124).
        self._bound_logged = False
        # The local leg's retry backoff (#2125). Injectable like ``CallPolicyAgent``'s own, so a
        # test of the switch does not have to wait out a real second.
        self._sleep = sleep

    @property
    def name(self) -> str:
        """A stable adapter name for provenance and logs."""
        return "local-router"

    @property
    def ratio(self) -> EstimateRatio:
        """The sliding window of actual-to-estimate token ratios for the local engine (#2121)."""
        return self._ratio

    def _api_peer(self) -> Agent | None:
        """The API target as its own binding, or ``None`` when the install has no API peer.

        Routing asks this rather than the chain below, because the chain below dispatches an
        Options shape to S1 and even lets a failed S1 answer from main: measured that way, the
        engine that answered a "switch" would not be the API peer at all (§20 R11, H10).
        """
        return self._peer() if self._peer is not None else self._inner

    def _order(
        self, view: RoutingView, local: Agent | None, api: Agent | None
    ) -> tuple[tuple[Target, Agent], ...]:
        """The targets that exist, in the order the one switch asks for (§8.3.1).

        On is local first with one API backup; off is the API alone, and it is handled before this
        method rather than here, because "no local inference at all" is a decision the caller makes
        once instead of a shape this order has to express. There is no middle position: v4 deleted
        the participation dial, so no percentage can put the API first and keep the local leg behind
        it waiting for a profile nobody has evidence for.

        A peer that is not configured is not a target (§20 R11): with no main engine there is
        nothing to fall back to, so an API-first order would spend the reply's own time on an engine
        that cannot answer and, because an absent engine is not a switchable failure, end the ask
        without ever reaching the local model that could have answered it.
        """
        if local is None:
            return (("api", api),) if api is not None else ()
        if api is None:
            return (("local", local),)
        if view.settings.enabled:
            return (("local", local), ("api", api))
        # The switch is off, so the API starts and the local engine is nowhere in the order: v4
        # has no middle position that would ask the API first and keep the local leg behind it
        # (§8.3.1). `first_target` and the profile it reads are unreachable from here.
        return (("api", api),)

    def _since(self, started: datetime) -> int:
        """Whole milliseconds from ``started`` to now, never negative — the reply's own time."""
        return max(0, int((self._clock() - started).total_seconds() * 1000))

    def _record(
        self,
        first: Target,
        answered: Target | None,
        reason: SwitchReason | None = None,
        *,
        not_asked: bool = False,
        latency_ms: int | None = None,
    ) -> None:
        """Count one routed ask and how long it took, if a counter was wired (#773 §16)."""
        if self._stats is not None:
            self._stats.record(
                first=first,
                answered=answered,
                reason=reason,
                not_asked=not_asked,
                latency_ms=latency_ms,
            )

    async def _send(
        self,
        target: Target,
        agent: Agent,
        request: AskRequest,
        *,
        identity: EngineIdentity | None = None,
        build: str | None = None,
    ) -> AskAnswer:
        """Ask one target, timing a local send and counting it so an uninstall can wait (§8.2, D15).

        The timing is this process's own observation of the local leg, and a failed or timed-out
        send is recorded too, because "it hit the slice" is exactly the answer that matters for §20
        B12. What is timed is the inference: a span scope is opened around an interactive send, and
        the local client reports the time it spent inside the engine rather than waiting for the
        serialized local slot (#2116). A client that reports nothing - every non-Ollama leg, a
        fake - falls back to the whole send, which is the old behaviour. The API leg is never timed
        here, and §16's reply duration is measured once around the whole ask in ``ask``.
        """
        if target != "local":
            return await agent.ask(request)
        if self._sends is not None:
            self._sends.begin()
        try:
            if not _is_interactive(request.task):
                answer = await agent.ask(request)
            else:
                # The scope lets the local client report the inference it measured; ``_TimedSend``
                # below records one span per attempt when it reports nothing (#2116, #2125).
                with observing(self._spans):
                    answer = await agent.ask(request)
            if answer.usage is not None and answer.usage.input_tokens is not None:
                self._ratio.record(
                    estimate=_ask_tokens(request),
                    actual=answer.usage.input_tokens,
                    identity=identity,
                    build=build,
                )
                if not self._ratio_logged and self._ratio.ratio() > 1.0 and identity is not None:
                    logger.info(
                        "routing: %s charges %.2fx the token estimate",
                        identity.key,
                        self._ratio.ratio(),
                    )
                    self._ratio_logged = True
            return answer
        finally:
            if self._sends is not None:
                self._sends.end()

    def _attempt(self, target: Target, agent: Agent, bounded: AskRequest) -> Agent:
        """The agent one attempt asks, with the local leg's own retry level (#2125).

        Every paid engine is wired as ``retry(reserved(CappedAgent(engine)))``; the local leg was
        wired outside that, so it had no retry at all and one dropped loopback call - a model load,
        a cold-start read timeout, a daemon restart - moved the ask to the paid API with the owner's
        context in it. The policy is composed here rather than in bootstrap because the slice is
        only known here: it is bounded by this attempt's ``max_seconds`` and by the absolute
        deadline ``_bounded`` stamped, so one retry and its backoff cannot eat the turn the API is
        owed. No money and no call cap are added: local inference is free and unmetered.
        """
        if target != "local":
            return agent
        return CallPolicyAgent(
            _TimedSend(agent, self._spans, self._clock),
            clock=self._clock,
            policy=LOCAL_RETRY,
            sleep=self._sleep,
            ask_seconds=bounded.budget.max_seconds or MIN_SLICE_SECONDS,
        )

    def _note_narrower_bound(self, bound: float, granted: float) -> None:
        """Say once that the caller's own bound, not the router's slice, decides this leg (#2124).

        After the slice is stamped onto ``budget.max_seconds`` the two can no longer diverge
        silently: the transport's timeout *is* the slice unless the caller asked for less. Said
        once per process, because a Worker that bounds every dispatch would otherwise repeat it on
        every ask.
        """
        if self._bound_logged:
            return
        self._bound_logged = True
        logger.info(
            "routing: the caller bounds the local leg at %.0fs, below its %.0fs slice",
            bound,
            granted,
        )

    def _over_window(self, request: AskRequest, view: RoutingView) -> bool:
        """Whether this ask is bigger than the room the local engine really takes (§20 R13).

        Read through :attr:`LocalEngineView.context_room`, which is the measured room when the
        install established one and the window it had otherwise. The two are different facts and
        the smaller
        is the one the engine enforces: a daemon charges a reserve of about half its window for the
        answer and cuts a longer prompt in the middle, silently, so an ask that fits the window can
        still arrive halved (§12). Holding the ask against the window alone was this check's old
        reading, and it is the reason a 6K ask fit a 4K daemon's arithmetic.

        ``None`` is "PPMA did not establish this engine's room" — a runtime the owner started that
        never answered a probe, an attach, a record written before either number was kept, or a
        model the catalog does not size — and an unknown size never blocks anything: a guess is not
        evidence, and treating one as a limit would silently stop using a local model that reads
        perfectly well. That includes a background ask (#2113): the old rule refused every one of
        them for want of an 8192-token room, so an unknown window silently ended local-first work
        on any machine this build could not size — which, before ``total_memory`` read Windows, was
        every Windows box.

        A picture the ask carries is weighed here rather than in :func:`request_tokens`, because the
        text estimate is a floor by design and the two questions are different: how much *text* the
        engine reads, against how much the whole ask really occupies. Leaving pictures out of this
        comparison was a hole rather than a rounding: one picture is 730 tokens — 36% of the 2050 a
        4096 window leaves — so an ask carrying two pictures and 600 tokens of text passed the check
        at 600 against 2050 and arrived at 2060, which the engine cuts in the middle and answers
        anyway (§20 R13). :func:`_picture_tokens` is only added for pictures, so an ask with no
        picture is compared exactly as before.

        A text file is weighed for the same reason and by :func:`_inline_text_tokens`, because
        "attachments are bytes rather than characters" justified leaving out a picture and never
        applied to text: the same measurement found an ask carrying a 256 KiB text file — the whole
        of ``_within_text_budget`` — priced at 23 tokens and arriving at the engine as 262 280
        characters, which it cut at 2050 and answered. :func:`_ask_tokens` is the sum of the three
        charges; an ask with no attachment is compared exactly as it was.
        """
        native_window = view.local.request_context_tokens
        room = native_window if native_window is not None else view.local.context_room
        if room is None:
            # Unknown is not small (#2113). This used to refuse every background ask here, which
            # read "nobody told me the window" as "the window is 4K" - true for every model on
            # Windows, where the memory read failed, and for every model outside the catalog. An
            # unknown window makes no claim in either direction: no size limit, and no background
            # refusal on the strength of a number nobody has.
            return False
        if request.task.partition("@")[0] in BACKGROUND_TASKS and room < 8192:
            return True
        needed = math.ceil(_ask_tokens(request) * self._ratio.ratio())
        if native_window is not None or (
            request.task.partition("@")[0] in BACKGROUND_TASKS
            and view.local.context_room_tokens is None
        ):
            # A requested window has no measured input room: reserve output and framing rather
            # than accepting an input that fills num_ctx before generation even begins.
            needed += (request.budget.max_tokens or 4096) + 512
        return needed > room

    def _lacking_media(self, request: AskRequest, view: RoutingView) -> str | None:
        """The media class this ask carries that the local model does not read (§20 R13).

        ``None`` means "nothing to refuse": no attachment, text only, a model whose classes cover
        every one the ask carries, or a record that does not say. The last is the important one — a
        model whose classes are unknown is still asked, because "not known" is not "reads nothing",
        and a vision model the owner brought themselves declares nothing here at all. A mixed ask is
        judged by its whole set, not by :func:`media_class`'s single hardest class: a picture beside
        a PDF still needs a model that reads both.

        Unknown is not a refusal for a background ask either: a gate, extract, intake or decide ask
        that carries a file is still work this install can do, and refusing it on the strength of a
        declaration nobody made turned into budget exhaustion when no API peer was attached.
        """
        wanted = media_classes(request) - {TEXT}
        declared = view.local.media
        if not wanted or declared is None:
            return None
        missing = sorted(wanted - set(declared))
        return missing[0] if missing else None

    def _drops_text(self, request: AskRequest) -> bool:
        """Whether the adapter would put a note where a text file is (§20 R13).

        :func:`_within_text_budget` is the adapter's own rule — one chat message shows at most
        ``TEXT_BUDGET`` bytes of inline text, and a file past it is replaced by a note — so this
        check calls that function instead of restating it: a change to the budget is never a change
        this check cannot see, because what the adapter keeps is exactly what is compared here.

        Without the check the ask looks *cheap* rather than oversized: the note is 19 tokens where
        the file was 65 540, so :func:`_ask_tokens` passes the window and the engine is asked about
        a note, then answers — the failure the window check exists to prevent, arriving through the
        one door it does not read.

        A text attachment named by a ``uri`` is not read here, because the adapter resolves
        attachments before it applies the budget and the router holds no resolver. A file this
        check cannot see is not refused on a guess, which is the same blindness — and the same
        reason for it — that :func:`_inline_text_tokens` has: the router prices what the ask
        already carries, never what it would have to read.

        The cap is the local leg's own: a chat adapter applies it, and the CLI legs apply it too,
        so dropping the target is only ever removing an ask this engine would have seen as a note.
        An adapter that stopped applying it would make this drop unnecessary and not wrong, since
        the whole file would then be what the ask carries and :func:`_inline_text_tokens` would
        price it — the window check decides that case by itself.
        """
        shown = _within_text_budget(request).attachments
        return tuple(a.data for a in shown) != tuple(a.data for a in request.attachments)

    def _unverifiable(self, request: AskRequest) -> tuple[str, ...]:
        """The asked-for shape's keywords this build cannot check before accepting an answer.

        ``JsonShape`` is the only shape with a schema, and ``verifiable`` names the asserted
        keywords the shape checker does not implement (#2117). The policy chosen here is the
        fail-closed one: a schema carrying one of those does not go to the local leg at all, and
        the API answers. The alternative — accept the local answer and let the owning model
        decide — is the defect this replaces: the local leg is the one component that can repair a
        wrong shape cheaply, and asking it to produce an answer nobody can verify turns a
        repairable shape error into a failed mission. A text or options shape has no schema and is
        verified by construction, so it is never reported.
        """
        shape = request.shape
        return verifiable(shape.schema) if isinstance(shape, JsonShape) else ()

    async def ask(self, request: AskRequest) -> AskAnswer:
        view = self._state()
        if not view.settings.enabled:
            # Off is the legacy path, and the chain below answers it (§17.1): System-1's fast path
            # is a feature-off path, so an Options shape still reaches System-1 exactly as it did
            # before #773, and the ask keeps the plain request key that chain has always used
            # (§17.1's feature-off identity, §20 A01). Asking the API peer here instead would move
            # every closed-option question off System-1 and file its recordings under the per-engine
            # namespace, which changes what a default install answers *and* replays.
            #
            # Off is also "pure API" (§8.3.1): no local answer, fallback, comparison or generative
            # warm-up happens. Every branch owes this, retries and background work included
            # (§8.3.3), and an API failure is never answered from the local engine (A26, SW05). The
            # local leg is this router's own and is not part of the chain below, so delegating
            # cannot reach it.
            #
            # The request travels unchanged. The old dial had to redraw a slice here because a
            # second target was waiting for what was left, but with the dial gone there is nothing
            # to leave room for, and §8.3.3 forbids putting an artificial cap on the API — so the
            # caller's own budget and deadline are what bound this leg.
            #
            # Nothing is measured either (§8.3.4): off is the legacy path, and there is no
            # comparison to feed in either state, so no counter is written here.
            return await self._inner.ask(request)
        if not routed_task(request.task):
            # §17.5: a mission is a command that already ran somewhere, so a chat preference does
            # not replay it on another engine, and its own trust, deadline and budget travel with
            # it; a background ingest keeps its deadline for the same reason (§12 point 1 bounds
            # the interactive entry, not every ask). The chain below answers exactly as it did
            # before this module existed.
            if request.task.partition("@")[0] in CORE_TASKS:
                began = self._clock()
                # The local engine is not a candidate for this task, so it is not a target that
                # lost: recording the ask as local-first would count a switch that never happened
                # and skew the local/API share (#2082). Off is answered above, so this is the
                # API's own ask in either state.
                first: Target = "api"
                try:
                    answer = await self._inner.ask(request)
                except InferenceError:
                    self._record(
                        first,
                        None,
                        "not-qualified",
                        not_asked=True,
                        latency_ms=self._since(began),
                    )
                    raise
                self._record(
                    first,
                    "api",
                    "not-qualified",
                    not_asked=True,
                    latency_ms=self._since(began),
                )
                return answer
            return await self._inner.ask(request)
        local = self._local()
        api = self._api_peer()
        if local is None:
            # Routing is on but there is nothing local to try: the API peer answers its own
            # binding, and the missing engine is counted rather than a sample being silently lost
            # (§18, H03). With no API peer either there is nothing to route between, so the chain
            # below answers or says why, exactly as it did before this module existed.
            answer = await (api if api is not None else self._inner).ask(request)
            return answer
        local_id = _local_identity(view)
        local_build = view.local.runtime_version
        # The estimate ratio belongs to this engine and runtime build; a change resets it (#2121).
        if self._ratio.retarget(local_id, local_build):
            self._ratio_logged = False
        if (
            api is None
            and request.task.partition("@")[0] in BACKGROUND_TASKS
            and (
                self._over_window(request, view)
                or self._lacking_media(request, view) is not None
                or self._drops_text(request)
            )
        ):
            error = BudgetExhaustedError("no eligible local context/media and no API peer")
            error.calls = 0
            raise error
        order = self._order(view, local, api)
        # The window is this engine's, so a swap starts it empty rather than judging the new model
        # by the old one's sends (§20 E04). The runtime's build is part of the same change: a window
        # measured under the old one is a measurement of software that is no longer answering. Said
        # here, once routing is committed to two engines, so the feature-off and non-interactive
        # paths above stay exactly as they were (§17.1).
        self._spans.retarget(local_id, local_build)
        first = order[0][0]
        dropped: SwitchReason | None = None
        if api is not None and self._over_window(request, view):
            # §20 R13: an ask that does not fit the local window is not handed to it to be cut. The
            # middle tier answers instead. Nothing is trimmed to fit and no label is dropped, since
            # either would answer a different question while still looking like an answer. The
            # preference is unchanged: local is still first, it just cannot read this one. With no
            # API peer there is nowhere to hand the ask, so the local target stays: refusing to
            # answer would be worse than the local engine's own refusal of an oversized prompt.
            logger.info(
                "routing: %s needs ~%d tokens and the local engine takes %s; the API answers",
                request.task,
                _ask_tokens(request),
                view.local.request_context_tokens or view.local.context_room,
            )
            dropped = "too-large"
            order = tuple(entry for entry in order if entry[0] != "local")
        lacking = self._lacking_media(request, view)
        if api is not None and dropped is None and lacking is not None:
            # §20 R13's fourth state: an image or a PDF for a model whose reviewed entry says it
            # reads neither. Sending it would drop the attachment at the engine and still answer,
            # which is the "answered a different question" failure the window check already refuses,
            # so the attachment is kept whole and the middle tier answers it instead. Unknown
            # classes are not a refusal (see _lacking_media), and with no API peer the local target
            # stays: an engine that may refuse the picture is still better than no answer at all.
            logger.info(
                "routing: %s carries %s and the local model reads %s; the API answers",
                request.task,
                lacking,
                ", ".join(view.local.media or ()),
            )
            dropped = "no-media"
            order = tuple(entry for entry in order if entry[0] != "local")
        if api is not None and dropped is None and self._drops_text(request):
            # §20 R13's fifth state, and the one the window check cannot reach: past TEXT_BUDGET the
            # adapter replaces a text file with a note, so the priced ask is 19 tokens where the
            # file was 65 540 and fits — the engine would be asked about a file it was never given,
            # and the router would publish that as the reply. Nothing is trimmed to fit and no
            # label is dropped; the middle tier answers instead. This is not a promise that the API
            # reads the file, since its own leg renders the same note when it shares the adapter:
            # the promise is that the local engine is never the one asked a question it cannot see.
            # With no API peer the local target stays, for the reason the window check gives — an
            # answer with a caveat is better than no answer at all.
            logger.info(
                "routing: %s carries more text than one message shows; the API answers",
                request.task,
            )
            dropped = "text-dropped"
            order = tuple(entry for entry in order if entry[0] != "local")
        unverifiable = self._unverifiable(request)
        if api is not None and dropped is None and unverifiable:
            # #2117: the answer's shape asserts something this build cannot check, so a local
            # answer that passes would leave the router as a "conforming" reply the owning model
            # then refuses — a mission failure where a local re-ask could have repaired it. The
            # local leg can only be trusted with a schema whose every asserted keyword is checked
            # here, so it is not handed this ask. With no API peer the local target stays, for the
            # reason the other filters give: an answer nobody verified beats no answer at all.
            logger.info(
                "routing: %s's answer shape asserts %s, which this build cannot check; "
                "the API answers",
                request.task,
                ", ".join(unverifiable),
            )
            dropped = "unverifiable"
            order = tuple(entry for entry in order if entry[0] != "local")
        started = self._clock()
        wait = local_wait(request, view.settings)
        if request.deadline is not None:
            wait = min(wait, (request.deadline - started).total_seconds())
        local_slice = attempt_window(wait)
        local_deadline = started + timedelta(seconds=local_slice)
        # §10.3 step 2's deadline filter, and the reason it is here rather than in step 4: a local
        # leg whose own answers take longer than the local wait cannot answer inside it, so
        # starting with it would spend the whole wait to learn nothing and then switch - the
        # "consider a backup only after the bound" behaviour §20 B12 forbids. The rule is about the
        # candidate, not the switch: it filters before any preference is applied, so it holds in
        # both states. Only fresh samples count (#2116): while this filter keeps the leg out no new
        # send arrives, so samples older than ``SPAN_MAX_AGE_SECONDS`` are what lets a recovered
        # engine compete again without a probe.
        too_slow = (
            api is not None
            and dropped is None
            and _is_interactive(request.task)
            and self._spans.over_slice(local_slice, now=self._clock())
        )
        if too_slow:
            if not self._slow_excluded:
                # Said once on each transition (#2116): the switch counts ``too-slow``, but nothing
                # said why the filter fired or that it had stopped, so an owner seeing API spend
                # beside a working local model had no trace to read.
                fresh = self._spans.fresh(self._clock())
                logger.info(
                    "routing: the local leg's p95 %.1fs over %d fresh sends does not fit %.0fs; "
                    "the API answers",
                    p95(fresh) if fresh else 0.0,
                    len(fresh),
                    local_slice,
                )
                self._slow_excluded = True
            dropped = "too-slow"
            order = tuple(entry for entry in order if entry[0] != "local")
        elif self._slow_excluded and api is not None and _is_interactive(request.task):
            logger.info(
                "routing: the local leg fits the %.0fs slice again; it is a candidate",
                local_slice,
            )
            self._slow_excluded = False
        last: BaseException | None = None
        spent_calls = 0
        spent_usage: Usage | None = None
        unmeasured = False
        """Whether a leg that did not answer reported no usage, so the total is a lower bound."""
        reasons: list[SwitchReason] = [] if dropped is None else [dropped]
        for index, (target, agent) in enumerate(order):
            if index > view.settings.max_target_switches:
                break
            if target == "local":
                now = self._clock()
                left = (local_deadline - now).total_seconds()
                if left < MIN_SLICE_SECONDS:
                    break
                # #2124: the slice reaches the transport as well as the router. The old code
                # stamped it only for a background ask *and* an explicitly configured owner window,
                # and that setting defaults to None - so on a default deployment the 300 s window
                # did not exist and the socket cut the ask at its 120 s default, which then looked
                # like a transient timeout and moved the ask to the paid API.
                bounded = _bounded(request, now, left)
                if (
                    request.budget.max_seconds is not None
                    and request.budget.max_seconds < local_slice
                ):
                    self._note_narrower_bound(request.budget.max_seconds, local_slice)
            else:
                # §8.3.3: the API leg runs on the caller's own bound, or on its engine's default
                # when the caller set none - never on what the local phase left of a shared one.
                # That leftover is what used to arrive here as a fixed ~25 s and it is not stamped
                # any more. A caller's real deadline still holds, because it is an absolute instant
                # that the local leg was already measured against; a spent one means there is
                # nothing left to try.
                bounded = request
                if bounded.deadline is not None and bounded.deadline <= self._clock():
                    break
            try:
                if target == "local" and not local_allowed(self._state()):
                    raise LocalRoutingDisabled("local inference is disabled by the owner's mode")
                answer = await self._send(
                    target,
                    self._attempt(target, agent, bounded),
                    bounded,
                    identity=local_id if target == "local" else None,
                    build=local_build if target == "local" else None,
                )
            except (InferenceError, TimeoutError, OSError) as exc:
                slice_spent = (local_deadline - self._clock()).total_seconds() < MIN_SLICE_SECONDS
                if isinstance(exc, InferenceError) and not _survivable(
                    exc, target, slice_spent=slice_spent
                ):
                    # A hard refusal stops the route, but does not erase an earlier leg's spend.
                    own_calls = exc.calls
                    exc.calls += spent_calls
                    if spent_usage is not None:
                        exc.usage = with_unmeasured(
                            add_known(spent_usage, exc.usage) if own_calls else spent_usage,
                            unmeasured or (own_calls > 0 and exc.usage is None),
                        )
                    self._record(
                        first,
                        None,
                        reason_for(exc),
                        not_asked=dropped is not None,
                        latency_ms=self._since(started),
                    )
                    raise
                spent_calls += max(0, int(getattr(exc, "calls", 1)))
                observed_usage = getattr(exc, "usage", None)
                if observed_usage is None:
                    # A leg that reported nothing leaves its usage unknown, not a measured zero,
                    # so the spend below is a lower bound (#2021).
                    unmeasured = True
                spent_usage = add_known(spent_usage, observed_usage)
                logger.info(
                    "routing: %s did not answer %s (%s); trying the other target",
                    target,
                    request.task,
                    type(exc).__name__,
                )
                reasons.append(reason_for(exc))
                last = exc
                continue
            if index:
                logger.info("routing: %s answered %s after one switch", target, request.task)
            # The reason belongs to the engine that did not answer, not to the one that did — and
            # `reasons[0]` is the step-2 filter when there was one, which is why this is recorded
            # even on the first attempt: nothing failed, the local model was never handed the ask.
            # That filter is counted as a skip as well, since the reason above says which filter
            # only while the API went on to answer; the count says it either way.
            self._record(
                first,
                target,
                reasons[0] if reasons else None,
                not_asked=dropped is not None,
                latency_ms=self._since(started),
            )
            if (
                target == "local"
                and index == 0
                and api is not None
                and view.api_ready
                and self._stats is not None
            ):
                # Only the direct local path replaces an API ask: a backup already tried the API,
                # and the counter rejects replayed answers.
                self._stats.record_local_answer(answer)
            return replace(
                answer,
                calls=answer.calls + spent_calls,
                usage=with_unmeasured(add_known(spent_usage, answer.usage), unmeasured),
            )
        self._record(
            first,
            None,
            reasons[-1] if reasons else "out-of-time",
            not_asked=dropped is not None,
            latency_ms=self._since(started),
        )
        if last is not None:
            if isinstance(last, InferenceError):
                last.calls = spent_calls
                # A leg that failed without reporting usage leaves its part unknown, so the spend
                # carried out of here is a lower bound and is marked as one (#2073).
                last.usage = with_unmeasured(spent_usage, unmeasured)
            raise last
        raise BudgetExhaustedError("the interactive reply deadline left no time to try an engine")
