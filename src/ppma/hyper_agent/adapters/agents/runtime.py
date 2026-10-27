"""Hot-swappable Agent port for locally configured AI engines (Issue #289).

The Core and Missions keep one stable Agent reference while a setup API swaps
providers. Each in-flight ask finishes on the provider selected at its start.
An absent main engine is explicit, not a silent fake-model fallback.

The call policy runs per slot, inside this agent (#852): a 429, timeout or 5xx is retried first,
and only a failure that outlasts the retries, or a refused key or provider, makes the engine
unavailable. A failure of the request (a privacy refusal, a reached call cap, a malformed answer,
a missing attachment) never marks a slot failing; any other failure does.
"""

from __future__ import annotations

import logging
import time
import urllib.error
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace

from ppma.hyper_agent.adapters.agents._media import media_class
from ppma.hyper_agent.adapters.agents.chain import ChainAgent
from ppma.hyper_agent.adapters.agents.routing import matching_key
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.ports.ask import Agent, AskAnswer, AskRequest, Effort
from ppma.hyper_agent.ports.errors import (
    AnswerShapeError,
    AttachmentError,
    BudgetExhaustedError,
    EngineUnavailableError,
    InferenceError,
    NotClearedError,
    ProviderUnavailableError,
    TransientInferenceError,
    UnverifiableBudgetError,
)
from ppma.hyper_agent.ports.service import ServiceClass, service_class
from ppma.hyper_agent.ports.settings import PURPOSES, Purpose
from ppma.hyper_agent.ports.tasks import check_route_key

_log = logging.getLogger(__name__)

FAILURE_COOLDOWN = 30.0
"""Seconds a slot's engine sits out of its chains after a failed ask (#156).

Without it a down engine costs one failed call — a timeout each time — on every ask, even
though the chain would answer from the next engine anyway. The cooldown ends by itself rather
than waiting for a health probe (which only runs while the settings page polls), so an engine
comes back through its next real ask; a success clears the breaker at once.
"""


@dataclass
class _PurposeMeasurement:
    asks: int = 0
    calls: int = 0
    seconds: float = 0.0
    cost_usd: float = 0.0
    cost_known: bool = True


def purpose_of(request: AskRequest) -> Purpose | None:
    """Classify stable Core task names; unknown tasks keep the established main route."""
    if any(item.mime_type.lower().startswith("image/") for item in request.attachments):
        return "vision"
    task = request.task
    if task.startswith(("ingest.gate", "ingest.intake")):
        return "intake"
    if task.startswith(("ingest.extract", "ingest.batch_extract")):
        return "extract"
    if task.startswith(("ingest.jurisdiction", "command.judge", "judge.")):
        return "judging"
    if task.startswith("command.decide"):
        return "deciding"
    if task.startswith(("chat.", "reply.", "conversation.", "converse.reply", "interaction.reply")):
        return "chat"
    return None


