"""``Commander``: one ask per wake, the exit check, and plan effects without a model call.

A pure proposer (plan §8, §9.1): it reads the space through ``StateReader``, asks only through
``core.asking.Asks`` and returns a ``CommandProposal`` (or an ``ExitVerdict``, or a
``CommandDraft``) the facade calibrates and commits. A permanent failure of the ask is
contained here: a proposal with ``skipped`` set and nothing issued; a
``TransientInferenceError`` propagates so the lane retries the whole handle.
"""

import logging
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from dataclasses import replace
from datetime import datetime

from ppma.common.profiling import NO_PROFILING, Component, ProfilingWiring
from ppma.core.asking import Asks, Cost, Reduction, Withheld
from ppma.core.commander import (
    assemble,
    call,
    exit_check,
    filter_ops,
    mission_ops,
    prompts,
    reading,
)
from ppma.core.commander.answers import CommanderAnswer
from ppma.core.commander.call import SpaceView, SurfaceRead
from ppma.core.commander.plans import Plan, Step
from ppma.core.commander.proposal import CommandProposal
from ppma.core.commander.wakes import WokeBy
from ppma.core.decisions import PLAN_ORIGIN, BasisRef, CommandDraft, Refusal
from ppma.core.expiry import ExpiryPolicy
from ppma.core.ingestor import prompts as event_prompts
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.surface.entry import EventSource
from ppma.core.surface.layout import SURFACE_EXTERNAL, SurfaceLayouts
from ppma.hyper_agent.ports.ask import Agent, ContextBlock
from ppma.hyper_agent.ports.errors import TransientInferenceError
from ppma.storage.ports.read import StateReader
from ppma_contracts.envelope import Message
from ppma_contracts.standard import UI_ASK

logger = logging.getLogger(__name__)

PRE_APPROVED = 1.0
"""The confidence a plan's effect step carries: approved when the plan was installed; the
facade still calibrates it (``calibrated=False``, rule 8)."""


