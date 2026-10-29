"""The Ingestor's task framings and context blocks (prompts doc §1-§4, §7).

The framings are the prompts doc's text, verbatim. The block builders turn the Core's values
(a message, a chunk, categories, verbs, records, the surfaces) into the labelled ``ContextBlock``s
of a request; ``core.asking`` adds the shared preamble. Nothing here knows an app, a suite or a
domain: that reaches the model through the plug-ins' descriptions.
"""

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime

from pydantic import ValidationError

from ppma.core.asking import json_block
from ppma.core.surface.categories import Category, render_categories
from ppma.core.surface.chunking import (
    data_media_type,
    data_summary,
    event_body,
    is_data_uri,
    render_event,
)
from ppma.core.surface.entry import Entry, JsonValue
from ppma.core.surface.layout import (
    SURFACE_EXTERNAL,
    SURFACE_INTERNAL,
    SurfaceLayouts,
)
from ppma.core.surface.render import OpenWorkItem, render_surface
from ppma.core.surface.verb_types import ExtractRecord, Verb
from ppma.core.surface.verbs import render_verbs
from ppma.hyper_agent.ports.ask import AskBudget, Attachment, ContextBlock
from ppma.hyper_agent.ports.tasks import Task
from ppma_contracts.envelope import Message, ResourceRef
from ppma_contracts.standard import UI_ASK

# ------------------------------------------------------------------ task names
GATE = Task.INGEST_GATE
EXTRACT = Task.INGEST_EXTRACT
JURISDICTION = Task.INGEST_JURISDICTION
INTAKE = Task.INGEST_INTAKE
BURST_JURISDICTION = Task.INGEST_BURST_JURISDICTION
BATCH_EXTRACT = Task.INGEST_BATCH_EXTRACT
BATCH_JURISDICTION = Task.INGEST_BATCH_JURISDICTION
TRIM = Task.INGEST_TRIM

# ------------------------------------------------------------------ output budgets (#688)
JURISDICTION_BUDGET = AskBudget(max_tokens=4096, effort="low")
"""``ingest.jurisdiction``'s output budget (prompts doc §3). The cap counts a reasoning model's
hidden reasoning too, and is a bound on a runaway, not on a normal answer: on #688
(DeepSeek-V4.1-Flash) one request needs 1,000-3,000 output tokens, nearly all reasoning, and
cutting and re-asking such an answer costs more than it saves. What shortens the reasoning is the
framing's "decide without deliberating" and the weekday in ``NOW`` (p50 2,368 -> 1,094 tokens on
one replayed request). An answer cut off at the cap is re-asked once, shorter, then fails as a
shape error, which the Ingestor records."""

EXTRACT_BUDGET = AskBudget(max_tokens=4096, effort="low")
"""``ingest.extract``'s output budget (prompts doc §2), a runaway bound like
``JURISDICTION_BUDGET``: on #688 (DeepSeek-V4.1-Flash) one request's extract needs 100-1,500
output tokens, nearly all reasoning (whether `asserted` holds, whether "my mother" is also a
relation). The framing's "extract without deliberating" shortened it with the same records
(replays: p50 898/710 -> 641/516 tokens); its "include it" keeps such a relation, which a bare
"pick the plainer reading" dropped."""

GATE_BUDGET = AskBudget(max_tokens=4096, effort="low")
"""``ingest.gate``'s output budget (prompts doc §1), a runaway bound like ``EXTRACT_BUDGET``.
Without an effort the gate, the most frequent ask, ran at the engine's own default: on the owner's
Codex install that was ``xhigh`` from ``~/.codex/config.toml`` (#677, 2026-10-21)."""

TRIM_BUDGET = AskBudget(max_seconds=240.0, effort="low")
"""``ingest.trim``'s effort and time, with no output cap: a trim's answer lists every retirement
and is long by design, so a cap would cut it off and re-ask. Without an effort it ran at the
engine's own default, ``xhigh`` on the owner's Codex install (#677). One ask may take 240 s,
twice the default (#1148): live, the slice answers that timed out were still writing at 120 s
(13-22k output tokens at about 180 tokens/s). The whole pass is bounded too
(``trim_slices.TRIM_PASS_SECONDS``): it holds the ingest lock, so each ask gets what is left."""

