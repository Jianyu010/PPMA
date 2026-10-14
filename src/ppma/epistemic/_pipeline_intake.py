"""Interpretation admission, consolidation and surface maintenance propose one atomic intake."""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ppma.epistemic._context_select import Selected, full_context, select_context
from ppma.epistemic._pipeline_pending import Entry, appended, event_cause
from ppma.epistemic._pipeline_plans import BatchIntakePlan, IntakePlan
from ppma.epistemic._pipeline_surface import surface_deltas
from ppma.epistemic.decisions import ActivationDecision, BasisRef, DecisionKind, Delta
from ppma.epistemic.records import label_delta
from ppma.epistemic.triggers import EventTrigger
from ppma.gateway import Extractor, ModelProvenance
from ppma.memory.categories import DEFAULT_REGISTRY
from ppma.memory.hub import Hub
from ppma.memory.item import Claim, MemoryItem
from ppma.memory.observation import Observation
from ppma.memory.operations import (
    MemoryKernelError,
    MemoryOperation,
    Observe,
    Promote,
    Supersede,
)
from ppma.memory.reducer import ReductionResult, apply_operations
from ppma.memory.surface import DEFAULT_SURFACE_POLICIES
from ppma.memory.types import Origin, Provenance, SourceRef, Tier
from ppma_contracts.envelope import Message


def admitted_operations(
    plan: IntakePlan, message: Message, decision_id: str
) -> tuple[MemoryOperation, ...]:
    """Bind model proposals to a real source; a model cannot invent user authority."""
    provenance = Provenance(
        at=message.occurred_at, trigger=message.id, decision_id=decision_id, event_ids=(message.id,)
    )
    user = message.type in {"user.correction", "user.request"}
    admitted: list[MemoryOperation] = []
    for op in plan.operations:
        updates: dict[str, Any] = {"provenance": provenance}
        if hasattr(op, "observation"):
            observation = op.observation
            origin = observation.origin
            # ``Origin.APP`` is derived, never supplied by a model: a proposed app origin is only a
            # claim to be re-authenticated, so admit it as a plain app fact (ADR-0016 §3).
            if origin is Origin.APP:
                origin = Origin.APP_FACT
            if origin is Origin.USER and not user:
                origin = Origin.INFERRED
            if origin is Origin.GUIDE:
                origin = Origin.INFERRED
            if (
                origin is Origin.APP_FACT
                and observation.claim.data.get("source", message.source.app) != message.source.app
            ):
                origin = Origin.INFERRED
            if origin is Origin.APP_FACT:
                data = observation.claim.data
                if any(
                    key in message.payload and value != message.payload[key]
                    for key, value in data.items()
                ):
                    origin = Origin.INFERRED
                if "payload" in data and data["payload"] != dict(message.payload):
                    origin = Origin.INFERRED
            updates["observation"] = observation.model_copy(
                update={
                    "source": SourceRef(
                        app=message.source.app,
                        event_id=message.id,
                        kind="user"
                        if user
                        else "outcome"
                        if message.type == "command.outcome"
                        else "event",
                    ),
                    "observed_at": message.occurred_at,
                    "origin": origin,
                    "assertion": user and observation.assertion,
                    "request": message.type == "user.request",
                }
            )
        if hasattr(op, "assertion"):
            updates["assertion"] = user and op.assertion
        admitted.append(op.model_copy(update=updates))
    return tuple(admitted)


_PINNABLE_CATEGORIES = frozenset(
    name for name, spec in DEFAULT_REGISTRY.specs.items() if spec.pinnable
)
"""Categories whose user assertion is admitted as a pinned LTM item (ADR-0016 §3)."""


def _has_user_pin(operations: Sequence[MemoryOperation]) -> bool:
    """True when the plan already records an eligible user assertion into a pinnable item."""
    for operation in operations:
        if not hasattr(operation, "observation"):
            continue
        observation = operation.observation
        if (
            observation.origin is Origin.USER
            and observation.assertion
            and observation.category in _PINNABLE_CATEGORIES
        ):
            return True
    return False


def _observes_message(operations: Sequence[MemoryOperation], message_id: str) -> bool:
    """True when the plan already observes this message as its own new item.

    A ``user.request`` must move the surface (PPMA#141) and so must the user's answer to an ask
    (PPMA#250). A plan that carries this message id as an ``occurrence_id``/``event_id`` already
    admits the message as a new item, so the core episode would only duplicate it; any other
    observation (e.g. reinforcing an attached item) does not surface the message, so the core
    episode is still added.
    """
    for operation in operations:
        observation = getattr(operation, "observation", None)
        if observation is None:
            continue
        data = observation.claim.data
        if message_id in (str(data.get("occurrence_id") or ""), str(data.get("event_id") or "")):
            return True
    return False