class Commander:
    """Decides what PPMA does next: ``wake`` (one ``command.decide`` ask), ``exit_check``
    (one ``command.exit_check`` ask) and ``effect_step`` (no ask)."""

    def __init__(
        self,
        state: StateReader,
        agent: Agent,
        registry: PluginRegistry,
        *,
        clock: Callable[[], datetime],
        ids: Callable[[], str],
        expiry: ExpiryPolicy,
        mission_seconds: int = 600,
        missions_enabled: bool = False,
        dispatch_capabilities: Callable[[frozenset[str]], Awaitable[str]] | None = None,
        layouts: SurfaceLayouts | None = None,
        menu_reading: bool = False,
        profiling: ProfilingWiring = NO_PROFILING,
    ) -> None:
        self._state = state
        self._profiling = profiling
        self._asks = Asks(agent, clock=clock, profiling=profiling)
        self._registry = registry
        self._clock = clock
        self._ids = ids
        self._expiry = expiry
        self._mission_seconds = mission_seconds
        self._missions_enabled = missions_enabled
        self._dispatch_capabilities = dispatch_capabilities
        self._layouts = layouts
        self._menu_reading = menu_reading

    async def wake(
        self,
        space: str,
        woke_by: WokeBy,
        *,
        fast: bool = False,
        events: Sequence[Message] = (),
        waking_requests: Sequence[str] = (),
        receipt_text: str = "",
        language: str = "",
        deadline: datetime | None = None,
        refresh: Callable[[], Awaitable[WokeBy]] | None = None,
    ) -> CommandProposal:
        """One ``command.decide`` ask over the space; the proposal the facade commits.

        ``refresh`` re-reads what woke us once the model has answered, for the Core's own rules
        only (the request box's answer recorded meanwhile, #815 review F5); the prompt keeps
        what it was asked with.

        ``fast`` is an early wake (#405): the ask is offered the restricted ``TOOLS`` block and
        answers for it, so it is never asked for a command the allowlist would withhold.

        ``waking_requests`` names the ``user.request`` events among ``events`` that woke this
        decision (#1695): each resolves as a premise of the commands it answers.

        ``language`` is the framing bullet that makes what the user reads follow the
        conversation's language (#1024), already worded by ``core.reply_language``; empty for an
        English conversation, whose framing is unchanged.
        """
        now = self._clock()
        with self._profiling.profiler.span("commander.context", component=Component.COMMANDER):
            space_view, part, blocks, stable = await self._context(
                space,
                woke_by,
                now=now,
                fast=fast,
                events=events,
                waking_requests=waking_requests,
                receipt_text=receipt_text,
            )
        withheld: list[Withheld] = []
        try:
            # A label failure is a contained skipped decision, as before #861.
            # Rendered above: what the stable layout holds now is exactly what this ask carries.
            # A plain or sliced ask holds no departed entry's old base line (#1387), and neither
            # does a whole surface the slice budget pushed out of the stable layout (#2296), and
            # its stamp counts the entries the part carries, not every external entry
            # (#1244, review F1): a space with one uncleared entry must not make every wake
            # refuse a part that never held it.
            held = (
                self._layouts.held(space, SURFACE_EXTERNAL, prompts.DECIDE_TASK)
                if self._layouts is not None and stable
                else frozenset()
            )
            labels = call.decide_labels(
                space_view,
                woke_by,
                now=now,
                fast=fast,
                held=held,
                carried=part.shown if part is not None else None,
            )
            reduction = (
                None
                # Receipts are model-written command arguments from an earlier wake: nothing
                # tracks the entries they were written over, so a refused ask stays refused
                # rather than carry them under a stamp the retry lowered (#447 review F6).
                if part is None or receipt_text
                else Reduction(
                    part=part,
                    fixed=call.decide_labels(
                        space_view, woke_by, now=now, fast=fast, external=False
                    ),
                    record=withheld.append,
                )
            )
            # Early wakes cannot dispatch (#405). Roster inspection must not prevent deciding.
            capabilities = ""
            if self._dispatch_capabilities is not None and not fast:
                try:
                    capabilities = await self._dispatch_capabilities(labels)
                except Exception:
                    logger.warning("could not read dispatch capabilities", exc_info=True)
                    capabilities = (
                        "Workspace capabilities are unavailable; do not assume file editing "
                        "or command execution."
                    )
            asks = self._asks.labelled(labels)
            with self._profiling.profiler.span("commander.decide", component=Component.COMMANDER):
                answer, raw = await asks.json(
                    prompts.DECIDE_TASK,
                    prompts.decide_framing(
                        space_view.proactivity.framing,
                        dispatch_capabilities=capabilities,
                        filters_line=(
                            ""
                            if fast
                            else (filter_ops.FRAMING_LINE if space_view.filters.shown else "")
                            + (mission_ops.FRAMING if space_view.missions.enabled else "")
                            + (
                                filter_ops.REQUEST_LINE
                                if filter_ops.USER_WAKE_KINDS.intersection(woke_by.kinds)
                                else ""
                            )
                        ),
                        sliced=part is not None and part.sliced,
                        menu=self._menu_reading,
                        language_line=language,
                    ),
                    prompts.DECIDE_QUESTION,
                    CommanderAnswer,
                    context=blocks,
                    budget=(
                        # A wake-relative deadline (#405) narrows the wall budget the task's own
                        # output caps (#688) leave in place; without one, the task's budget stands.
                        replace(
                            prompts.DECIDE_BUDGET,
                            max_seconds=max(0.001, (deadline - now).total_seconds()),
                        )
                        if deadline is not None
                        else prompts.DECIDE_BUDGET
                    ),
                    deadline=deadline,
                    attachments=tuple(
                        attachment
                        for event in events
                        for attachment in event_prompts.message_attachments(event)
                    ),
                    reduction=reduction,
                )
        except TransientInferenceError:
            raise
        except Exception as exc:
            reason = f"could not decide on {', '.join(woke_by.kinds) or 'the wake'}: {exc}"
            logger.warning("Commander wake in %s skipped: %s", space, reason)
            refusal = Refusal.from_error(exc)
            if refresh is not None:
                with suppress(Exception):
                    woke_by = await refresh()
            settings = assemble.Settings(
                now=self._clock(),
                ids=self._ids,
                default_deadline=self._expiry.default,
                ask_lifetime=self._expiry.lifetime(UI_ASK),
                mission_seconds=self._mission_seconds,
                fast=fast,
                model_version=None,
            )
            failed_outcome: CommandProposal | None = None
            try:
                failed_outcome = assemble.assemble_failed_outcome(
                    space_view,
                    woke_by,
                    settings=settings,
                    reason=reason,
                    refusal=refusal,
                )
            except Exception:
                logger.exception("Could not assemble failure notice on failed decide in %s", space)
            if failed_outcome is not None:
                return failed_outcome
            basis = (*(BasisRef("plugin", ref) for ref in space_view.plugin_refs), *Cost().refs())
            return CommandProposal(
                review="",
                basis=basis,
                skipped=reason,
                refusal=refusal,
                plugin_refs=space_view.plugin_refs,
            )
        settings = assemble.Settings(
            # The clock as the decision is made, not as the wake started: an authorization whose
            # window the ask spent is closed, and a dispatch whose deadline it passed is not sent
            # (A23). ``now`` above is still the wake's own time, which the ask's prompt needs.
            now=self._clock(),
            ids=self._ids,
            default_deadline=self._expiry.default,
            ask_lifetime=self._expiry.lifetime(UI_ASK),
            mission_seconds=self._mission_seconds,
            fast=fast,
            # The version whose self-rating these confidences are (#156): the engine's reported
            # build when it names one, else the configured model. A swap recalibrates.
            model_version=raw.provenance.model_version or raw.provenance.model,
        )
        if refresh is not None:
            woke_by = await refresh()
        # What the ask carried is what it declared, less whatever a clearance reduction took out on
        # a retry: the blocks and their coverage move together, so an entry the retry dropped is
        # never evidence that the model read it (handoff §6.1 A17, #1767).
        coverage = part.coverage if part is not None else None
        if coverage is not None:
            coverage = coverage.without([entry for left in withheld for entry in left.entries])
        with self._profiling.profiler.span("commander.assemble", component=Component.COMMANDER):
            return assemble.assemble(
                space_view,
                woke_by,
                answer,
                cost=Cost().plus(raw),
                settings=settings,
                withheld=tuple(withheld),
                coverage=coverage,
            )

    async def _context(
        self,
        space: str,
        woke_by: WokeBy,
        *,
        now: datetime,
        fast: bool,
        events: Sequence[Message],
        waking_requests: Sequence[str],
        receipt_text: str,
    ) -> tuple[SpaceView, SurfaceRead | None, tuple[ContextBlock, ...], bool]:
        """What the decide ask reads: the view, the surface or menu reading, the blocks, and
        whether the surface went through the stable layout (#677). Only then does the ask carry
        the base's departed lines, which the stamp must cover (#1387)."""
        space_view = await call.view(
            self._state, self._registry, space, missions_enabled=self._missions_enabled and not fast
        )
        space_view = replace(
            space_view,
            event_sources=tuple(
                EventSource(app=event.source.app, type=event.type) for event in events
            ),
            waking_requests=tuple(dict.fromkeys(waking_requests)),
        )
        # A menu reading replaces the slice and the whole surface both: it is the surface's
        # representation for this ask, not an overlay on it (#1767).
        part: SurfaceRead | None = (
            reading.reading(space_view, woke_by, now=now)
            if self._menu_reading
            else call.surface_part(space_view, woke_by, now=now, layouts=self._layouts)
        )
        # Rendered here when the ask reads the whole surface, so the caller learns whether it is
        # the stable layout's: a stable block too large for the slice budget falls back to the
        # pointer rendering, and the ask then holds none of the base's departed lines (#2296).
        surface: tuple[ContextBlock, ...] | None = None
        stable = False
        if part is None:
            surface, stable = call._surface_blocks(space_view, now=now, layouts=self._layouts)
        blocks = call.decide_blocks(
            space_view,
            woke_by,
            now=now,
            fast=fast,
            layouts=self._layouts,
            part=part,
            surface=surface,
        )
        if events:
            event_blocks = tuple(event_prompts.event_block(event) for event in events)
            blocks = (
                *blocks,
                *(
                    replace(
                        block,
                        content=block.content[:16000]
                        + (
                            "\n[truncated event; full ingestion retains the original]"
                            if len(block.content) > 16000
                            else ""
                        ),
                    )
                    for block in event_blocks
                ),
            )
        if receipt_text:
            from ppma.core.asking import text_block

            blocks = (*blocks, text_block("RESPONSE_RECEIPTS", receipt_text))
        return space_view, part, blocks, stable

    async def exit_check(self, space: str, entry_id: str) -> exit_check.ExitVerdict:
        """One ``command.exit_check`` ask for the entry whose ``until`` passed."""
        with self._profiling.profiler.span("commander.exit_check", component=Component.COMMANDER):
            return await exit_check.check(
                self._asks,
                self._state,
                self._registry,
                space,
                entry_id,
                now=self._clock(),
                layouts=self._layouts,
            )

    def effect_step(self, plan: Plan, step: Step, at: datetime) -> CommandDraft:
        """The pre-approved command of an effect step due at ``at``; no model call.

        ``expires_at`` follows the expiry policy from ``at``; ``about`` is the plan's.
        """
        if step.command is None:
            raise ValueError(f"step {step.step_id} of plan {plan.plan_id} has no command")
        draft = CommandDraft(
            target=step.command.target,
            type=step.command.type,
            args=dict(step.command.args),
            confidence=PRE_APPROVED,
            calibrated=False,
            rationale=(
                f"plan {plan.plan_id} v{plan.version} step {step.step_id}: pre-approved effect "
                f"due {at.isoformat()}"
            ),
            about=plan.about,
            origin=PLAN_ORIGIN,
        )
        return replace(draft, expires_at=self._expiry.deadline(draft, at))