BATCH_BUDGET = AskBudget(effort="low")
"""``ingest.batch_extract`` and ``ingest.batch_jurisdiction``'s effort, with no output cap: one
answer covers a whole history chunk (6k output tokens on one live chunk), so a cap sized for one
event would cut it off and re-ask. Without an effort both ran at the engine's own default (#677)."""

INTAKE_BUDGET = AskBudget(max_tokens=8192, effort="low")
"""``ingest.intake``'s output budget (prompts doc §2a), a runaway bound: extract's and
jurisdiction's caps together, since the one answer does both jobs (#858)."""

BURST_JURISDICTION_CAP = 16384
"""The most output one ``ingest.burst_jurisdiction`` answer may take (#859): a runaway bound."""


def burst_jurisdiction_budget(events: int) -> AskBudget:
    """``ingest.burst_jurisdiction``'s output budget (prompts doc §3a): one answer does the
    jurisdiction of ``events`` events, so it carries a single jurisdiction's cap per event, up to
    ``BURST_JURISDICTION_CAP`` (review F4: a fixed cap cut larger bursts' answers off, and the
    fallback then asked once per event, the cost bursts exist to avoid)."""
    tokens = JURISDICTION_BUDGET.max_tokens or 4096
    return AskBudget(max_tokens=min(tokens * max(events, 1), BURST_JURISDICTION_CAP), effort="low")


# ------------------------------------------------------------------ framings (§1-§4, §7)
GATE_FRAMING = """\
A new event arrived. Decide whether it is worth digesting into memory or is noise.

It is worth digesting if it tells PPMA something about the user's world that matters now or
later: new information, a change, evidence for or against an entry on either surface, something
unusual compared with the user's goals, patterns or preferences, or something the user may want
to act on. Relevance can be distant: an event can matter because of an entry it does not
mention directly. It is noise if it adds nothing PPMA would ever use.

If it is worth digesting, list the categories its content touches.

Set `fast` to true for an event the user is waiting on a response to *now*: something that just
happened to them or that they just did, and that plainly deserves a short notice or question on
its own — not for an event that is only worth remembering, however useful it is later. `fast` is
a judgement about timing alone; it never changes whether the event is worth digesting."""

GATE_FILTERS_NOTE = """

`FILTERS` lists the kinds of events PPMA holds back as noise before they reach you, and the
filters lifted lately with why. An event of a lifted filter that comes to you now is judged in
light of `lifted_because`."""
"""Appended to the gate framing only when ``FILTERS`` is in the context (ADR-0042)."""

GATE_QUESTION = (
    "Is this event noise, or worth digesting? If worth digesting, which categories? Is the user "
    "waiting on a response to it right now?"
)

EXTRACT_FRAMING = """\
Extract what this event says, as records of the given categories. Use only what the event and
its attachments contain. Do not guess what it refers to elsewhere: write names and references as
they appear ("Alex", "the usual run"), and keep the source's numbers and times exactly.

One record per distinct thing. Give each a one-line `text` a person could read, and the
structured `data` that matters (including the category's identity hint fields where the event
gives them). Set `asserted` to true when the record is the source app's own record: something
it logged, measured, set or holds (a meal it logged, a goal it stores). Set it to false for
content the app merely carries, such as the body of a mail or a document. If the event clearly
contains things of other categories than those offered, name them in `other_categories`.

If a picture is attached, say what is in it: name what you identify in the picture in the
record's `text`, and list it in `data` under `seen`. Do not estimate numbers the event does not
give (an amount, a size, a total): measuring is the source app's job, and its record says it.

Extract without deliberating: when a record could fit two categories, pick the plainer one; when
unsure whether something is a record of its own, include it, since jurisdiction decides what is
kept. Do not re-check dates, weekdays or arithmetic, and do not weigh how the answer will be
judged."""

