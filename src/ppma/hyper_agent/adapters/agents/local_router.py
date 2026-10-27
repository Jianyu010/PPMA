"""Optional local/API routing for admitted asks (ADR-0047, #773).

HyperAgent preserves the original request and clearance checks. Conversation, gate, extraction
can use a technically eligible local engine; other tasks retain their existing
chain. Background budgets stay independent of the interactive 120-second bound.

Zero prefers local and permits one API backup; 100 is API-only, including outages and shadows.
Intermediate positions stay API-first until matching quality and priced whole-path evidence exist.
The frozen request/budget governs both legs, while a later owner mode can revoke a local send.
Shape repair stays bounded; reported usage and physical sends include failed/repaired legs.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from ppma.hyper_agent.adapters.agents._media import TEXT, media_classes
from ppma.hyper_agent.adapters.agents._render import add_usage, is_picture, is_text_attachment
from ppma.hyper_agent.adapters.agents.contract import contract_key
from ppma.hyper_agent.adapters.agents.dial import first_target
from ppma.hyper_agent.adapters.agents.latency import LocalSpans
from ppma.hyper_agent.adapters.agents.local_policy import (
    BACKGROUND_TASKS,
    CORE_TASKS,
    LocalRoutingDisabled,
    local_allowed,
    routed_task,
)
from ppma.hyper_agent.adapters.agents.openai_compat import _within_text_budget
from ppma.hyper_agent.adapters.agents.shadow_sampling import SkipReason, decide
from ppma.hyper_agent.adapters.agents.switch_stats import SwitchStats, reason_for
from ppma.hyper_agent.ports.ask import Agent, AskAnswer, AskRequest, JsonShape, OptionsShape
from ppma.hyper_agent.ports.errors import (
    AnswerShapeError,
    BudgetExhaustedError,
    EngineUnavailableError,
    InferenceError,
    NotClearedError,
    TransientInferenceError,
)
from ppma.hyper_agent.ports.settings import RouteTarget, RoutingView, SwitchReason
from ppma.hyper_agent.ports.shadow import EngineIdentity, ShadowPair, ShadowSink
from ppma.hyper_agent.ports.tasks import Task
from ppma.hyper_agent.ports.types import Usage

logger = logging.getLogger(__name__)

FIRST_SLICE_SECONDS = 90.0
"""The most the first target of an interactive reply may take (§11.2)."""
BACKUP_SLICE_SECONDS = 25.0
"""The most the other target gets after the first one failed."""
FINALIZE_RESERVE_SECONDS = 5.0
"""Time kept back from the owner's bound for the checks and the final answer."""
MIN_SLICE_SECONDS = 2.0
"""Below this an attempt cannot answer, so it is not started at all."""

Target = RouteTarget


@dataclass(frozen=True, slots=True)
class _Promotion:
    """What looking for a shadow worth promoting came back with (§13 point 7).

    ``answer`` is the local run's answer, ready to publish; ``already_tried`` says the local target
    counts as tried without another send — because the shadow for this request already failed, or
    because it was still running when the reply ran out of time.
    """

    answer: AskAnswer | None = None
    already_tried: bool = False


INTERACTIVE_TASKS: tuple[str, ...] = (Task.CONVERSE_REPLY.value,)
"""Tasks sharing Runtime's interactive deadline and local latency cohort.

Background admission is separate (``local_policy``), so longer task budgets are preserved.
"""


def _is_interactive(task: str) -> bool:
    """Whether ``task`` is an interactive reply, in either spelling the runtime puts on an ask.

    A request carrying a picture is stamped ``<task>@<media>`` (``hyper_agent/ports/tasks.py``), and
    that is still the user waiting for one reply, so it is dialled like the plain form; the media
    itself is weighed where it belongs, by the window and media checks that skip a pair the local
    model could not read (R13).
    """
    return task.partition("@")[0] in INTERACTIVE_TASKS


SHADOW_SKIP_SWITCHED_OFF = "switched-off"
"""The owner has the shadow switch off, so nothing was drawn (H03)."""

