"""Typed intake and action phases over committed memory (ADR-0016 through ADR-0019).

This optional collaborator is entered only by Deliberation.run. It proposes deltas; the
Epistemic Core remains the sole commit authority. Suite knowledge belongs in the injected
model adapters and guide data, rather than this domain-independent orchestration.
"""

import asyncio
import json
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any

import ppma_contracts.standard as standard
from ppma.epistemic._context_select import Selected, full_context, select_context
from ppma.epistemic._dispatch_scope import scope_problems
from ppma.epistemic._pipeline_intake import BatchCache, intake
from ppma.epistemic._pipeline_intake import admitted_operations as admitted_operations
from ppma.epistemic._pipeline_pending import Entry, event_cause, pending_entries, take
from ppma.epistemic._pipeline_plans import ActionPlan as ActionPlan
from ppma.epistemic._pipeline_plans import IntakePlan as IntakePlan
from ppma.epistemic._pipeline_plans import ToolCandidate
from ppma.epistemic._pipeline_sources import live_sources, live_statement_ids
from ppma.epistemic._pipeline_timers import expiry, scheduled
from ppma.epistemic.decisions import (
    ActivationDecision,
    BasisRef,
    CommandDraft,
    DecisionKind,
    Delta,
    DispatchRequest,
    scored_basis,
)
from ppma.epistemic.triggers import (
    COMMAND_EXPIRY,
    DispatchResultTrigger,
    EventTrigger,
    Profile,
    SurfaceChangedTrigger,
    TimerTrigger,
    Trigger,
)
from ppma.gateway.harness import Budget, ContextItem
from ppma.gateway.models import (
    ChatMessage,
    Decider,
    DecideRequest,
    Extractor,
    GenerateRequest,
    Generator,
)
from ppma.persistence.read import StateReader
from ppma_contracts.envelope import Kind
from ppma_contracts.ids import new_ulid

ACTION_CURSOR = "surface/action_cursor"

MAX_PARALLEL_SCORES = 4
"""The most ``decide`` (score) calls in flight at once within one action pass (PPMA#226)."""

CORE_REQUEST_FALLBACK = (
    "Core fallback: a user request always surfaces without a user-facing command"
)
"""Rationale recorded on the acknowledgement the core issues for an unanswered user request."""


def _standard_commands() -> tuple[dict[str, Any], ...]:
    """The contract's standard commands a model may issue beside an app's own tools.

    One entry per ``ppma_contracts.standard.STANDARD_TYPES`` item whose ``kind`` is
    ``Kind.COMMAND``: the type, its payload's field names, and the first line of its docstring.
    Pure and deterministic (sorted by type), so the same take always sends the same vocabulary
    (PPMA#220).
    """
    entries = [
        {
            "type": name,
            "fields": list(entry.payload_model.model_fields),
            "description": (entry.payload_model.__doc__ or "").split("\n", 1)[0].strip(),
        }
        for name, entry in standard.STANDARD_TYPES.items()
        if entry.kind is Kind.COMMAND
    ]
    return tuple(sorted(entries, key=lambda entry: str(entry["type"])))


STANDARD_COMMANDS: tuple[dict[str, Any], ...] = _standard_commands()
"""The ``Kind.COMMAND`` vocabulary added to every action question (PPMA#220)."""

STANDARD_TARGET = "<the app the suite guide names>"
"""The literal target the allowed-commands list gives a standard command (PPMA#238).

No app is hard-coded in the core: the model substitutes the app the suite guide names for the
standard command, and the Gate checks that target like any other.
"""


def _standard_types() -> frozenset[str]:
    """The type name of every standard command a model may issue (PPMA#238)."""
    return frozenset(str(entry["type"]) for entry in STANDARD_COMMANDS)


def _allowed_commands(manifests: Sequence[dict[str, Any]]) -> list[dict[str, str]]:
    """Every ``(target, type)`` the action plan may propose, sorted (PPMA#238).

    One entry per tool in every manifest (its app and the tool's name), plus one entry per
    standard command type in ``STANDARD_COMMANDS`` whose target is the literal app the suite guide
    names. Deterministic and sorted, so the same take always sends the same vocabulary.
    """
    allowed = [
        {"target": str(manifest.get("app", "")), "type": str(tool.get("name", ""))}
        for manifest in manifests
        for tool in manifest.get("tools", []) or []
    ]
    allowed.extend(
        {"target": STANDARD_TARGET, "type": type_} for type_ in sorted(_standard_types())
    )
    return sorted(allowed, key=lambda entry: (entry["target"], entry["type"]))