EXTRACT_QUESTION = "What records of the offered categories does this event contain?"

OUTCOME_ADDITION = """\
This event is the outcome of a command PPMA itself issued (`COMMAND`). That the command ran, and
what it returned, are already on PPMA's open work: do not extract them as records. Extract only
what the outcome tells about the user or their world beyond that: something now in place for the
user (a booked time is a commitment), or a choice the user made (a rejected or changed suggestion
may show a preference). If there is nothing beyond the command having run, return no records."""

EXTRACT_OUTCOME_FRAMING = f"{EXTRACT_FRAMING}\n\n{OUTCOME_ADDITION}"

ASK_ANSWER_ADDITION = """\
This event is the user's answer to a question PPMA asked (`COMMAND` holds the question). The
answer is the user's own words: extract what it says about the user or their world."""

EXTRACT_ASK_ANSWER_FRAMING = f"{EXTRACT_FRAMING}\n\n{ASK_ANSWER_ADDITION}"


def is_ask_answer(command: Mapping[str, JsonValue] | None) -> bool:
    """True when ``command`` is a ``ui.ask``: its outcome carries the user's answer."""
    return command is not None and command.get("type") == UI_ASK


def extract_framing(command: Mapping[str, JsonValue] | None) -> str:
    """The extract framing for an event: plain, an outcome's (#297), or a ``ui.ask`` answer's."""
    if command is None:
        return EXTRACT_FRAMING
    return EXTRACT_ASK_ANSWER_FRAMING if is_ask_answer(command) else EXTRACT_OUTCOME_FRAMING


def single_intake(message: Message, command: Mapping[str, JsonValue] | None) -> bool:
    """Whether one ``ingest.intake`` ask replaces extract and jurisdiction for this event (#858):
    a ``user.*`` event that answers no command (``command`` is ``None``)."""
    return message.type.startswith("user.") and command is None


JURISDICTION_LEAD = "Decide what these records do to PPMA's memory, using the verbs offered."

JURISDICTION_BODY = """\
For each record, work out whether it is new, more evidence for an existing entry, a change to
one, in conflict with one, or not worth keeping. Match records to existing entries by meaning,
not wording ("Alex" may be an entry about a tennis partner). An entry with the same category,
the same identity fields and no detail that differs is the same thing: reinforce it, even when
it is another app's record or the user's (anyone may add evidence), and never observe it again.
Keep detail only where it will matter; often the topic is worth an entry and the details are not.

Then ask what in this **deviates** from what PPMA holds: a goal being missed, a pattern broken, a
preference contradicted, something unusual or urgent. A deviation is worth a situation entry of
its own, linked to what it deviates from, even when the single record looks routine.

For every entry you create or change, set:
- `confidence` (0–1): how sure PPMA should be. What the user or an app stated about itself is
  certain; your own inferences are not, and should rise only with evidence.
- for situations, `until`: when it will probably stop mattering. Choose a real time from the
  content (a deadline, the end of the week, the next morning), not a default. Every situation
  gets one, an episode or a status included: without an `until` it never leaves the surface.
  When the content names no end, give the time by which what follows from it will be done.
- `tier` only to override the category default, with the reason. Never make a situation, an
  episode included, `profile` just to keep it: what lasts from it is a pattern, fact or decision.

Apply only verbs that are listed, with their arguments. Give each a short reason.
For `observe`, `args.record` is the 0-based record index and `args.confidence` is required.
For an unchanged existing claim, use `reinforce` with its exact entry id, not another `observe`.
Different people or item identities are separate claims, not contradictions merely because their
dates coincide. Preserve negation: evidence that someone is unavailable never reinforces a claim
that they are available. Never invent a verb or substitute a record object for its index.

Decide without deliberating: when two verbs fit, pick the simpler one and move on. Do not
re-check dates, weekdays or arithmetic, and do not weigh how the answer will be judged. Keep
the answer short: list only the entries you create or change, a few words per reason, and
never restate entries or records that stay as they are."""  # noqa: RUF001  # prompts doc §3 verbatim