def _provenance(message: Message, decision_id: str) -> Provenance:
    return Provenance(
        at=message.occurred_at, trigger=message.id, decision_id=decision_id, event_ids=(message.id,)
    )


def user_correction_observation(message: Message, item: MemoryItem | None = None) -> Observation:
    """The core's record of a user correction.

    ADR-0016 §3: a user correction is an explicit user assertion. Whatever the inference adapter
    proposes, the correction becomes a pinned item with ``origin: user``. Without a target it names
    the preference the correction states, following the same shape the built-in demo uses. With the
    statement the correction names, it keeps that item's category and identity so a ``Supersede``
    of it carries the corrected claim (PPMA#141).
    """
    payload = message.payload
    text = str(payload.get("text") or "User correction")
    structured = payload.get("structured")
    structured = structured if isinstance(structured, dict) else {}
    data = {
        "source": message.source.app,
        "occurrence_id": message.id,
        "type": message.type,
        "payload": dict(payload),
        "occurred_at": message.occurred_at.isoformat(),
        "event_id": message.id,
        "causation_id": message.causation_id,
        "person": "user",
        "dimension": structured.get("rule", text),
        "context": structured.get("app", message.source.app),
    }
    category = "preference"
    if item is not None:
        category = item.category
        identity = {
            field: item.claim.data[field]
            for field in DEFAULT_REGISTRY.get(category).identity_fields
            if field in item.claim.data
        }
        # The target's identity wins: the correction changes the claim, not which statement it is.
        data = {**data, **identity}
    return Observation(
        category=category,
        claim=Claim(text=text, data=data),
        source=SourceRef(app=message.source.app, event_id=message.id, kind="user"),
        observed_at=message.occurred_at,
        origin=Origin.USER,
        assertion=True,
    )


def correction_target(message: Message, items: tuple[MemoryItem, ...]) -> MemoryItem | None:
    """The active memory item a correction names by ``statement_id``, if it resolves."""
    statement_id = str(message.payload.get("statement_id") or "")
    if not statement_id:
        return None
    return next((item for item in items if item.item_id == statement_id and item.active), None)


def _is_user_pin(operation: MemoryOperation) -> bool:
    observation = getattr(operation, "observation", None)
    return (
        observation is not None
        and observation.origin is Origin.USER
        and observation.assertion
        and observation.category in _PINNABLE_CATEGORIES
    )


def user_correction_operation(
    message: Message, items: tuple[MemoryItem, ...], decision_id: str
) -> tuple[MemoryOperation, ...]:
    """The core's correction: supersede the named statement, else pin the stated preference.

    A ``statement_id`` names the memory item (statement) the user is correcting; the correction
    retires that item's current claim instead of creating an unrelated identity (PPMA#141).
    """
    target = correction_target(message, items)
    provenance = _provenance(message, decision_id)
    if target is not None:
        return (
            Supersede(
                item_id=target.item_id,
                observation=user_correction_observation(message, target),
                provenance=provenance,
            ),
        )
    return (Observe(observation=user_correction_observation(message), provenance=provenance),)


def is_answered_ask(message: Message) -> bool:
    """True for an app's ``asked`` outcome carrying the user's executed answer (PPMA#250)."""
    return (
        message.type == "command.outcome"
        and message.payload.get("path") == "asked"
        and message.payload.get("status") == "executed"
    )


def answered_ask_observation(
    message: Message, command_record: Mapping[str, Any] | None
) -> Observation:
    """The core's record of the user's answer to an ask as its own new item.

    ADR-0019 §4: a user's answer moves the surface like any other user-originated event. The answer
    is admitted as an ``episode`` with ``always_surface`` set, so it surfaces even when the
    inference adapter answers nothing — or answers with an observation that does not move the
    surface (PPMA#250). The outcome and, when known, the ask's own ``question``/``options`` are kept
    as claim data; the command's hub (when there is one) carries the surfacing item.
    """
    payload = message.payload
    result = payload.get("result")
    result = result if isinstance(result, dict) else {}
    answer = str(result.get("answer") or "")
    data: dict[str, Any] = {
        "source": message.source.app,
        "occurrence_id": message.id,
        "type": message.type,
        "payload": dict(payload),
        "occurred_at": message.occurred_at.isoformat(),
        "event_id": message.id,
        "causation_id": message.causation_id,
        "command_id": message.causation_id,
        "result": {"answer": answer, "option_index": result.get("option_index")},
    }
    args = command_record.get("args") if isinstance(command_record, Mapping) else None
    if isinstance(args, Mapping):
        if "question" in args:
            data["question"] = args["question"]
        if "options" in args:
            data["options"] = args["options"]
    return Observation(
        category="episode",
        claim=Claim(text=f"user answered: {answer}", data=data),
        source=SourceRef(app=message.source.app, event_id=message.id, kind="outcome"),
        observed_at=message.occurred_at,
        origin=Origin.APP_FACT,
        always_surface=True,
    )


