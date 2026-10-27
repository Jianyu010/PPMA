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
from collections.abc import Callable
from dataclasses import dataclass, replace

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

_log = logging.getLogger(__name__)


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


class RuntimeAgent:
    """One stable Agent implementation with independently configured main and S1 slots."""

    def __init__(self) -> None:
        self._main: Agent | None = None
        self._system1: Agent | None = None
        self._on_result: Callable[[str, bool, str | None], None] | None = None
        self._on_fallback: Callable[[ServiceClass], None] | None = None
        self._on_fallback_route: Callable[[bool], None] | None = None
        self._wrap: Callable[[Agent], Agent] | None = None
        self._retry: Callable[[Agent], Agent] | None = None
        self._purpose_routes: dict[Purpose, tuple[str, Effort | None, bool | None]] = {}
        self._measurements = {name: _PurposeMeasurement() for name in PURPOSES}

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
        """An explicit advanced choice wins; default keeps the existing optional-S1 behavior."""
        route = self._purpose_routes.get(purpose) if purpose is not None else None
        if route is not None:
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
        if self.selected(slot) is used and self._on_result is not None:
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