SHADOW_SKIP_ROUTING_OFF = "routing-off"
"""The local feature itself is off, so nothing is routed *or* measured (R01, §8.2)."""

SHADOW_SKIP_NO_LOCAL = "no-local"
"""No local engine is attached, so there is nothing to run a pair on."""

SHADOW_SKIP_NOT_DRAWN = "not-drawn"
"""The draw said no, which is most requests once the steady rate applies."""

SHADOW_SKIP_OTHER_TASK = "other-task"
"""A task whose answer this build has no rubric to compare (H04)."""

SHADOW_SKIP_UNNAMED = "unnamed"
"""The answer carried no request id, so a pair could not be deduplicated (H10)."""

SHADOW_SKIP_TOO_LARGE = "too-large"
"""The request is bigger than the local engine's window, so a pair would compare a cut prompt.

The shadow asks the local engine the same frozen request the API answered. Sending one that does
not fit would produce a pair whose local half was silently truncated — a comparison against an
answer to a different question — so such a request is counted here instead (§20 R13).
"""

SHADOW_SKIP_NO_MEDIA = "no-media"
"""The request carries an image or a PDF this local model's entry says it does not read (§20 R13).

Counted apart from ``too-large`` for the same reason: the pair would not show what the model can do
with the question, it would show what it does without the picture. A model whose classes are
unknown is not counted here, because unknown is not a refusal.
"""

SHADOW_SKIP_TEXT_DROPPED = "text-dropped"
"""The ask's text is past one message's budget, so the pair would be about a note, not the file.

Counted apart from ``too-large`` because the two are different limits: a window is how much the
model reads, and this is how much one chat message may show. Past that budget the adapter puts a
note where the file was, so the local half would answer a question about a file it was never given —
a comparison with a different question (§20 R13).
"""

_SKIP_KEYS: dict[SkipReason, str] = {
    SkipReason.SWITCHED_OFF: SHADOW_SKIP_SWITCHED_OFF,
    SkipReason.NO_LOCAL: SHADOW_SKIP_NO_LOCAL,
    SkipReason.NOT_DRAWN: SHADOW_SKIP_NOT_DRAWN,
}
"""The sampler's reasons as the short words a counter and a report use."""