def _reviewed_hubs(diff: Sequence[str]) -> tuple[str, ...]:
    """The ids of the hubs whose ``surface/hubs/<id>`` key is in ``diff``, in first-seen order."""
    return tuple(
        dict.fromkeys(
            key.removeprefix("surface/hubs/") for key in diff if key.startswith("surface/hubs/")
        )
    )


def _declared_tools(manifests: Sequence[dict[str, Any]]) -> dict[str, set[str]]:
    """Map each app to the namespaced tool names its manifest declares (PPMA#219)."""
    return {
        str(manifest.get("app", "")): {
            str(tool.get("name", "")) for tool in manifest.get("tools", []) or []
        }
        for manifest in manifests
    }


def _normalise_target(
    candidate: ToolCandidate, declared: dict[str, set[str]]
) -> tuple[ToolCandidate, str | None]:
    """Rewrite a command that names a declared tool under the wrong field (PPMA#217/#238).

    A command already valid — its ``type`` is a declared manifest tool of its ``target`` app, or a
    standard command type targeted at any known app — is left alone. A candidate whose ``target``
    is its own tool ``type`` (``calendar.add_block``) is sent to the type's namespace app, as
    before (PPMA#217). Otherwise, when exactly one of ``type``, ``target`` and ``target.type`` is
    a declared manifest tool, the command is rewritten to that tool's app and name. Ambiguous or
    unknown candidates are left for the Gate; nothing else is ever invented.
    """
    manifest_tools = {tool: app for app, tools in declared.items() for tool in tools}
    standard_types = _standard_types()
    target, type_ = candidate.target, candidate.type
    if manifest_tools.get(type_) == target:
        return candidate, None
    if type_ in standard_types and target in declared:
        return candidate, None
    if target == type_:
        app = type_.partition(".")[0]
        if app in declared:
            note = f"command {type_}: normalised from target={target}, type={type_}"
            return candidate.model_copy(update={"target": app}), note
    strings = {type_, target, f"{target}.{type_}"}
    matches = {tool: app for tool, app in manifest_tools.items() if tool in strings}
    if len(matches) == 1:
        tool, app = next(iter(matches.items()))
        note = f"command {tool}: normalised from target={target}, type={type_}"
        return candidate.model_copy(update={"target": app, "type": tool}), note
    return candidate, None


def _bind_hub(candidate: ToolCandidate, hubs: Sequence[str]) -> tuple[ToolCandidate, str | None]:
    """Bind an unbound command to the single hub under review, else say why it stays unbound.

    A candidate that names its own hub keeps it. With several hubs under review only the model can
    say which one a command serves, so an unbound command stays unbound and the reason is recorded
    (PPMA#215).
    """
    if candidate.hub_id is not None:
        return candidate, None
    if len(hubs) == 1:
        return candidate.model_copy(update={"hub_id": hubs[0]}), None
    if hubs:
        return candidate, f"command {candidate.type} has no hub: {len(hubs)} hubs under review"
    return candidate, None


