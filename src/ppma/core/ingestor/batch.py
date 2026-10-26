"""Batch intake of one chunk (spec §6.5, plan §7 M6): no gate, one extract, one jurisdiction.

The facade chunks an import's events once (``surface/chunking.chunk``) and calls
``ingest_chunk`` per chunk, committing each proposal before the next so a later chunk sees what
the earlier ones established. Every record names its event; a verb application that binds a
record acts as that event's app, so each entry's evidence names its source events. An
application without a record acts for the import as a whole (no app authority). No wake record:
the facade wakes the Commander once when the batch ends.
"""

from collections.abc import Sequence

from ppma.core.asking import Cost, Reduction, Withheld
from ppma.core.decisions import BasisRef
from ppma.core.flow.import_labels import source_for
from ppma.core.ingestor import jurisdiction_slice, prompts
from ppma.core.ingestor.answers import JurisdictionAnswer
from ppma.core.ingestor.applying import Pending, actor_for
from ppma.core.ingestor.extract import run_batch_extract
from ppma.core.ingestor.jurisdiction import run_batch_jurisdiction
from ppma.core.ingestor.proposal import SurfaceProposal, skipped
from ppma.core.ingestor.runner import Runner
from ppma.core.surface.primitives import Actor
from ppma.core.surface.verb_types import ExtractRecord, Verb, VerbApplication
from ppma.hyper_agent.ports.errors import PermanentInferenceError
from ppma_contracts.envelope import Message


def import_trigger(import_id: str) -> str:
    """``import:<import_id>``: the trigger ref and the import-level actor's event id."""
    return f"import:{import_id}"


def bound_record(
    verb: Verb | None, application: VerbApplication, records: Sequence[ExtractRecord]
) -> ExtractRecord | None:
    """The record an application's ``record`` argument names, when it names a valid one."""
    if verb is None or verb.record_arg is None:
        return None
    index = application.args.get(verb.record_arg.name)
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(records):
        return None
    return records[index]


async def ingest_chunk(
    runner: Runner,
    space: str,
    messages: Sequence[Message],
    *,
    import_id: str,
    decision_id: str,
) -> SurfaceProposal:
    """One chunk: ``ingest.batch_extract`` (all categories), ``ingest.batch_jurisdiction``."""
    registered = await runner.snapshot()
    surfaces = await runner.surfaces(space, registered)
    now = runner.clock()
    ordered = sorted(messages, key=lambda m: (m.occurred_at, m.id))
    attachments = tuple(
        attachment for message in ordered for attachment in prompts.message_attachments(message)
    )
    trigger = import_trigger(import_id)
    basis: list[BasisRef] = [BasisRef("import", import_id, f"chunk of {len(ordered)} events")]
    cost = Cost()
    labeller = await runner.labeller(space)
    sources = {message.id: await source_for(runner.state, space, message) for message in ordered}
    own = labeller.sensitivity(sources.values())
    # One read of the open work: its labels are the ask's fixed material, and the surface's
    # labels count the same sources (review F7).
    answer_sources_ = await runner.work_answers(space)
    answers = labeller.sensitivity(answer_sources_)
    seen = own | await runner.surface_labels(space, labeller, surfaces, answer_sources_)
    withheld: list[Withheld] = []
    stage = prompts.BATCH_EXTRACT
    try:
        extracted, spent = await run_batch_extract(
            runner.asks.labelled(own),
            now=now,
            messages=ordered,
            attachments=attachments,
            categories=registered.categories,
        )
        cost = cost.add(spent)
        if extracted.records:
            stage = prompts.BATCH_JURISDICTION
            answer, spent = await run_batch_jurisdiction(
                runner.asks.labelled(seen),
                now=now,
                messages=ordered,
                records=extracted.records,
                surfaces=surfaces,
                verbs=registered.verbs,
                categories=registered.categories,
                reduction=Reduction(
                    part=jurisdiction_slice.part(
                        surfaces,
                        labeller,
                        ordered,
                        records=extracted.records,
                        now=now,
                        task=prompts.BATCH_JURISDICTION,
                    ),
                    fixed=own | answers,
                    record=withheld.append,
                ),
            )
            cost = cost.add(spent)
            basis.extend(item.basis() for item in withheld)
        else:
            # Jurisdiction can only act on extracted evidence in a history chunk.
            # Empty/invalid records cannot justify a new entry or a pattern.
            # Unlike single-event jurisdiction, batch has no unplaced check.
            # This also intentionally forgoes possible deviation commentary
            # that a model might produce without recognized evidence.
            answer = JurisdictionAnswer()
    except PermanentInferenceError as exc:
        return skipped(f"{stage}: {exc}", basis=basis, cost=cost)

    by_id = {message.id: message for message in ordered}
    chunk_actor = Actor(
        event_id=trigger,
        at=now,
        source_app=None,
        user=False,
        sources=tuple(dict.fromkeys(sources.values())),
    )
    pending: list[Pending] = []
    cited: list[str] = []
    for application in answer.apply:
        verb = registered.verbs.get(application.verb)
        record = bound_record(verb, application, extracted.records)
        actor = chunk_actor
        if record is not None and record.event_id in by_id:
            actor = actor_for(by_id[record.event_id], at=now, sources=(sources[record.event_id],))
            if record.event_id not in cited:
                cited.append(record.event_id)
        pending.append(Pending(actor, application, extracted.records))
    basis.extend(BasisRef("event", event_id) for event_id in cited)
    notes = [
        f"import {import_id}: chunk of {len(ordered)} events, {len(extracted.records)} records",
        *extracted.notes,
        *(f"deviation: {line}" for line in answer.deviations),
    ]
    if not extracted.records:
        notes.append(
            "batch jurisdiction omitted: no valid extracted records; no deviations inferred"
        )
    return await runner.finish(
        surfaces,
        registered,
        space=space,
        decision_id=decision_id,
        caused_by=trigger,
        events=tuple(ordered),
        summaries=tuple(f"{m.type} from {m.source.app} (import {import_id})" for m in ordered),
        pending=pending,
        basis=basis,
        cost=cost,
        notes=notes,
        may_wake=False,
    )