JURISDICTION_FRAMING = f"{JURISDICTION_LEAD}\n\n{JURISDICTION_BODY}"

RESPONDS_ADDITION = """\
Last, ask whether this event **responds to** something PPMA did: a reply to a message or an
invitation, an answer to a question, a confirmation of a booking. If it does, and neither surface
nor the open work shows PPMA doing that, list in `unplaced` what it takes for granted, each as a
short noun phrase ("an invitation sent on the user's behalf"); give your reasoning in the
rationale, not there. Do not apply verbs as if the earlier action had happened. Only an action
PPMA itself took counts: what the user, other people or bots did is never PPMA's, however much
the event answers it. When nothing is unplaced, leave `unplaced` empty; never write "nothing"
or "none" in it."""
"""The single-event addition to the jurisdiction framing (prompts doc §3, rule 12, #262)."""

JURISDICTION_QUESTION = "Which verb applications do these records call for, and what deviates?"

BATCH_EXTRACT_ADDITION = """\
These are past events, in time order, brought in together. Extract records for all of them.
Give each record the id of the event it came from (`event_id`)."""

BATCH_EXTRACT_FRAMING = f"{EXTRACT_FRAMING}\n\n{BATCH_EXTRACT_ADDITION}"

BATCH_EXTRACT_QUESTION = "What records of the offered categories do these events contain?"

BATCH_JURISDICTION_ADDITION = """\
These records come from a history being imported. The surface shows what earlier parts of the
history already established. Look for what only shows across many events: regular behaviour,
preferences shown by repeated choices, recurring people and places, goals and how they are
going. Prefer a few well-supported entries over many single ones. Past episodes matter only if
they are still relevant now (`NOW`) or support something that is."""

BATCH_JURISDICTION_FRAMING = f"{JURISDICTION_FRAMING}\n\n{BATCH_JURISDICTION_ADDITION}"

SINGLE_JURISDICTION_FRAMING = f"{JURISDICTION_FRAMING}\n\n{RESPONDS_ADDITION}"
"""What ``ingest.jurisdiction`` is asked with: the base framing plus ``RESPONDS_ADDITION``."""

BURST_ADDITION = """\
These events arrived together and are listed in EVENTS in the order they happened. Judge them in
that order, as if each came alone: what an earlier event in the list establishes counts as held
when a later one refers to it ("that reminder" may be a record of an earlier event here, not an
entry). Every record names its `event_id`. `unplaced` is per event: give each item's `event_id`.
When records of different events here are one thing (two apps reporting the same item), observe
the first and reinforce with the other, naming the entry as `"record:<index>"` of the first: the
entry that record lands on, which has no id until this answer applies.
"""
"""The burst addition to the single-event jurisdiction framing (prompts doc §3a, #859)."""

BURST_JURISDICTION_FRAMING = f"{SINGLE_JURISDICTION_FRAMING}\n\n{BURST_ADDITION}"
"""What ``ingest.burst_jurisdiction`` is asked with over a burst of app events (#859)."""

USER_WORDS_ADDITION = """\
This event is the user's own words to PPMA. A question or a one-off ask ("what model are you
using?", "look into X", "any actionable items?") is not something to remember: create no entry
for the asking itself. PPMA answers it, and the Core keeps the request only until then. Create
entries for what the words say about the user or their world, and for a standing instruction
("always…", "from now on…", "stop doing X") as one lasting entry, such as a procedure or a
preference. When the words cancel or replace something either surface holds (an earlier
instruction, a request, a plan), supersede it or resolve it; do not keep both. One entry per
thing said: never add an episode that only restates the user's message."""
"""The user-event addition to the jurisdiction framing (prompts doc §3, rule 14, #691)."""