def user_request_observation(message: Message) -> Observation:
    """The core's record of a user request as its own new item.

    ADR-0019 §4: a user request opens or joins a hub without consulting the spawn policy. The
    request is admitted as an ``episode`` with ``request`` set, so it always surfaces even if the
    inference adapter answers nothing — or answers with an observation that does not move the
    surface (PPMA#141).
    """
    payload = message.payload
    text = str(payload.get("text") or "User request")
    return Observation(
        category="episode",
        claim=Claim(
            text=text,
            data={
                "source": message.source.app,
                "occurrence_id": message.id,
                "type": message.type,
                "payload": dict(payload),
                "occurred_at": message.occurred_at.isoformat(),
                "event_id": message.id,
                "causation_id": message.causation_id,
            },
        ),
        source=SourceRef(app=message.source.app, event_id=message.id, kind="user"),
        observed_at=message.occurred_at,
        origin=Origin.USER,
        request=True,
    )


@dataclass
class BatchCache:
    """Plans cached per sequencer batch, so one ``memory.interpret`` call answers every member.

    ``plans`` maps ``(space, batch_key)`` to ``{event_id: IntakePlan}`` for the members whose answer
    still holds a plan (``batch_key`` is the first batch message's id); ``remaining`` is the set of
    members still to be served; ``model`` keeps the shared extraction provenance for the decision
    basis. A member the answer left without a plan is served an empty plan instead of another call,
    and the entry is dropped only after the last member; a member whose entry is gone recomputes, so
    a lane retry after a restart still works (PPMA#168, PPMA#190).
    """

    plans: dict[tuple[str, str], dict[str, IntakePlan]] = field(default_factory=dict)
    model: dict[tuple[str, str], ModelProvenance] = field(default_factory=dict)
    remaining: dict[tuple[str, str], set[str]] = field(default_factory=dict)


def _category_vocabulary() -> list[dict[str, Any]]:
    """The domain-free memory-category vocabulary the model may name (PPMA#168)."""
    return [
        {"name": spec.name, "identity": list(spec.identity_fields)}
        for spec in DEFAULT_REGISTRY.specs.values()
    ]


def _with_event_identity(observation: Observation) -> Observation:
    """Fill an event episode's missing ``source``/``occurrence_id`` from the event it came from."""
    if observation.category != "episode":
        return observation
    data = dict(observation.claim.data)
    if "source" in data and "occurrence_id" in data:
        return observation
    data.setdefault("source", observation.source.app)
    data.setdefault("occurrence_id", observation.source.event_id)
    claim = observation.claim.model_copy(update={"data": data})
    return observation.model_copy(update={"claim": claim})


def _valid_operations(
    operations: Sequence[MemoryOperation], items: Sequence[MemoryItem]
) -> tuple[tuple[MemoryOperation, ...], list[str]]:
    """Drop a model operation naming an unknown category or an item id that is not active.

    The rehearsal crashed twice on a model-proposed ``calendar.event`` (PPMA#168); a bad proposal
    is recorded as a reason instead, never an exception. The built-in inference proposes neither.
    An observation must carry its category's identity fields: an ``episode`` taken from an event
    gets a missing ``source``/``occurrence_id`` from that event (facts of the event, not model
    claims); any other observation missing one is dropped with the reason (rehearsal 3 lost 25
    triggers to a ``KeyError`` on a missing ``source``).
    """
    active = {item.item_id for item in items if item.active}
    kept: list[MemoryOperation] = []
    dropped: list[str] = []
    for operation in operations:
        observation = getattr(operation, "observation", None)
        if observation is not None and observation.category not in DEFAULT_REGISTRY:
            dropped.append(f"dropped {operation.op}: unknown category {observation.category!r}")
            continue
        if observation is not None:
            observation = _with_event_identity(observation)
            spec = DEFAULT_REGISTRY.get(observation.category)
            missing = [name for name in spec.identity_fields if name not in observation.claim.data]
            if missing:
                dropped.append(
                    f"dropped {operation.op}: {observation.category} lacks identity "
                    f"field(s) {', '.join(missing)}"
                )
                continue
            operation = operation.model_copy(update={"observation": observation})
        item_id = getattr(operation, "item_id", None)
        if isinstance(item_id, str) and item_id not in active:
            dropped.append(f"dropped {operation.op}: unknown item id {item_id!r}")
            continue
        kept.append(operation)
    return tuple(kept), dropped