DEFAULT_COHORT_SEED = "ppma-local-shadow"
"""The cohort the sampling digest is taken under, stable across restarts by design."""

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
"""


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


def slices(remaining: float) -> tuple[float, float]:
    """The first target's slice and the other's, from the time actually left of the bound."""
    budget = remaining - FINALIZE_RESERVE_SECONDS
    if budget < MIN_SLICE_SECONDS:
        return 0.0, 0.0
    # The first engine gets most of a long local wait. Short callers scale the backup down;
    # background callers can use their original longer budget instead of a fixed 15-second cap.
    backup = min(BACKUP_SLICE_SECONDS, max(MIN_SLICE_SECONDS, budget / 4))
    first = budget - backup if budget >= 2 * MIN_SLICE_SECONDS else budget
    return first, backup if backup >= MIN_SLICE_SECONDS else 0.0


def attempt_seconds(remaining: float, index: int) -> float:
    """How long attempt ``index`` may take, from the time actually left of the owner's bound.

    One reply, one bound: 30 s cover the queue, both attempts and the final answer. The first
    attempt gets at most 15 s and a later one at most 12 s, which keeps at least 3 s of a 30 s
    bound for the checks and the answer itself. When less time is left, the first attempt takes
    what is left (minus the reserve) instead of being split into two unusable slices, and a
    backup is only worth starting when its own minimum is still available.
    """
    first, _ = slices(remaining)
    # A fast first failure gives the backup its unused time, inside the original absolute bound.
    return first if index == 0 else max(0.0, remaining - FINALIZE_RESERVE_SECONDS)


def _bounded(request: AskRequest, now: datetime, seconds: float) -> AskRequest:
    """``request`` ending at the attempt's slice, never later than the caller's own deadline."""
    expiry = now + timedelta(seconds=seconds)
    if request.deadline is not None and request.deadline <= expiry:
        return request
    return replace(request, deadline=expiry)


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

    The thresholds are fitted to those twenty measurements, which makes them a fit and not a
    validation: a shape carrying prose's statistics that the engine still charges more than four
    characters a token would be missed. What the rule buys is narrower and real — the seven shapes
    measured under-counting stop being under-counted, and the three measured sound keep their price.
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


class LocalRouterAgent:
    """Try the preferred engine, then at most once the other one, inside one reply's bound.

    ``api`` is the engine the install already had (the runtime agent over the main slot);
    ``api_peer`` names the API peer's own binding, which routing asks instead of the runtime
    agent's Options-to-S1 dispatch, so a routed ask has two direct peers and no third engine
    (#773 R11). It returns ``None`` when no main engine is configured, because then there is no
    API peer to fall back to and the local model is the only target. ``local`` reads the current
    local binding, because the owner attaches or detaches it while the process runs. ``state``
    reads the saved preference on every ask, so flipping the switch or the dial in the app takes
    effect on the next question with no restart.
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
        shadow: ShadowSink | None = None,
        api_peer: Callable[[], Agent | None] | None = None,
        cohort_seed: str = DEFAULT_COHORT_SEED,
        spans: LocalSpans | None = None,
        ask_seconds: float = 120.0,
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
        self._ask_seconds = ask_seconds
        # Counts of what routing actually did (#773 §16); None keeps a bare router testable.
        self._stats = stats
        # Counts the local sends in flight, which an uninstall waits for before deleting (§8.2).
        self._sends = sends
        # Where a drawn pair goes (§18); None keeps a bare router from shadowing anything.
        self._shadow = shadow
        self._cohort = cohort_seed
        # How long this process's own local sends took (§20 B12). Shared through the constructor so
        # a caller can inspect it, and empty on a fresh process: nothing is remembered across
        # restarts, and no measurement means no candidate is filtered on speed.
        self._spans = spans if spans is not None else LocalSpans()

    @property
    def name(self) -> str:
        """A stable adapter name for provenance and logs."""
        return "local-router"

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
        """The targets that exist, in the order the dial asks for; ``0`` starts local, everything
        above it starts with the API until a profile could justify anything else.

        Zero prefers local with one API backup. API-only is handled before this method.
        The middle is *not* a half-way house: step 4 lets
        ``1``-``99`` prefer the local model only when a matching profile has enough evidence **and**
        the whole foreground path can be priced, and only when ``J_local < J_api`` on the figures
        that profile supplies. ``dial.first_target`` is that rule, transcribed, and this method asks
        it rather than restating it; §13's behaviour table says the same about the conservative
        half: with no sufficient profile the normal middle position picks the API before the call.

        Every middle position takes the conservative path today, and the reason is now stated by the
        code that would otherwise decide: no profile is handed in, because a sufficient one needs
        frozen anchors and a rubric this build does not have (§20 E04), and no price version exists
        (§20 B14), so the formula answers "API first" on both counts. Guessing a midpoint instead
        would be inventing a rule the handoff does not state, and it would quietly prefer the local
        model on dial settings nobody has evidence for.

        A peer that is not configured is not a target (§20 R11): with no main engine there is
        nothing to fall back to, so an API-first order would spend the first slice on an engine
        that cannot answer and, because an absent engine is not a switchable failure, end the ask
        without ever reaching the local model that could have answered it.
        """
        if local is None:
            return (("api", api),) if api is not None else ()
        if api is None:
            return (("local", local),)
        if view.settings.strictness == 0:
            return (("local", local), ("api", api))
        # Step 3's other end, and step 4's comparison for the positions between them. This build
        # hands in neither a sufficient profile nor a price version, so the formula answers "API
        # first" and names which of the two it is missing; when both exist the order changes here
        # with no rule rewritten.
        if 1 <= view.settings.strictness <= 99:
            choice = first_target(view.settings.strictness, evidence=None, forecast=None)
            if choice.target == "local":
                return (("local", local), ("api", api))
        return (("api", api), ("local", local))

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

    async def _send(self, target: Target, agent: Agent, request: AskRequest) -> AskAnswer:
        """Ask one target, timing a local send and counting it so an uninstall can wait (§8.2, D15).

        The timing is this process's own observation of the local leg: start and end come from the
        router's clock, and a failed or timed-out send is recorded too, because "it hit the slice"
        is exactly the answer that matters for §20 B12. This is the local leg's own duration, read
        by the B12 filter; an API leg is not timed here, and §16's reply duration is measured once
        around the whole ask in ``ask`` rather than out of these.
        """
        if target != "local":
            return await agent.ask(request)
        started = self._clock()
        if self._sends is not None:
            self._sends.begin()
        try:
            return await agent.ask(request)
        finally:
            if _is_interactive(request.task):
                self._spans.record((self._clock() - started).total_seconds())
            if self._sends is not None:
                self._sends.end()

    @staticmethod
    def _next_is_local(order: tuple[tuple[Target, Agent], ...], index: int) -> bool:
        """Whether the target the switch would try next is the local engine."""
        return index + 1 < len(order) and order[index + 1][0] == "local"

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
        never answered a probe, an attach, a record written before either number was kept — and an
        unknown size never blocks anything: a guess is not evidence, and treating one as a limit
        would silently stop using a local model that reads perfectly well.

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
        if request.task.partition("@")[0] in BACKGROUND_TASKS and (room is None or room < 8192):
            return True
        if room is None:
            return request.task.partition("@")[0] in BACKGROUND_TASKS
        needed = _ask_tokens(request)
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
        """
        wanted = media_classes(request) - {TEXT}
        declared = view.local.media
        if wanted and declared is None and request.task.partition("@")[0] in BACKGROUND_TASKS:
            return sorted(wanted)[0]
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

    async def _maybe_shadow(
        self, request: AskRequest, answer: AskAnswer, view: RoutingView
    ) -> None:
        """Offer the request the API just answered to the shadow store, if it was drawn.

        This is the sampler's first caller: it supplies what the dice are not allowed to own — the
        owner's switch, whether an engine is attached, and how many pairs already exist — and then
        gets out of the way. A request without a stable id is not shadowed at all, because a pair
        that cannot be deduplicated would weigh twice in any average computed from it (H10).

        Only the interactive reply reaches here: :meth:`ask` hands every other task to the chain
        below untouched and counts the skip itself (§17.5, H04).
        """
        sink = self._shadow
        if sink is None:
            return
        if not local_allowed(view) or not local_allowed(self._state()):
            return
        if not _is_interactive(request.task):
            sink.note_skip(SHADOW_SKIP_OTHER_TASK)
            return
        local = self._local()
        request_id = answer.provenance.request_id
        if local is None:
            sink.note_skip(SHADOW_SKIP_NO_LOCAL)
            return
        if self._over_window(request, view):
            # The pair would ask local the same frozen request, so it meets the same window: a
            # truncated half is a comparison with a different question, and a sample nobody can
            # trust is worse than a counted skip (§20 R13).
            sink.note_skip(SHADOW_SKIP_TOO_LARGE)
            return
        if self._lacking_media(request, view) is not None:
            # Same reasoning as the window: a pair would send the picture to a model that cannot
            # read it, and the local half would then be an answer to a smaller question.
            sink.note_skip(SHADOW_SKIP_NO_MEDIA)
            return
        if self._drops_text(request):
            # And the same again for text past one message's budget: the pair would ask local a
            # question whose file the adapter replaced with a note, so the local half would answer
            # about a file it was never given (§20 R13).
            sink.note_skip(SHADOW_SKIP_TEXT_DROPPED)
            return
        if not request_id:
            sink.note_skip(SHADOW_SKIP_UNNAMED)
            return
        decision = decide(
            request_id,
            cohort_seed=self._cohort,
            settings=view.settings.shadow,
            pairs_collected=sink.collected(),
            local_attached=True,
        )
        if not decision.sampled:
            # Every declined request is counted with its reason, so "no pairs" can always be read
            # as a decision instead of as a silent failure (H03, H05).
            reason = decision.skipped_reason
            sink.note_skip(SHADOW_SKIP_NOT_DRAWN if reason is None else _SKIP_KEYS[reason])
            return
        pair = ShadowPair(
            request_id=request_id,
            task=request.task,
            probability=decision.probability,
            window=decision.window.value,
            created_at=self._clock(),
            # The frozen request the foreground sent: the same input, shape and labels (H01).
            request=request,
            # The answer to compare against, in the field its shape names: text for text, the
            # validated object for JSON, the probability map for options. Exactly one is set, so
            # the pair carries what the API actually published rather than a rendering of it.
            api_text=answer.text,
            api_json=answer.json,
            api_options=answer.options,
            # The policy it was drawn under: a pair only stands in for a later ask of the same
            # request when the version has not changed under it (§13 point 7).
            policy_version=view.settings.policy_version,
            # Which two engines produced the answers, so the sample is attributable to a model
            # rather than to "the local model" in general (H10, §20 E04). The local side is read
            # from the binding that is about to be asked, the API side from the answer's own
            # provenance: neither is inferred from what happens to be installed later.
            local_engine=_local_identity(view),
            api_engine=EngineIdentity(
                provider=answer.provenance.adapter, model=answer.provenance.model
            ),
            # How this build asked, so a template, framing or schema change starts a new profile
            # instead of inheriting this one's score (§20 E04). Derived from the frozen request,
            # never from the owner's words: two turns asked the same way are one contract.
            contract=contract_key(request),
            # Which build of the serving runtime will answer the local leg, from the same binding
            # the pair is about (§20 E04). An in-place upgrade changes how the same weights answer,
            # so a build the record cannot name stays unknown rather than inheriting a known one's
            # score — which is also what §18.3 line 513 asks of a published version.
            runtime_version=view.local.runtime_version,
        )
        try:
            await sink.offer(pair, local)
        except Exception as exc:  # a comparison that cannot start is not a failed reply (H02)
            logger.warning(
                "shadow: the pair for %s was not kept (%s)", request_id, type(exc).__name__
            )

    def _note_routing_off(self) -> None:
        """Count that the feature, not the sample, is why nothing was drawn (§20 R01)."""
        sink = self._shadow
        if sink is not None:
            sink.note_skip(SHADOW_SKIP_ROUTING_OFF)

    async def _promote(
        self, request: AskRequest, view: RoutingView, seconds: float
    ) -> _Promotion | None:
        """Answer the API's failure with a local shadow already run for this request (§13.7).

        A shadow that is running, or one that has finished, is the one qualified backup the API's
        failure is allowed to take: promoting it spends no second local send, and its answer is the
        same question the reply was already asking. ``None`` means this request was never shadowed,
        so the ordinary switch to local still happens.

        Once a record is found, the local target is spent for this ask whatever it holds — an
        answer to publish, a failure, or a run still going when the time ran out — because asking
        the local engine again would be the duplicate send §13 point 7 forbids.
        """
        if not local_allowed(self._state()):
            return None
        sink = self._shadow
        if sink is None:
            return None
        record = sink.shadow_for(request, policy_version=view.settings.policy_version)
        if record is None:
            return None
        if not record.settled:
            if seconds < MIN_SLICE_SECONDS:
                return _Promotion(already_tried=True)
            settled = await sink.settle(record, timeout=seconds)
            if settled is None:
                return _Promotion(already_tried=True)
            record = settled
        if record.local_text is None or record.local_provenance is None:
            # The run settled as a failure, or as an answer in a structured shape that this reply
            # cannot be rebuilt from: either way the local target was already tried, so it is not
            # sent the same question a second time (§13 point 7).
            return _Promotion(already_tried=True)
        # The winner's provenance names the engine that actually answered, and its spend is charged
        # to this reply exactly once (line 452).
        return _Promotion(
            answer=AskAnswer(
                text=record.local_text,
                json=None,
                options=None,
                calibrated=False,
                provenance=record.local_provenance,
                usage=sink.promote(record),
            )
        )

    async def ask(self, request: AskRequest) -> AskAnswer:
        view = self._state()
        if not view.settings.enabled:
            # The feature is off (§20 R01): the API leg answers exactly as it did before #773 and
            # nothing is measured. "Disable local" stops routing *and* shadow tasks (§8.2), so the
            # owner's shadow switch does not outvote the feature switch — only the reason is
            # counted, so a diagnostics page with no pairs can say why.
            answer = await self._inner.ask(request)
            self._note_routing_off()
            return answer
        if view.settings.strictness == 100:
            # The owner selected API-only: do not even resolve the local target or offer a shadow.
            api = self._api_peer()
            if api is None:
                unavailable = EngineUnavailableError(
                    "no API/main peer is configured in API-only mode"
                )
                unavailable.calls = 0
                raise unavailable
            began = self._clock()
            limit = (
                view.settings.interactive_deadline_seconds
                if _is_interactive(request.task)
                else request.budget.max_seconds or self._ask_seconds
            )
            if request.budget.max_seconds is not None:
                limit = min(limit, request.budget.max_seconds)
            if request.deadline is not None:
                limit = min(limit, (request.deadline - began).total_seconds())
            if limit <= FINALIZE_RESERVE_SECONDS:
                raise BudgetExhaustedError("API-only request deadline left no time to answer")
            try:
                answer = await api.ask(_bounded(request, began, limit - FINALIZE_RESERVE_SECONDS))
            except _SWITCHABLE as exc:
                if request.task.partition("@")[0] in CORE_TASKS:
                    self._record("api", None, reason_for(exc))
                raise
            if request.task.partition("@")[0] in CORE_TASKS:
                self._record("api", "api", None)
            return answer
        if not routed_task(request.task):
            # §17.5: a mission is a command that already ran somewhere, so a chat preference does
            # not replay it on another engine, and its own trust, deadline and budget travel with
            # it; a background ingest keeps its deadline for the same reason (§12 point 1 bounds
            # the interactive entry, not every ask). The chain below answers exactly as it did
            # before this module existed, and the only thing recorded is why no pair was drawn
            # (§18, H04).
            if self._shadow is not None:
                self._shadow.note_skip(SHADOW_SKIP_OTHER_TASK)
            if request.task.partition("@")[0] in CORE_TASKS:
                began = self._clock()
                first: Target = "local" if view.settings.strictness == 0 else "api"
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
            await self._maybe_shadow(request, answer, view)
            return answer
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
        self._spans.retarget(_local_identity(view), view.local.runtime_version)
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
        request_budget = (
            view.settings.interactive_deadline_seconds
            if _is_interactive(request.task)
            else request.budget.max_seconds
            or (
                view.settings.local_background_deadline_seconds
                if view.settings.strictness == 0 and request.deadline is None
                else None
            )
            or self._ask_seconds
        )
        if request.budget.max_seconds is not None:
            request_budget = min(request_budget, request.budget.max_seconds)
        started = self._clock()
        bound = started + timedelta(seconds=request_budget)
        if request.deadline is not None and request.deadline < bound:
            bound = request.deadline
        local_slice = attempt_seconds((bound - started).total_seconds(), 0)
        if (
            api is not None
            and dropped is None
            and _is_interactive(request.task)
            and self._spans.over_slice(local_slice)
        ):
            # §10.3 step 2's deadline filter, and the reason it is here rather than in step 4: a
            # local leg whose own answers take longer than one attempt's slice cannot answer inside
            # any slice, so starting with it would spend the whole first slice to learn nothing and
            # then switch - the "consider a backup only after the bound" behaviour §20 B12 forbids.
            # The rule is about the candidate, not the dial: it holds at 0 too, because step 2
            # filters before step 3 applies a preference. Nothing is known about a fresh install,
            # and nothing is known about a model the owner has just swapped in, so this cannot fire
            # until this engine has actually been sent something (latency.py).
            logger.info(
                "routing: the local leg's own answers take longer than %.0fs; the API answers",
                local_slice,
            )
            dropped = "too-slow"
            order = tuple(entry for entry in order if entry[0] != "local")
        last: BaseException | None = None
        spent_calls = 0
        spent_usage: Usage | None = None
        reasons: list[SwitchReason] = [] if dropped is None else [dropped]
        for index, (target, agent) in enumerate(order):
            if index > view.settings.max_target_switches:
                break
            seconds = attempt_seconds(
                (bound - self._clock()).total_seconds(), 1 if len(order) == 1 else index
            )
            if seconds < MIN_SLICE_SECONDS:
                break
            try:
                if target == "local" and not local_allowed(self._state()):
                    raise LocalRoutingDisabled("local inference is disabled by the owner's mode")
                bounded = _bounded(request, self._clock(), seconds)
                if (
                    target == "local"
                    and not _is_interactive(request.task)
                    and request.budget.max_seconds is None
                    and request.deadline is None
                    and view.settings.local_background_deadline_seconds is not None
                    and view.settings.strictness == 0
                ):
                    # A deployment default selected for local background work must reach the
                    # physical client too, rather than being silently cut at its old 120s default.
                    bounded = replace(bounded, budget=replace(bounded.budget, max_seconds=seconds))
                answer = await self._send(target, agent, bounded)
            except _SWITCHABLE as exc:
                spent_calls += max(0, int(getattr(exc, "calls", 1)))
                observed_usage = getattr(exc, "usage", None)
                leg_usage = observed_usage if observed_usage is not None else Usage()
                spent_usage = (
                    add_usage(spent_usage, leg_usage) if spent_usage is not None else leg_usage
                )
                logger.info(
                    "routing: %s did not answer %s (%s); trying the other target",
                    target,
                    request.task,
                    type(exc).__name__,
                )
                reasons.append(reason_for(exc))
                last = exc
                if target == "api" and self._next_is_local(order, index):
                    # §13 point 7: before asking local for a backup, use the local run this same
                    # request already has — it is the qualified target, and asking again would be
                    # the duplicate send the doc forbids.
                    promotion = await self._promote(
                        request,
                        view,
                        attempt_seconds((bound - self._clock()).total_seconds(), index + 1),
                    )
                    if promotion is not None and promotion.answer is not None:
                        logger.info(
                            "routing: the local shadow answered %s after the API failed",
                            request.task,
                        )
                        self._record(first, "local", reasons[0], latency_ms=self._since(started))
                        return replace(
                            promotion.answer,
                            calls=promotion.answer.calls + spent_calls,
                            usage=add_usage(spent_usage, promotion.answer.usage),
                        )
                    if promotion is not None and promotion.already_tried:
                        logger.info(
                            "routing: the local shadow for %s was already tried; not asking again",
                            request.task,
                        )
                        break
                continue
            except InferenceError as terminal:
                # A hard refusal stops the route, but does not erase an earlier leg's spend.
                own_calls = terminal.calls
                terminal.calls += spent_calls
                if spent_usage is not None:
                    terminal.usage = (
                        add_usage(spent_usage, terminal.usage or Usage())
                        if own_calls
                        else spent_usage
                    )
                self._record(first, None, reason_for(terminal), latency_ms=self._since(started))
                raise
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
                # Only the direct local path replaces an API ask. Backups already tried the API;
                # shadows never reach this branch, and the counter rejects replayed answers.
                self._stats.record_local_answer(answer)
            if target == "api":
                # The API answered: this is the request a shadow may also ask the local engine.
                # Offered, never awaited — the owner's reply does not wait for a comparison (H02).
                await self._maybe_shadow(request, answer, view)
            return replace(
                answer,
                calls=answer.calls + spent_calls,
                usage=add_usage(spent_usage, answer.usage)
                if spent_usage is not None
                else answer.usage,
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
                last.usage = spent_usage
            raise last
        raise BudgetExhaustedError("the interactive reply deadline left no time to try an engine")