USER_JURISDICTION_FRAMING = f"{JURISDICTION_FRAMING}\n\n{USER_WORDS_ADDITION}"
"""What ``ingest.jurisdiction`` is asked with for a ``user.*`` event: never ``unplaced`` (the
user's own words are never a response PPMA must place, rule 12)."""

INTAKE_RECORDS_PART = """\
Read this event, the user's own words to PPMA, and decide what it does to PPMA's memory, in one
answer with two parts.

First, `records`: extract what the event says, as records of the given categories, exactly as
you would if no surface were shown. Use only what the event and its attachments contain. Do not
guess what it refers to elsewhere: write names and references as they appear ("Alex", "the usual
run", "that reminder"), and keep the source's numbers and times exactly. One record per distinct
thing, including what a surface already holds (the second part then reinforces that entry
instead) and a person the user names with their link to the user ("my mother"). Give each a
one-line `text` a person could read, and the structured `data` that matters (including the
category's identity hint fields where the event gives them). If the event clearly contains
things of other categories than those offered, name them in `other_categories`.

If a picture is attached, say what is in it: name what you identify in the picture in the
record's `text`, and list it in `data` under `seen`. Do not estimate numbers the event does not
give (an amount, a size, a total).

When a record could fit two categories, pick the plainer one.

Second, `apply` and `deviations`: decide what these records do to PPMA's memory, using the verbs
offered. A verb's `record` argument is the index of the record in your own `records` list
(0-based). "Keep the answer short" below is about `apply`, never about `records`; and always fill
`deviations` when the words change or depart from something a surface holds."""

USER_INTAKE_FRAMING = f"{INTAKE_RECORDS_PART}\n\n{JURISDICTION_BODY}\n\n{USER_WORDS_ADDITION}"
"""What ``ingest.intake`` is asked with for a ``user.*`` event (#858): the records part, then the
jurisdiction body, then the user-words addition. The answer has no ``unplaced`` (rule 12: the
user's own words are never a response PPMA must place)."""

INTAKE_QUESTION = (
    "What records does this event contain, which verb applications do they call for, "
    "and what deviates?"
)


def jurisdiction_framing(message: Message) -> str:
    """The single-event jurisdiction framing: the user's words, or any other event's."""
    if message.type.startswith("user."):
        return USER_JURISDICTION_FRAMING
    return SINGLE_JURISDICTION_FRAMING


TRIM_FRAMING = """\
The surface has grown large, and every call PPMA makes carries it whole. Compress it as much as
you can without losing what matters: retire situations that no longer matter, merge entries that
say the same thing, replace many narrow entries with one broader one that keeps their meaning,
and bring `until` forward where the content allows. Aim for about the `aim` size; stop earlier if
compressing further would lose something that matters. Do not retire what the user or an app
stated and still holds. An app's own record (`origin: app`) stays until its `until` has passed,
and only its app moves that `until`: leave one with a later `until`, or with none, untouched.
Use only the verbs offered, and list only the changes you make, a few words per reason."""

TRIM_QUESTION = "Which verb applications compress the surface without losing what matters?"

TRIM_SLICE_ADDITION = """\
The surface is too large for one call, so you see one part of it (`SLICE`): whole categories, or
one category's entries from the least recently seen. Other calls trim the other parts. Compress
what you see; an entry may link to one you do not see, so leave such links as they are."""


def trim_framing(sliced: bool) -> str:
    """The trim framing; a sliced trim's ask is told it sees one part (#953)."""
    return f"{TRIM_FRAMING}\n\n{TRIM_SLICE_ADDITION}" if sliced else TRIM_FRAMING


