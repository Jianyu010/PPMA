"""From the answered ``CommanderAnswer`` to a ``CommandProposal`` (plan §8, the per-item rules).

Each answered command goes through ``tools.check_command``: a valid one becomes a
``CommandDraft`` (``calibrated=False``: the facade calibrates), an invalid one an unmet
capability cited in the basis, and the others still issue (rule 9). The dispatch's budget
derives from its deadline (plan §12 deviation 8). A dispatch decided together with a query or
a ``ui.ask`` that will be issued is held as unmet: the mission would start before the answer it
may need (#252); the answer wakes the Commander, which dispatches with it in ``OPEN_WORK``. Plan
ops are validated step by step. The rule 2 fallback adds a core ``ui.notify`` acknowledgement to the
app a ``user_request`` came from when no ``ui.*`` command targets it. ``about`` ids that name no
entry of the space are dropped from the binding (nothing dangles); the kept ones are cited as
``memory`` basis refs.
"""

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from ppma.core.asking import Cost
from ppma.core.commander.answers import CommandAnswer, CommanderAnswer, DispatchAnswer
from ppma.core.commander.call import SpaceView, entry_key
from ppma.core.commander.plan_ops import validate_op
from ppma.core.commander.plans import PlanOp
from ppma.core.commander.proposal import CommandProposal
from ppma.core.commander.tools import awaits_answer, check_command
from ppma.core.commander.wakes import WokeBy
from ppma.core.decisions import BasisRef, CommandDraft, DispatchRequest
from ppma.hyper_agent.ports.harness import Budget, ContextItem
from ppma_contracts.standard import UI_NOTIFY, USER_REQUEST

logger = logging.getLogger(__name__)

USER_REQUEST_KIND = "user_request"
"""The wake kind of a ``user.request`` (rule 2)."""

RULE_2_RATIONALE = "core rule 2: a user request always gets a user-facing answer"
"""Rationale of the acknowledgement the Core adds for an unanswered user request."""


@dataclass(frozen=True, slots=True)
class Settings:
    """What assembly needs from the Commander: the clock's now, the ids, the budget rules."""

    now: datetime
    ids: Callable[[], str]
    default_deadline: timedelta
    mission_seconds: int