class Pipeline:
    """Interpret events, maintain the surface, then review committed surface changes."""

    def __init__(
        self,
        state: StateReader,
        extractor: Extractor,
        generator: Generator,
        decider: Decider,
        *,
        clock: Callable[[], datetime],
        suite_guide: str = "",
        ids: Callable[[], str] = new_ulid,
        guide_path: str = "config",
        bounded_context: bool = True,
    ) -> None:
        self._state = state
        self._extractor = extractor
        self._generator = generator
        self._decider = decider
        self._clock = clock
        self._guide = suite_guide
        self._guide_path = guide_path
        self._ids = ids
        self._bounded = bounded_context
        self._batch_cache = BatchCache()

    def _question(self, context: dict[str, Any], task: str) -> Selected:
        """Bound and record the context for one model question (PPMA#112)."""
        if task == "surface.action":
            return self._action_question(context)
        return select_context(context, task) if self._bounded else full_context(context, task)

    def _action_question(self, context: dict[str, Any]) -> Selected:
        """Bound the action context with room reserved for the standard-command vocabulary.

        The vocabulary is merged into the question only after selection (like the intake category
        vocabulary), so its characters are reserved up front and the sent question stays inside
        the ``surface.action`` budget (PPMA#220).
        """
        if not self._bounded:
            return full_context(context, "surface.action")
        reserve = len(json.dumps(STANDARD_COMMANDS, default=str)) + len(', "standard_commands": ')
        selected = select_context(context, "surface.action", reserve=reserve)
        selected.context["standard_commands"] = list(STANDARD_COMMANDS)
        return selected

    async def _context(self, space: str, trigger: dict[str, Any]) -> dict[str, Any]:
        records = await self._state.list(space)
        manifests = await self._state.list("_ppma", prefix="apps/")
        return {
            "memory": [dict(r.value) for r in records if r.key.startswith("memory/items/")],
            "hubs": [dict(r.value) for r in records if r.key.startswith("surface/hubs/")],
            "state_records": [
                {"key": r.key, "value": dict(r.value), "version": r.version}
                for r in records
                if r.key.startswith(("commands/", "dispatches/", "scheduler/", "calibration/"))
            ],
            "manifests": [dict(r.value) for r in manifests],
            "trigger": trigger,
            "guide": self._guide,
            "clock": self._clock().isoformat(),
        }

    async def run(self, trigger: Trigger, profile: Profile) -> ActivationDecision | None:
        """Return a phase proposal, or defer contract lifecycle handling to Deliberation."""
        del profile
        if isinstance(trigger, DispatchResultTrigger):
            from ppma.epistemic._pipeline_dispatch import review_dispatch

            return await review_dispatch(
                self._state, trigger, self._decider, self._clock, self._ids
            )
        if isinstance(trigger, SurfaceChangedTrigger):
            return await self._action(trigger)
        if isinstance(trigger, EventTrigger) and trigger.message.type != "policy.changed":
            return await self._intake(trigger)
        if isinstance(trigger, TimerTrigger) and trigger.payload.get("kind") == COMMAND_EXPIRY:
            return await self._expire(trigger)
        if isinstance(trigger, TimerTrigger) and trigger.payload.get("timer_key"):
            return await self._timer(trigger)
        return None

    async def _intake(self, trigger: EventTrigger) -> ActivationDecision:
        version = await self._state.version(trigger.space)
        return await intake(
            self._extractor,
            self._clock,
            self._ids,
            self._guide,
            self._guide_path,
            await self._context(trigger.space, event_cause(trigger.message)),
            trigger,
            version,
            await pending_entries(self._state, trigger.space),
            bounded=self._bounded,
            batch_cache=self._batch_cache,
        )

    async def _action(self, trigger: SurfaceChangedTrigger) -> ActivationDecision:
        decision_id = self._ids()
        version = await self._state.version(trigger.space)
        cursor = await self._state.get(trigger.space, ACTION_CURSOR)
        selected, reviewed = take(await pending_entries(self._state, trigger.space), trigger.causes)
        if not selected and cursor is not None and int(cursor.value["version"]) >= trigger.version:
            return ActivationDecision(decision_id, DecisionKind.NOOP, "Surface already reviewed")
        # The context's trigger is the change under review, never whatever intake ran last.
        cause = dict(selected[-1]["cause"]) if selected else {"kind": "surface"}
        diff = list(dict.fromkeys([*trigger.diff, *(k for e in selected for k in e["diff"])]))
        hubs_under_review = _reviewed_hubs(diff)
        context = await self._context(trigger.space, cause)
        context["diff"] = diff
        action_question = self._question(context, "surface.action")
        generation = await self._generator.generate(
            GenerateRequest(
                messages=(ChatMessage("user", json.dumps(action_question.context)),),
                task="surface.action",
            )
        )
        extract_content = generation.text
        if self._bounded:
            allowed = _allowed_commands(context["manifests"])
            extract_content = json.dumps({"review": generation.text, "allowed_commands": allowed})
        plan = (
            await self._extractor.extract(extract_content, ActionPlan, task="surface.action_plan")
        ).value
        commands: list[CommandDraft] = []
        scores: list[BasisRef] = []
        command_notes: list[str] = []
        hub_notes: list[str] = []
        declared = _declared_tools(context["manifests"])
        live = await live_statement_ids(self._state, trigger.space)
        # Pre-scoring (target normalisation and hub binding) is sequential: it appends its notes in
        # candidate order. ``_score`` only reads the selected action context, so the prepared
        # candidates are scored concurrently and their results consumed in the same candidate order
        # (PPMA#226). A withheld candidate appends a note to the rationale (PPMA#234).
        prepared: list[ToolCandidate] = []
        for candidate in plan.commands:
            candidate, target_note = _normalise_target(candidate, declared)
            if target_note is not None:
                hub_notes.append(target_note)
            candidate, hub_note = _bind_hub(candidate, hubs_under_review)
            if hub_note is not None:
                hub_notes.append(hub_note)
            prepared.append(candidate)
        for draft, score, note, withheld in await self._score_all(prepared, action_question, live):
            command_notes.append(note)
            if withheld is not None:
                hub_notes.append(withheld)
            scores.append(score)
            if draft is not None:
                commands.append(draft)
        # Which requests were already answered is read from state, not from the model's context
        # (a bounded context, PPMA#112, may leave old commands out).
        issued = {
            record.value.get("effect_key")
            for record in await self._state.list(trigger.space, prefix="commands/")
        }
        # Acknowledgements are scored here but returned separately: only the Core can tell, after
        # the Gate and expiry filtering, whether the request is still unanswered (PPMA#141).
        # The ack candidates are independent of each other — each is built from ``context`` and the
        # read-only ``issued`` set — so they too are scored concurrently, consumed in request order.
        acks = _request_acks(selected, context, issued)
        fallbacks: list[tuple[str, str, CommandDraft]] = []
        for (event_id, app, _candidate), (draft, score, note, withheld) in zip(
            acks,
            await self._score_all([candidate for _, _, candidate in acks], action_question, live),
            strict=True,
        ):
            command_notes.append(note)
            if withheld is not None:
                hub_notes.append(withheld)
            scores.append(score)
            if draft is not None:
                fallbacks.append((event_id, app, draft))
        deltas = (
            Delta(ACTION_CURSOR, {"version": version, "at": self._clock().isoformat()}),
            *((reviewed,) if reviewed is not None else ()),
            *(
                Delta(
                    f"scheduler/timers/{timer.timer_id}",
                    {
                        "timer_id": timer.timer_id,
                        "due_at": timer.due_at.isoformat(),
                        "status": "pending",
                        "payload": {**timer.payload, "kind": "hub_action", "hub_id": timer.hub_id},
                    },
                )
                for timer in plan.timers
            ),
        )
        basis = (
            *(
                BasisRef("timer", cause_id.removeprefix("timer:"))
                if cause_id.startswith("timer:")
                else BasisRef("event", cause_id)
                for cause_id in dict.fromkeys(entry["cause_id"] for entry in selected)
            ),
            *tuple(BasisRef("state", key) for key in diff),
            BasisRef("context", action_question.note()),
            *(BasisRef("context", note) for note in dict.fromkeys(command_notes)),
            BasisRef(
                "model",
                generation.provenance.adapter,
                generation.provenance.request_id or generation.provenance.model,
            ),
            *dict.fromkeys(scores),
        )
        dispatch, dispatch_note = _dispatch_request(plan, live, context["manifests"])
        if dispatch_note is not None:
            hub_notes.append(dispatch_note)
        if dispatch is not None and dispatch.hub_id is None:
            if len(hubs_under_review) == 1:
                dispatch = replace(dispatch, hub_id=hubs_under_review[0])
            elif hubs_under_review:
                hub_notes.append(
                    f"dispatch {dispatch.title} has no hub: "
                    f"{len(hubs_under_review)} hubs under review"
                )
        rationale = plan.rationale
        if hub_notes:
            rationale = f"{rationale} — {'; '.join(hub_notes)}"
        if commands or dispatch is not None:
            # Commands and a dispatch proposed together are one decision; neither is dropped.
            return ActivationDecision(
                decision_id,
                DecisionKind.ISSUE_COMMAND if commands else DecisionKind.DISPATCH,
                rationale,
                basis=basis,
                deltas=deltas,
                commands=tuple(commands),
                dispatch=dispatch,
                expected_version=version,
                fallbacks=tuple(fallbacks),
            )
        return ActivationDecision(
            decision_id,
            DecisionKind.UPDATE_STATE,
            rationale,
            basis=basis,
            deltas=deltas,
            expected_version=version,
            fallbacks=tuple(fallbacks),
        )

    async def _timer(self, trigger: TimerTrigger) -> ActivationDecision:
        return await scheduled(self._state, trigger, self._ids)

    async def _expire(self, trigger: TimerTrigger) -> ActivationDecision:
        return await expiry(self._state, trigger, self._ids)

    async def _score_all(
        self,
        candidates: Sequence[ToolCandidate],
        action_question: Selected,
        live: set[str],
    ) -> list[tuple[CommandDraft | None, BasisRef, str, str | None]]:
        """Score candidates concurrently, bounded, in candidate order (PPMA#226).

        At most ``MAX_PARALLEL_SCORES`` calls are in flight within one pass. Every call is awaited
        before a failure is re-raised, so no sibling ``decide`` call is still running when the lane
        decides whether to retry the whole action. The failure raised is the first in candidate
        order — the exception object itself, never an ``ExceptionGroup``, so
        :func:`ppma.gateway.errors.is_transient` still classifies it (PPMA#109).
        """
        limit = asyncio.Semaphore(MAX_PARALLEL_SCORES)

        async def score(
            candidate: ToolCandidate,
        ) -> tuple[CommandDraft | None, BasisRef, str, str | None]:
            async with limit:
                return await self._score(candidate, action_question, live)

        results = await asyncio.gather(
            *(score(candidate) for candidate in candidates), return_exceptions=True
        )
        outcomes: list[tuple[CommandDraft | None, BasisRef, str, str | None]] = []
        for result in results:
            if isinstance(result, BaseException):
                raise result
            outcomes.append(result)
        return outcomes

    async def _score(
        self, candidate: ToolCandidate, action_question: Selected, live: set[str]
    ) -> tuple[CommandDraft | None, BasisRef, str, str | None]:
        """Ask ``decide`` whether one command is correct as issued (invariants 3, 10).

        The question reuses the action review's own selected context (PPMA#234) plus the candidate,
        so a command is scored against the same state the review saw. The third value is the size
        note of what was actually sent, recorded in the decision's basis. When the answer is
        ``withhold`` the last value names the withheld command — never a raw probability, because
        the rationale is public (invariant 10) — and the scored basis is returned all the same, so
        the withhold keeps its provenance (invariant 9).
        """
        candidate_value = candidate.model_dump(mode="json")
        state = json.dumps({**action_question.context, "candidate": candidate_value}, default=str)
        note = action_question.sized(len(state)).note()
        choice = await self._decider.decide(
            DecideRequest(
                state=state,
                question="Is this command correct as issued?",
                options=("issue", "withhold"),
                task="surface.command",
            )
        )
        score = scored_basis("surface.command", choice.provenance)
        probability = choice.probabilities.get("issue")
        if choice.value != "issue":
            return None, score, note, f"withheld by scoring: {candidate.type}"
        if probability is None or not 0 <= probability <= 1:
            raise ValueError("Command correctness probability missing or invalid")
        draft = CommandDraft(
            candidate.target,
            candidate.type,
            candidate.args,
            probability,
            choice.calibrated,
            candidate.rationale,
            candidate.expires_at,
            candidate.hub_id,
            candidate.effect_key,
            choice.provenance.adapter,
            live_sources(candidate.sources, live),
        )
        return draft, score, note, None