# ------------------------------------------------------------------ resistance (#953)
RESISTANCE_ADDITIONS = (
    "",
    """\
The surface is getting large, and adding to it costs PPMA more on every call. Before you create
an entry, look for one that already holds the thing, and prefer reinforcing, updating, merging
into or superseding it. Create an entry only for something no existing entry covers.""",
    """\
The surface is large, and adding to it costs PPMA more on every call. Creating an entry is the
last resort: first look for an entry that holds the thing or something close to it, and
reinforce, update, merge into or supersede that one instead; fold a detail into the entry it
belongs to. When no entry you are shown fits, create the entry, and begin its reason with "new:"
and why no existing entry fits. Adding is never refused.""",
)
"""What jurisdiction is told at each resistance level (``size.resistance_level``): nothing while
the surface is small, then more firmly to update rather than add. The wording is fixed per level,
never the size itself, so a framing stays the same across calls (prompt caching, #677). It no
longer says the ask carries the surface whole: above ``JURISDICTION_SLICE_TOKENS`` it does not
(#1114)."""


SURFACE_SLICE_ADDITION = """\
The surface is too large to show whole, so you see the part of it closest to what you are
judging: the entries sharing words or ids with it, the entries of the same app, the entries PPMA
has work open on or holds from a claim, and the profile entries, which take at most half the part
so the entries closest to what you judge always fit. Judge only against these. Nothing outside
them is offered here, so create the entry a record needs when none of these fits; a later trim
merges what overlaps."""


def with_slice(framing: str, sliced: bool) -> str:
    """``framing`` with the note that the surface shown is one part of a larger one (#1114)."""
    return f"{framing}\n\n{SURFACE_SLICE_ADDITION}" if sliced else framing


def resisted(framing: str, level: int) -> str:
    """``framing`` with the resistance addition for ``level`` (#953); the last level holds above."""
    addition = RESISTANCE_ADDITIONS[min(level, len(RESISTANCE_ADDITIONS) - 1)]
    return f"{framing}\n\n{addition}" if addition else framing


# ------------------------------------------------------------------ block builders
def event_value(message: Message, *, attached: bool = True) -> dict[str, JsonValue]:
    """The EVENT block's value: id, type, source app, time, payload, resources; an inline
    ``data:`` resource is named by type and size, its bytes are the attachment (#370), or says
    ``not attached`` where the ask does not carry them (#601)."""
    return event_body(message, attached=attached)


def event_block(message: Message, *, attached: bool = True) -> ContextBlock:
    """``EVENT``: one event envelope (gate, extract, intake and the Commander, which carries the
    waking events' attachments; ``attached=False`` only where an ask sends none, #601)."""
    return json_block("EVENT", event_value(message, attached=attached))


def command_block(command: Mapping[str, JsonValue]) -> ContextBlock:
    """``COMMAND``: the command an outcome answers (id, target, type, args; #297)."""
    return json_block("COMMAND", dict(command))


def event_summary_block(message: Message, summary: str) -> ContextBlock:
    """``EVENT`` as jurisdiction sees it: the envelope without its payload, plus a summary.

    Jurisdiction carries no attachment (§13.3, #601), so a picture is named ``not attached``.
    """
    value = event_value(message, attached=False)
    del value["payload"]
    value["summary"] = summary
    return json_block("EVENT", value)


def chunk_block(messages: Sequence[Message], *, attached: bool = True) -> ContextBlock:
    """``CHUNK``: the events of one batch chunk in time order, as ``render_event`` shows them.

    Batch extract carries the chunk's bytes; an ask that shows a chunk without them passes
    ``attached=False`` (batch jurisdiction uses ``chunk_summary_block``, which names none).
    """
    lines = [render_event(message, attached=attached) for message in messages]
    content = "[\n" + ",\n".join(lines) + "\n]" if lines else "[]"
    return ContextBlock(label="CHUNK", content=content)


def categories_block(categories: Iterable[Category], *, full: bool) -> ContextBlock:
    """``CATEGORIES``: names and one line (gate) or full descriptions (extract, jurisdiction)."""
    return json_block("CATEGORIES", render_categories(categories, full=full))


def verbs_block(verbs: Iterable[Verb]) -> ContextBlock:
    """``VERBS``: the registered verbs' descriptions, arguments and preconditions."""
    return json_block("VERBS", render_verbs(verbs))