def _reduce_tolerantly(
    items: Sequence[MemoryItem],
    operations: Sequence[MemoryOperation],
    ids: Callable[[], str],
) -> tuple[ReductionResult, tuple[MemoryOperation, ...], list[str]]:
    """Reduce ``operations``, dropping only the model proposals the kernel rejects (PPMA#190).

    A bad model proposal never fails the trigger. When the whole batch cannot reduce, each
    operation is applied in turn to the state the kept ones leave, and the operations that raise a
    ``MemoryKernelError`` are dropped with their reason; the valid rest reduces and commits. The
    built-in inference proposes no such operation, so the reduction is unchanged.
    """
    try:
        return apply_operations(items, operations, ids=ids), tuple(operations), []
    except MemoryKernelError:
        pass
    kept: list[MemoryOperation] = []
    dropped: list[str] = []
    working: Sequence[MemoryItem] = items
    for operation in operations:
        try:
            result = apply_operations(working, (operation,), ids=ids)
        except MemoryKernelError as error:
            dropped.append(f"dropped {operation.op}: {error}")
            continue
        working = result.items
        kept.append(operation)
    return apply_operations(items, kept, ids=ids), tuple(kept), dropped


async def _batch_plan(
    extractor: Extractor, question: Selected, trigger: EventTrigger, cache: BatchCache
) -> tuple[IntakePlan, ModelProvenance, BasisRef]:
    """Resolve this event's plan from the batch cache, or make the one shared extraction call."""
    event_id = trigger.message.id
    batch = trigger.batch
    batch_key = batch[0].id
    key = (trigger.space, batch_key)
    index = next(i for i, message in enumerate(batch) if message.id == event_id)
    ref = BasisRef("batch", f"{batch_key}:{index}/{len(batch)}")
    cached = cache.plans.get(key)
    model = cache.model.get(key)
    if cached is not None and model is not None:
        # This batch's one call already answered every member: serve this member from the entry,
        # an empty plan when the answer had none, and make no new call (PPMA#190). The entry lives
        # until the last member is served.
        plan = (
            cached.pop(event_id)
            if event_id in cached
            else IntakePlan(rationale="no plan for this event in its batch")
        )
        remaining = cache.remaining.get(key, set())
        remaining.discard(event_id)
        if remaining:
            cache.remaining[key] = remaining
        else:
            cache.plans.pop(key, None)
            cache.model.pop(key, None)
            cache.remaining.pop(key, None)
        return plan, model, ref
    question.context["events"] = [message.model_dump(mode="json") for message in batch]
    extraction = await extractor.extract(
        json.dumps(question.context), BatchIntakePlan, task="memory.interpret"
    )
    model = extraction.provenance
    known = {message.id for message in batch}
    fresh: dict[str, IntakePlan] = {}
    for answer in extraction.value.plans:
        if answer.event_id in known:
            fresh[answer.event_id] = answer
    plan = (
        fresh.pop(event_id)
        if event_id in fresh
        else IntakePlan(rationale="no plan for this event in its batch")
    )
    remaining = known - {event_id}
    if remaining:
        cache.plans[key] = fresh
        cache.model[key] = model
        cache.remaining[key] = remaining
    return plan, model, ref