def _request_text(memory: Sequence[dict[str, Any]], event_id: str) -> str:
    """The request's own words, if its admitted item is in memory; a neutral notice otherwise."""
    for item in memory:
        data = item.get("claim", {}).get("data", {})
        if data.get("event_id") == event_id:
            payload = data.get("payload")
            if isinstance(payload, dict) and payload.get("text"):
                return str(payload["text"])
            text = item.get("claim", {}).get("text")
            if text:
                return str(text)
    return "Your request is on the surface."


def _request_hub(
    memory: Sequence[dict[str, Any]], hubs: Sequence[dict[str, Any]], event_id: str
) -> str | None:
    """The hub holding the request's item, so the acknowledgement lands on that surface."""
    item_ids = {
        str(item.get("item_id"))
        for item in memory
        if item.get("claim", {}).get("data", {}).get("event_id") == event_id
    }
    if not item_ids:
        return None
    for hub in hubs:
        if any(str(entry.get("item_id")) in item_ids for entry in hub.get("items", [])):
            return str(hub.get("hub_id"))
    return None


def _request_acks(
    selected: Sequence[Entry],
    context: dict[str, Any],
    issued: set[Any],
) -> list[tuple[str, str, ToolCandidate]]:
    """Core fallbacks for user requests that no surviving user-facing command answers (ADR-0019 §4).

    A change caused by a ``user.request`` must leave the user with something: the core proposes a
    scored acknowledgement ``ui.notify`` for every request still unanswered in state. The Core adds
    it only after the Gate and expiry filtering leave no command to the requesting app and no
    ``ui.*`` command (PPMA#141). The candidate ties back to the request's hub and is keyed
    ``request:<event id>`` so the same request is never answered twice.
    """
    memory = context["memory"]
    hubs = context["hubs"]
    acks: list[tuple[str, str, ToolCandidate]] = []
    for entry in selected:
        cause = entry["cause"]
        if cause.get("type") != "user.request":
            continue
        event_id = str(cause.get("event_id") or "")
        app = str(cause.get("source_app") or "")
        if not event_id or not app or f"request:{event_id}" in issued:
            continue
        acks.append(
            (
                event_id,
                app,
                ToolCandidate(
                    target=app,
                    type="ui.notify",
                    args={
                        "title": "Request received",
                        "body": _request_text(memory, event_id),
                        "severity": "info",
                    },
                    rationale=CORE_REQUEST_FALLBACK,
                    hub_id=_request_hub(memory, hubs, event_id),
                    effect_key=f"request:{event_id}",
                ),
            )
        )
    return acks