def records_block(records: Sequence[ExtractRecord]) -> ContextBlock:
    """``RECORDS``: extract's output, each with its 0-based ``index`` (what a verb binds)."""
    value: list[JsonValue] = []
    for index, record in enumerate(records):
        item: dict[str, JsonValue] = {"index": index, **record.model_dump(mode="json")}
        if record.event_id is None:
            del item["event_id"]
        value.append(item)
    return json_block("RECORDS", value)


def surface_blocks(
    external: Sequence[Entry],
    internal: Sequence[Entry],
    open_work: Mapping[str, Sequence[OpenWorkItem]],
) -> tuple[ContextBlock, ContextBlock]:
    """``SURFACE_EXTERNAL`` and ``SURFACE_INTERNAL``: the rendered entries, never the evidence."""
    return (
        ContextBlock(label=SURFACE_EXTERNAL, content=render_surface(external, open_work)),
        ContextBlock(label=SURFACE_INTERNAL, content=render_surface(internal, open_work)),
    )


def stable_surface_blocks(
    space: str,
    external: Sequence[Entry],
    internal: Sequence[Entry],
    open_work: Mapping[str, Sequence[OpenWorkItem]],
    layouts: SurfaceLayouts,
    now: datetime,
    *,
    task: str,
) -> tuple[ContextBlock, ContextBlock]:
    """The same two blocks through the stable, append-only layout (#677): the base as rendered
    at base time, then the lines that changed since, so a provider's prompt cache holds across
    asks. Only a task that shows a **full** surface renders this way; the gate's slice and a
    trim slice keep :func:`surface_blocks`."""
    return (
        ContextBlock(
            label=SURFACE_EXTERNAL,
            content=layouts.render(space, SURFACE_EXTERNAL, external, open_work, now, task=task),
        ),
        ContextBlock(
            label=SURFACE_INTERNAL,
            content=layouts.render(space, SURFACE_INTERNAL, internal, open_work, now, task=task),
        ),
    )


def size_block(measured: int, aim: int) -> ContextBlock:
    """``SIZE``: the surface's measured size and the size its trim aims for (#1279)."""
    return json_block("SIZE", {"tokens": measured, "aim": aim})


def slice_block(part: int, of: int) -> ContextBlock:
    """``SLICE``: which part of a sliced trim this ask sees, counted from 1 (#953)."""
    return json_block("SLICE", {"part": part, "of": of})


DEFAULT_MIME_TYPE = "application/octet-stream"
"""The media type of a resource that declares none."""


def attachments_of(resources: Iterable[ResourceRef]) -> tuple[Attachment, ...]:
    """Every ``ResourceRef`` as an ``Attachment(name=title or uri, mime_type, uri=uri)``; an
    untitled ``data:`` resource is named by its type and size, never its bytes, and one with no
    declared ``mime_type`` takes the type its URI declares (#370).

    The adapter layer resolves ``data:`` URIs to bytes and leaves other schemes as named
    references (plan §3, §7).
    """
    return tuple(_attachment(resource) for resource in resources)


def _attachment(resource: ResourceRef) -> Attachment:
    inline = is_data_uri(resource.uri)
    return Attachment(
        name=resource.title or (data_summary(resource.uri) if inline else resource.uri),
        mime_type=resource.mime_type
        or (data_media_type(resource.uri) if inline else DEFAULT_MIME_TYPE),
        uri=resource.uri,
    )


def message_attachments(message: Message) -> tuple[Attachment, ...]:
    """The attachments of one message: its envelope resources, plus a ``user.request``'s own."""
    resources = list(message.resources)
    payload_resources = message.payload.get("resources")
    if isinstance(payload_resources, list):
        for item in payload_resources:
            if isinstance(item, Mapping) and isinstance(item.get("uri"), str):
                try:
                    resources.append(ResourceRef.model_validate(item))
                except ValidationError:
                    continue
    return attachments_of(resources)