async def intake(
    extractor: Extractor,
    clock: Callable[[], datetime],
    ids: Callable[[], str],
    guide: str,
    guide_path: str,
    context: dict[str, Any],
    trigger: EventTrigger,
    version: int,
    pending: Sequence[Entry] = (),
    *,
    bounded: bool = True,
    batch_cache: BatchCache | None = None,
) -> ActivationDecision:
    """Propose state only; effects require a later SurfaceChangedTrigger.

    ``version`` is the space version read *before* ``context`` was built, so a write that the
    context missed makes this proposal stale instead of silently committing over it. A surface
    change is recorded as ``pending`` review attributed to this event (``_pipeline_pending``).

    ``bounded`` selects a budgeted, relevant context for the model question (PPMA#112); the full
    context still drives consolidation and surface maintenance below. A trigger carrying a
    ``batch`` shares one ``memory.interpret`` call with its batch members via ``batch_cache``, then
    runs the unchanged per-event path below (PPMA#168).
    """
    decision_id = ids()
    context["event"] = trigger.message.model_dump(mode="json")
    if trigger.batch:
        # The selector reads the batch's apps to rank related memory (PPMA#197); the batch call
        # sends the same events after selection.
        context["events"] = [message.model_dump(mode="json") for message in trigger.batch]
    if bounded:
        # The category vocabulary is a fixed part of the question, so its characters are reserved
        # before selection: the sent context (plus categories) stays inside the task budget.
        categories = _category_vocabulary()
        reserve = len(json.dumps(categories, default=str)) + len(', "categories": ')
        question = select_context(context, "memory.interpret", reserve=reserve)
        question.context["categories"] = categories
    else:
        question = full_context(context, "memory.interpret")
    batch_ref: BasisRef | None = None
    if trigger.batch:
        plan, model, batch_ref = await _batch_plan(
            extractor, question, trigger, batch_cache or BatchCache()
        )
    else:
        extraction = await extractor.extract(
            json.dumps(question.context), IntakePlan, task="memory.interpret"
        )
        plan, model = extraction.value, extraction.provenance
    items = tuple(MemoryItem.model_validate(value) for value in context["memory"])
    operations, dropped = _valid_operations(
        admitted_operations(plan, trigger.message, decision_id), items
    )
    if trigger.message.type == "user.correction" and correction_target(trigger.message, items):
        # A correction that names a statement corrects THAT statement, whatever the adapter
        # proposed: the adapter's own pins for it are replaced by the core's supersede, so there
        # is never a second active pin for the same correction.
        operations = (
            *(operation for operation in operations if not _is_user_pin(operation)),
            *user_correction_operation(trigger.message, items, decision_id),
        )
    elif trigger.message.type == "user.correction" and not _has_user_pin(operations):
        # The user's word beats inference: pin the correction even if the adapter omitted it.
        operations = (
            *operations,
            *user_correction_operation(trigger.message, items, decision_id),
        )
    elif trigger.message.type == "user.request" and not _observes_message(
        operations, trigger.message.id
    ):
        # A user is waiting: always surface the request as its own new item, even when the adapter
        # only reinforced something already attached (PPMA#141).
        operations = (
            *operations,
            Observe(
                observation=user_request_observation(trigger.message),
                provenance=_provenance(trigger.message, decision_id),
            ),
        )
    elif is_answered_ask(trigger.message) and not _observes_message(operations, trigger.message.id):
        # A user answered PPMA's ask: always surface the answer as its own new item, even when the
        # adapter only reinforced something already attached (PPMA#250). The answer attaches to the
        # ask command's hub when it has one (below, via ``surface_deltas``).
        command_record = next(
            (
                record["value"]
                for record in context["state_records"]
                if record["key"] == f"commands/{trigger.message.causation_id}"
            ),
            None,
        )
        operations = (
            *operations,
            Observe(
                observation=answered_ask_observation(trigger.message, command_record),
                provenance=_provenance(trigger.message, decision_id),
            ),
        )
    # The configured suite guide stays pipeline configuration/context (``context["guide"]``); it is
    # never admitted as a memory item or an about_me statement. Its load source is preserved as a
    # non-memory trace in the decision basis below (PPMA#85).
    reduction, operations, rejected = _reduce_tolerantly(items, operations, ids=ids)
    dropped = [*dropped, *rejected]
    promotions = tuple(
        Promote(
            item_id=item.item_id,
            evidence=tuple(replica.replica_id for replica in item.replicas),
            provenance=Provenance(at=clock(), trigger=trigger.message.id),
        )
        for item in reduction.items
        if item.active
        and item.tier is Tier.STM
        and DEFAULT_REGISTRY.get(item.category).promotion.qualifies(
            replicas=len(item.replicas),
            distinct_days=len({replica.observed_at.date() for replica in item.replicas}),
            confidence=item.confidence,
        )
    )
    if promotions:
        consolidated = apply_operations(reduction.items, promotions, ids=ids)
        reduction = reduction.model_copy(
            update={
                "items": consolidated.items,
                "applied": (*reduction.applied, *consolidated.applied),
                "view_deltas": (*reduction.view_deltas, *consolidated.view_deltas),
            }
        )
    prior = {item.item_id: item for item in items}
    deltas = [
        Delta(f"memory/items/{item.item_id}", item.model_dump(mode="json"))
        for item in reduction.items
        if prior.get(item.item_id) != item
    ]
    deltas.append(
        Delta(
            f"memory/operations/{decision_id}",
            {
                "event_id": trigger.message.id,
                "operations": [op.model_dump(mode="json") for op in (*operations, *promotions)],
                "model": {
                    "adapter": model.adapter,
                    "model": model.model,
                    "at": model.at.isoformat(),
                    "request_id": model.request_id,
                },
            },
        )
    )
    commands = {
        record["key"]: record["value"]
        for record in context["state_records"]
        if record["key"].startswith("commands/")
    }
    settled = commands.get(f"commands/{trigger.message.causation_id}", {})
    deltas.extend(
        surface_deltas(
            context["hubs"],
            reduction.view_deltas,
            trigger.message,
            decision_id,
            ids,
            settled.get("hub_id") if trigger.message.type == "command.outcome" else None,
        )
    )
    if plan.attention is not None:
        attention = plan.attention
        relevant = {
            item.item_id for item in reduction.items if item.has_replica(trigger.message.id)
        }
        for delta in list(deltas):
            if delta.key.startswith("surface/hubs/") and delta.value:
                hub = Hub.model_validate(delta.value)
                if any(entry.item_id in relevant for entry in hub.items):
                    hub = hub.model_copy(
                        update={
                            "i0": attention.importance,
                            "t0": clock(),
                            "hold_until": attention.hold_until,
                        }
                    ).with_crossings(clock(), DEFAULT_SURFACE_POLICIES.attention)
                    deltas = [value for value in deltas if value.key != delta.key]
                    deltas.append(Delta(delta.key, hub.model_dump(mode="json")))
                    if attention.hold_until and attention.hold_until > clock():
                        timer_id = f"hold:{hub.hub_id}"
                        deltas.append(
                            Delta(
                                f"scheduler/timers/{timer_id}",
                                {
                                    "timer_id": timer_id,
                                    "due_at": attention.hold_until.isoformat(),
                                    "status": "pending",
                                    "payload": {"kind": "hub_action", "hub_id": hub.hub_id},
                                },
                            )
                        )
    existing_hubs = {hub["hub_id"]: hub for hub in context["hubs"]}
    changed_hubs = {delta.key for delta in deltas if delta.key.startswith("surface/hubs/")}
    for hub_id in plan.review_hubs:
        key = f"surface/hubs/{hub_id}"
        if hub_id in existing_hubs and key not in changed_hubs:
            deltas.append(
                Delta(key, {**existing_hubs[hub_id], "review_event_id": trigger.message.id})
            )
    message = trigger.message
    surfaced = [delta.key for delta in deltas if delta.key.startswith("surface/hubs/")]
    if surfaced:
        deltas.append(appended(pending, message.id, event_cause(message), surfaced))
    if message.type == "command.outcome" and message.causation_id:
        deltas.append(
            label_delta(
                message.causation_id,
                status=str(message.payload["status"]),
                path=str(message.payload["path"]),
                outcome_id=message.id,
            )
        )
        command_key = f"commands/{message.causation_id}"
        if command_key in commands:
            # Keep the app's answer on the command record itself, so the action review that follows
            # sees what the app reported and not only the calibration label (PPMA#219).
            deltas.append(
                Delta(
                    command_key,
                    {
                        **commands[command_key],
                        "outcome": {
                            "status": str(message.payload["status"]),
                            "path": str(message.payload["path"]),
                            "result": message.payload.get("result") or None,
                            "outcome_id": message.id,
                            "at": message.occurred_at.isoformat(),
                        },
                    },
                )
            )
    rationale = plan.rationale
    if dropped:
        rationale = f"{rationale} — {'; '.join(dropped)}"
    return ActivationDecision(
        decision_id,
        DecisionKind.UPDATE_STATE if deltas else DecisionKind.NOOP,
        rationale,
        basis=(
            BasisRef("event", message.id),
            *((BasisRef("config", guide_path),) if guide else ()),
            BasisRef(
                "context",
                question.sized(len(json.dumps(question.context, default=str))).note(),
            ),
            *((batch_ref,) if batch_ref is not None else ()),
            BasisRef("model", model.adapter, model.request_id or model.model),
        ),
        deltas=tuple({delta.key: delta for delta in deltas}.values()),
        expected_version=version,
    )