class _PurposeEngine:
    """One entry of a chain route: the engine a purpose routes to, asked as that purpose (#156).

    The chain asks entries as plain agents; a purpose is the configured unit (slot, effort and
    thinking together), so this shim is what lets ``ChainAgent`` try purposes in order without a
    second notion of an engine.
    """

    def __init__(self, runtime: RuntimeAgent, purpose: Purpose) -> None:
        self._runtime = runtime
        self._purpose = purpose

    @property
    def name(self) -> str:
        """The purpose's name; the answer's provenance still comes from the engine."""
        return f"purpose:{self._purpose}"

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Ask through the runtime, so health, the cap and the policy are unchanged."""
        return await self._runtime._ask_purpose(request, self._purpose)


class RuntimeAgent:
    """One stable Agent implementation with independently configured main and S1 slots."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._main: Agent | None = None
        self._system1: Agent | None = None
        self._on_result: Callable[[str, bool, str | None], None] | None = None
        self._on_fallback: Callable[[ServiceClass], None] | None = None
        self._on_fallback_route: Callable[[bool], None] | None = None
        self._wrap: Callable[[Agent], Agent] | None = None
        self._retry: Callable[[Agent], Agent] | None = None
        self._purpose_routes: dict[Purpose, tuple[str, Effort | None, bool | None]] = {}
        self._chains: dict[str, tuple[Purpose, ...]] = {}
        self._measurements = {name: _PurposeMeasurement() for name in PURPOSES}
        self._clock = clock
        # Each slot's breaker: monotonic time until which its engine sits out of its chains.
        self._down: dict[str, float] = {}

    @property
    def name(self) -> str:
        return "runtime"

    def bind_status(self, callback: Callable[[str, bool, str | None], None]) -> None:
        """Record success/failure, and the engine's reason for a failure, without allowing the
        observer to affect an answer."""
        self._on_result = callback

    def bind_fallback_observer(self, callback: Callable[[ServiceClass], None]) -> None:
        """Record each ask this agent answered on its fallback engine (#161).

        Only the runtime knows a System-1 ask was answered on the main engine; the tally above
        it sees one ordinary answer. The observer never affects an answer, as ``bind_status``.
        """
        self._on_fallback = callback

    @property
    def can_fall_back(self) -> bool:
        """A System-1 ask can fall back only with both a System-1 and a main engine (#161)."""
        return self._system1 is not None and self._main is not None

    def bind_fallback_route(self, callback: Callable[[bool], None]) -> None:
        """Tell the observer whether a fallback route exists now and after every slot change.

        A deployment with no System-1 engine has no fallback to measure, so the tally must
        report ``null`` rather than a zero it never counted (#161). Called at once with the
        current state, then from ``replace``: a slot connected or cleared later changes the
        answer.
        """
        self._on_fallback_route = callback
        self._report_route()

    def wrap_calls(
        self, wrap: Callable[[Agent], Agent], *, retry: Callable[[Agent], Agent] | None = None
    ) -> None:
        """Run every slot's call through ``wrap`` (call cap and policy) before judging its health.

        ``retry`` is the call policy alone, for the connection test (``retrying``): an owner's
        test is not a Core ask, so it does not draw from the call cap.
        """
        self._wrap = wrap
        self._retry = retry

    def retrying(self, agent: Agent) -> Agent:
        """``agent`` behind the call policy alone, so one 429 does not fail a connection test."""
        return self._retry(agent) if self._retry is not None else agent

    def replace(self, slot: str, agent: Agent | None) -> None:
        """Atomically switch future requests; never cancel an in-flight model call."""
        if slot == "main":
            self._main = agent
        elif slot == "system1":
            self._system1 = agent
        else:
            raise ValueError("unknown engine slot")
        self._report_route()

    def selected(self, slot: str) -> Agent | None:
        """Return the configured adapter, without applying S1 fallback."""
        if slot == "main":
            return self._main
        if slot == "system1":
            return self._system1
        raise ValueError("unknown engine slot")

    def main_peer(self) -> Agent | None:
        """The main slot as its own peer, for a router that must not hop through S1 (#773 R11).

        ``None`` means no main engine is configured, so a caller that needs one binding per peer
        has no API peer to offer. The view asks the main slot only: it never dispatches an Options
        shape to S1, and it never lets an S1 failure answer from main, because a peer that silently
        answers from a third engine is counted as the engine that did not answer. With local
        routing on, the API role is the API binding itself, not a hop to legacy S1 (handoff line 89
        and line 360).

        One peer is one ask's binding (§20 S08, handoff line 280): it names the engine the slot
        holds *now*, and asking it later never answers from a provider the owner saved in between.
        A new ask asks again, so swapping engines still needs no restart.
        """
        main = self._main
        return None if main is None else _MainPeer(self, main)

    def set_purpose(
        self, purpose: Purpose, slot: str | None, effort: Effort | None, thinking: bool | None
    ) -> None:
        """Hot-change one explicit purpose; an absent route preserves existing default behavior."""
        if purpose not in PURPOSES:
            raise ValueError("Unknown model purpose")
        if slot is None:
            self._purpose_routes.pop(purpose, None)
        elif slot in ("main", "system1"):
            self._purpose_routes[purpose] = (slot, effort, thinking)
        else:
            raise ValueError("Unknown model slot")

    def set_chains(self, chains: Mapping[str, Sequence[Purpose]]) -> None:
        """Replace the configured chain routes (#156); an unspecified task keeps its default.

        A chain key is a routing key (``<task>[@<media>]``, or a task prefix) and its entries are
        purposes, asked in order until one answers: each purpose already carries its slot, effort
        and thinking, so a chain is configuration rather than a second config format. Only an
        unavailable engine falls through (``ChainAgent``): another engine asking the same question
        is the point, another engine answering a broken request is not.
        """
        validated: dict[str, tuple[Purpose, ...]] = {}
        for key, entries in chains.items():
            check_route_key(key)
            if not entries:
                raise ValueError(f"the chain route {key!r} needs at least one purpose")
            for entry in entries:
                if entry not in PURPOSES:
                    raise ValueError(f"unknown model purpose {entry!r} in chain {key!r}")
            validated[key] = tuple(entries)
        self._chains = validated

    def purpose_agent(self, purpose: Purpose) -> Agent:
        """One configured purpose's engine as a plain agent, outside the Core's task routing.

        The shadow edge (#160) asks a purpose directly: the same question that went to a System-1
        engine is asked of the S2 purpose the owner named, whatever the task would otherwise route
        to. Health, the cap and the call policy are the same ones every purpose ask goes through.
        """
        return _PurposeEngine(self, purpose)

    def has_purpose(self, purpose: Purpose) -> bool:
        """Whether ``purpose`` has its own route; an unset one asks the default slot instead.

        Callers that build an engine *around* a purpose (#160's shadow edge) need this before
        ``purpose_agent``: ``_ask_purpose`` refuses an unset purpose, which the ordinary task
        routing never reaches because it falls back to the main slot (#1770 F2).
        """
        return purpose in self._purpose_routes

    def purpose_stats(self, purpose: Purpose) -> dict[str, int | float | None]:
        measure = self._measurements[purpose]
        return {
            "asks": measure.asks,
            "calls": measure.calls,
            "mean_latency_ms": round(measure.seconds * 1000 / measure.asks, 1)
            if measure.asks
            else None,
            "cost_usd": round(measure.cost_usd, 6) if measure.asks and measure.cost_known else None,
        }

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Measure successful asks by purpose, without retaining prompts or sensitive context."""
        purpose = purpose_of(request)
        started = time.perf_counter()
        answer = await self._ask_routed(request, purpose)
        if purpose is not None:
            measure = self._measurements[purpose]
            measure.asks += 1
            measure.calls += answer.calls
            measure.seconds += max(0.0, time.perf_counter() - started)
            if answer.usage.cost_known:
                measure.cost_usd += answer.usage.cost_usd
            else:
                measure.cost_known = False
        return answer

    async def _ask_routed(self, request: AskRequest, purpose: Purpose | None) -> AskAnswer:
        """A configured chain wins; then an explicit purpose route; then the optional-S1 default."""
        chain_key = matching_key(self._chains, request.task, media_class(request))
        if chain_key is not None:
            entries = self._live(self._chains[chain_key])
            return await ChainAgent([_PurposeEngine(self, entry) for entry in entries]).ask(request)
        if purpose is not None and purpose in self._purpose_routes:
            return await self._ask_purpose(request, purpose)

        # Snapshot each adapter once: a concurrent S1 disable must not
        # change the selected slot between the presence test and its use.
        system1 = self._system1
        main = self._main
        use_s1 = service_class(request) is ServiceClass.SYSTEM1 and system1 is not None
        slot = "system1" if use_s1 else "main"
        agent = system1 if use_s1 else main
        if agent is None:
            error = EngineUnavailableError(
                "No AI engine is configured. Connect a main agent in PPMA Settings."
            )
            error.calls = 0
            raise error
        try:
            return await self._invoke(slot, agent, request)
        except (NotClearedError, EngineUnavailableError) as exc:
            # Optional System-1 must not stop an available main engine.
            if not use_s1 or main is None:
                raise
            spent = exc.calls
            try:
                answer = await self._invoke("main", main, request)
            except InferenceError as fallback_error:
                fallback_error.calls += spent
                raise
            # Counted only once the fallback answered: an ask that failed on both engines was
            # not answered anywhere, and its class's failure counts say so (#161).
            self._fallback(ServiceClass.SYSTEM1)
            return replace(answer, calls=answer.calls + spent)

    def _live(self, entries: tuple[Purpose, ...]) -> tuple[Purpose, ...]:
        """The chain entries whose engine is not sitting out, or the whole chain if none is left.

        An engine that failed an ask is out of its chains for ``FAILURE_COOLDOWN``, so a down
        engine costs one failed call rather than one per ask; a success, or the end of the
        cooldown, puts it back. When every engine is out the whole chain is tried anyway: there is
        nothing to skip to, and trying is how an engine proves it is back.
        """
        now = self._clock()
        live = tuple(entry for entry in entries if self._ready(self._slot_of(entry), now))
        return live or entries

    def _slot_of(self, purpose: Purpose) -> str | None:
        """The slot ``purpose`` routes to, or ``None`` when it has no configured model."""
        route = self._purpose_routes.get(purpose)
        return None if route is None else route[0]

    def _ready(self, slot: str | None, now: float) -> bool:
        """Whether ``slot``'s engine may be asked now: not failing, or its cooldown is over."""
        until = self._down.get(slot) if slot is not None else None
        return until is None or until <= now

    async def _ask_purpose(self, request: AskRequest, purpose: Purpose) -> AskAnswer:
        """Ask the engine ``purpose`` routes to, with that purpose's effort and thinking."""
        route = self._purpose_routes.get(purpose)
        if route is None:
            error = EngineUnavailableError(f"The {purpose} purpose has no configured model")
            error.calls = 0
            raise error
        slot, effort, thinking = route
        agent = self.selected(slot)
        if agent is None:
            error = EngineUnavailableError("The selected purpose model is not configured")
            error.calls = 0
            raise error
        if thinking is not None and agent.name != "openai":
            error = EngineUnavailableError(
                "Thinking on/off requires an OpenAI-compatible configured engine"
            )
            error.calls = 0
            raise error
        if effort is not None or thinking is not None:
            request = replace(
                request,
                budget=replace(
                    request.budget,
                    effort=effort if effort is not None else request.budget.effort,
                    thinking=thinking if thinking is not None else request.budget.thinking,
                ),
            )
        return await self._invoke(slot, agent, request)

    async def _invoke(self, slot: str, agent: Agent, request: AskRequest) -> AskAnswer:
        try:
            answer = await (self._wrap(agent) if self._wrap is not None else agent).ask(request)
        except Exception as exc:
            reason = failure_reason(exc)
            try:
                _unavailable(exc)
            except EngineUnavailableError:
                self._observe(slot, agent, False, reason)
                raise
            if not _request_fault(exc):
                self._observe(slot, agent, False, reason)
            raise
        self._observe(slot, agent, True)
        return answer

    def _observe(self, slot: str, used: Agent, ok: bool, reason: str | None = None) -> None:
        if not ok and reason is not None:
            # The engine's own words, already redacted: what the log needs to explain a failure.
            _log.warning("%s engine %s failed: %s", slot, used.name, reason)
        # A superseded in-flight call must not change the NEW engine's health.
        if self.selected(slot) is not used:
            return
        # The breaker follows the same evidence as the slot's health (#156): an engine failure
        # sits the engine out of its chains, a success puts it back.
        if ok:
            self._down.pop(slot, None)
        else:
            self._down[slot] = self._clock() + FAILURE_COOLDOWN
        if self._on_result is not None:
            try:
                self._on_result(slot, ok, reason)
            except Exception as exc:
                # Never expose callback error messages (they may contain credentials).
                _log.warning("status observer failed (%s)", type(exc).__name__)

    def _fallback(self, klass: ServiceClass) -> None:
        """Tell the take's tally one ask was answered on its fallback engine (#161)."""
        if self._on_fallback is None:
            return
        try:
            self._on_fallback(klass)
        except Exception as exc:
            # The observer is a diagnostic, never a reason an ask fails or changes.
            _log.warning("fallback observer failed (%s)", type(exc).__name__)

    def _report_route(self) -> None:
        """Tell the fallback-route observer whether a System-1 ask can fall back now (#161)."""
        if self._on_fallback_route is None:
            return
        try:
            self._on_fallback_route(self.can_fall_back)
        except Exception as exc:
            # A slot change must not fail because its observer did.
            _log.warning("fallback route observer failed (%s)", type(exc).__name__)