def _requires_scope(tool_scope: Sequence[str], manifests: Sequence[dict[str, Any]]) -> bool:
    """Whether any tool the dispatch may use has an effect (an unknown tool counts as one).

    A tool declared with ``effect: none`` is read-only and needs no authorized scope; a tool that
    no manifest declares (or a standard command) cannot be told to be read-only, so it does.
    """
    effects = {
        str(tool.get("name", "")): tool.get("effect")
        for manifest in manifests
        for tool in manifest.get("tools", []) or []
    }
    return any(effects.get(type_) != "none" for type_ in tool_scope)


def _dispatch_request(
    plan: ActionPlan, live: set[str], manifests: Sequence[dict[str, Any]]
) -> tuple[DispatchRequest | None, str | None]:
    """The plan's proposed dispatch as a request, or the reason it is not queued (PPMA#244).

    A valid ``authorized_scope`` is carried to the sandbox as the ``authorized_scope`` context item
    (unless the fixture already supplied one). A dispatch whose tools include an effect, with no
    valid scope, is not queued; the returned note records why in the decision rationale.
    """
    proposal = plan.dispatch
    if proposal is None:
        return None, None
    scope = proposal.authorized_scope
    problems = scope_problems(scope) if scope is not None else []
    has_context_scope = any(item.ref == "authorized_scope" for item in proposal.context)
    valid = scope is not None and not problems
    notes = ["dispatch authorized_scope is invalid: " + "; ".join(problems)] if problems else []
    if proposal.return_to not in {str(manifest.get("app", "")) for manifest in manifests}:
        notes.append(f"dispatch return_to '{proposal.return_to}' is not an app")
    note = "; ".join(notes) if notes else None
    context = [ContextItem(item.ref, item.content) for item in proposal.context]
    if valid and not has_context_scope:
        context.append(ContextItem("authorized_scope", json.dumps(scope, sort_keys=True)))
    if not valid and not has_context_scope and _requires_scope(proposal.tool_scope, manifests):
        if not problems:
            notes.append("dispatch proposes effects without an authorized_scope")
        return None, "; ".join(notes)
    return (
        DispatchRequest(
            proposal.title,
            proposal.goal,
            tuple(proposal.completion_criteria),
            tuple(context),
            Budget(proposal.max_wall_seconds),
            tuple(proposal.tool_scope),
            tuple(proposal.stop_conditions),
            proposal.deadline,
            proposal.return_to,
            proposal.effect_key,
            proposal.hub_id,
            live_sources(proposal.sources, live),
        ),
        note,
    )