class _Assembly:
    def __init__(self, space_view: SpaceView, woke_by: WokeBy, settings: Settings) -> None:
        self._view = space_view
        self._woke_by = woke_by
        self._settings = settings
        self.commands: list[CommandDraft] = []
        self.unmet: list[str] = []
        self.unmet_refs: list[BasisRef] = []
        self.about: list[str] = []
        self.notes: list[str] = []

    def bind(self, ids: Iterable[str]) -> tuple[str, ...]:
        """The ``about`` ids that name an entry of the space, recorded for the basis."""
        kept: list[str] = []
        for entry_id in ids:
            if entry_id in self._view.entries:
                if entry_id not in kept:
                    kept.append(entry_id)
                if entry_id not in self.about:
                    self.about.append(entry_id)
            else:
                self.notes.append(f"about {entry_id!r} names no entry; dropped")
        return tuple(kept)

    def miss(self, ref: str, reason: str) -> None:
        self.unmet.append(f"{ref}: {reason}")
        self.unmet_refs.append(BasisRef("unmet", ref, reason))

    def command(self, answered: CommandAnswer, *, rationale: str | None = None) -> bool:
        """Validate one command; ``True`` when it became a draft."""
        reason = check_command(answered.target, answered.type, answered.args, self._view.manifests)
        ref = f"{answered.target}.{answered.type}"
        if reason is not None:
            self.miss(ref, reason)
            return False
        self.commands.append(
            CommandDraft(
                target=answered.target,
                type=answered.type,
                args=dict(answered.args),
                confidence=min(1.0, max(0.0, answered.confidence)),
                calibrated=False,
                rationale=rationale if rationale is not None else answered.reason,
                expires_at=answered.expires_at,
                about=self.bind(answered.about),
            )
        )
        return True

    def dispatch(self, answered: DispatchAnswer | None) -> DispatchRequest | None:
        if answered is None:
            return None
        now = self._settings.now
        deadline = answered.deadline or now + self._settings.default_deadline
        seconds = int((deadline - now).total_seconds())
        if seconds <= 0:
            self.miss("dispatch", f"deadline {deadline.isoformat()} already passed")
            return None
        pending = [
            f"{d.target}.{d.type}"
            for d in self.commands
            if awaits_answer(d.target, d.type, self._view.manifests)
            # an already expired query is withheld at issue: no answer would ever wake us
            and (d.expires_at is None or d.expires_at > now)
        ]
        if pending:
            self.miss(
                "dispatch",
                f"held until the answers to {', '.join(pending)} are in; dispatch on that wake",
            )
            return None
        about = self.bind(answered.about)
        return DispatchRequest(
            title=answered.goal[:60],
            goal=answered.goal,
            completion_criteria=(),
            context=(ContextItem("context", answered.context),),
            budget=Budget(max_wall_seconds=min(seconds, self._settings.mission_seconds)),
            tool_scope=tuple(dict.fromkeys(answered.tools)),
            deadline=deadline,
            sources=about,
        )

    def plans(self, answered: CommanderAnswer) -> tuple[PlanOp, ...]:
        ops: list[PlanOp] = []
        for item in answered.plans:
            op, unmet = validate_op(
                item, self._view.manifests, now=self._settings.now, ids=self._settings.ids
            )
            for ref in unmet:
                self.unmet.append(f"{ref.ref}: {ref.note}")
                self.unmet_refs.append(ref)
            if op is not None:
                ops.append(replace_about(op, self.bind(op.about)))
        return tuple(ops)

    def fallback(self, review: str) -> None:
        """Rule 2: an acknowledgement to each requesting app no ``ui.*`` command answered."""
        if USER_REQUEST_KIND not in self._woke_by.kinds:
            return
        apps = self._woke_by.requesting_apps
        if not apps:
            self.miss(UI_NOTIFY, f"rule 2: the {USER_REQUEST} wake names no requesting app")
            return
        for app in apps:
            if any(d.target == app and d.type.startswith("ui.") for d in self.commands):
                continue
            body = review.strip() or "PPMA has noted your request and is looking into it."
            self.command(
                CommandAnswer(
                    target=app,
                    type=UI_NOTIFY,
                    args={"title": "Request received", "body": body, "severity": "info"},
                    confidence=1.0,
                ),
                rationale=RULE_2_RATIONALE,
            )

    def relied_on(self, review: str) -> tuple[str, ...]:
        keys = [entry_key(entry_id) for entry_id in self.about]
        keys.extend(
            entry_key(entry_id)
            for entry_id in self._view.entries
            if entry_id in review and entry_key(entry_id) not in keys
        )
        keys.extend(record.key for record in self._view.work.values())
        return tuple(dict.fromkeys(keys))


def replace_about(op: PlanOp, about: Sequence[str]) -> PlanOp:
    """``op`` bound to ``about``."""
    return op.model_copy(update={"about": tuple(about)})


def assemble(
    space_view: SpaceView,
    woke_by: WokeBy,
    answer: CommanderAnswer,
    *,
    cost: Cost,
    settings: Settings,
) -> CommandProposal:
    """The proposal for ``answer`` over ``space_view``."""
    work = _Assembly(space_view, woke_by, settings)
    for answered in answer.commands:
        work.command(answered)
    dispatch = work.dispatch(answer.dispatch)
    plans = work.plans(answer)
    work.fallback(answer.review)
    for wanted in answer.unmet:
        if wanted.strip():
            work.miss("wanted", wanted.strip())
    acts = bool(work.commands or dispatch is not None or plans)
    silence = answer.silence.strip() if answer.silence and answer.silence.strip() else None
    if silence is not None and acts:
        work.notes.append(f"silence ignored, something is issued: {silence}")
        silence = None
    review = answer.review.strip()
    if work.notes:
        review = f"{review} [{'; '.join(work.notes)}]" if review else "; ".join(work.notes)
    basis: list[BasisRef] = [BasisRef("memory", entry_id) for entry_id in work.about]
    basis.extend(BasisRef("plugin", ref) for ref in space_view.plugin_refs)
    basis.extend(work.unmet_refs)
    basis.extend(cost.refs())
    return CommandProposal(
        review=review,
        commands=tuple(work.commands),
        unmet=tuple(work.unmet),
        dispatch=dispatch,
        plans=plans,
        silence=silence,
        basis=tuple(basis),
        cost=cost,
        relied_on=work.relied_on(answer.review),
        plugin_refs=space_view.plugin_refs,
        about=tuple(work.about),
        work=tuple(space_view.work.values()),
    )


__all__ = ["RULE_2_RATIONALE", "USER_REQUEST_KIND", "Settings", "assemble"]