class _MainPeer:
    """The main slot as one peer of the local router, with no third engine behind it (#773 R11).

    It is one ask's binding (§20 S08, handoff line 280): the engine the slot held when the ask
    asked for a peer, and it invokes that engine through the runtime's own path, so the call cap,
    the call policy and the health record are exactly the main engine's. What it never does is
    dispatch an Options shape to S1 or let a failed S1 answer from main: while the router is on,
    one peer is one binding, and a peer that answered from somewhere else would be recorded as
    that somewhere else's success.

    A provider the owner saved after the ask is *not* asked for it. An ask that froze binding A
    must not have B answer for it under B's clearance, so the peer refuses instead of following
    the slot: "an old chain must not quietly swap in the new provider" (§20 S08). Clearance is
    the deliberate exception — the slot's *current* trust check is invoked, so a revoked or
    narrowed pin still takes effect at that send (handoff line 387, §20 S02); re-pinning the same
    engine is a new clearance to apply, not a different engine to refuse.
    """

    def __init__(self, runtime: RuntimeAgent, engine: Agent) -> None:
        self._runtime = runtime
        self._engine = _engine_behind(engine)

    @property
    def name(self) -> str:
        """The engine this binding named when the ask froze it, whatever the slot holds later."""
        return self._engine.name

    async def ask(self, request: AskRequest) -> AskAnswer:
        agent = self._runtime.selected("main")
        if agent is None:
            # Detached between the router's presence test and this call: the same explicit error
            # the runtime raises, because an absent engine is never a silent fake-model fallback.
            error = EngineUnavailableError(
                "No AI engine is configured. Connect a main agent in PPMA Settings."
            )
            error.calls = 0
            raise error
        if _engine_behind(agent) is not self._engine:
            # The owner saved another provider mid-ask. The other target may still answer, so this
            # is an availability failure of the frozen binding — never a reason to use the new one.
            error = EngineUnavailableError(
                "The API engine this ask started with was replaced by another provider, "
                "which is not asked about it."
            )
            error.calls = 0
            raise error
        return await self._runtime._invoke("main", agent, request)


def _engine_behind(agent: Agent) -> Agent:
    """``agent`` without its trust check: a re-pin is the same provider, not a new one (S08)."""
    return agent.inner if isinstance(agent, ClearedAgent) else agent


def _request_fault(exc: Exception) -> bool:
    """A failure of the request, not the engine: it leaves the slot's health alone (#852).

    A privacy refusal, a reached call cap, a malformed answer or an unusable attachment. Any other
    failure (a rejected model, a CLI that exits non-zero, an untyped crash) marks the slot failing.
    """
    return isinstance(
        exc,
        (
            NotClearedError,
            BudgetExhaustedError,
            UnverifiableBudgetError,
            AnswerShapeError,
            AttachmentError,
        ),
    )


def failure_reason(exc: BaseException) -> str | None:
    """The engine's own reason for ``exc``, from it or the errors it was raised from (#1345)."""
    cause: BaseException | None = exc
    seen: set[int] = set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, InferenceError) and cause.reason is not None:
            return cause.reason
        cause = cause.__cause__ or cause.__context__
    return None


def _unavailable(exc: Exception) -> None:
    """Translate transport/authentication failures, preserving other typed failures."""
    if isinstance(exc, EngineUnavailableError):
        raise exc
    cause: BaseException | None = exc
    seen: set[int] = set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if (
            isinstance(cause, (TransientInferenceError, ProviderUnavailableError))
            or (isinstance(cause, urllib.error.HTTPError) and cause.code in {401, 402, 403})
            or isinstance(cause, ConnectionError)
        ):
            error = EngineUnavailableError("The configured model is unavailable; awaiting recovery")
            error.calls = exc.calls if isinstance(exc, InferenceError) else 1
            error.reason = failure_reason(exc)
            raise error from exc
        cause = cause.__cause__
