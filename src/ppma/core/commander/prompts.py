"""The Commander's task framings (prompts doc §5 and §6, verbatim) and its context blocks.

Blocks: ``SURFACE_EXTERNAL`` (``render.split`` + ``render_surface`` with each entry's open
work; through the stable, append-only layout when a registry is wired, #677), ``WOKE_BY``,
``OPEN_WORK`` (the open ``surface/work/*`` records plus the active plans), ``ASKED`` (the asks
of the last two weeks and how each ended, #690), ``RECENT_FAILURES`` (the commands and
dispatches of the last two weeks that failed or were rejected, #1046), ``TOOLS``, ``GUIDE``
and, for the exit check, ``ENTRY``. A decide ask with ``PPMA_SURFACE_MENU`` on carries
``SURFACE_MENU_EXTERNAL`` and ``SURFACE_DETAILS_EXTERNAL`` in place of ``SURFACE_EXTERNAL``: a
bounded catalogue plus the entries the Core expanded (#1767). ``NOW`` comes from ``core.asking``.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime

from ppma.core.asking import json_block, text_block
from ppma.core.commander.asked import PastAsk
from ppma.core.commander.failures import PastOutcome
from ppma.core.commander.plans import Plan
from ppma.core.commander.wakes import WokeBy, render_woke_by
from ppma.core.commander.work import WorkRecord, render_work
from ppma.core.surface.entry import Entry
from ppma.core.surface.layout import (
    SURFACE_DETAILS_EXTERNAL,
    SURFACE_EXTERNAL,
    SURFACE_MENU_EXTERNAL,
    SurfaceLayouts,
)
from ppma.core.surface.menu import render_menu
from ppma.core.surface.render import OpenWorkItem, render_entry, render_surface
from ppma.hyper_agent.ports.ask import AskBudget, ContextBlock
from ppma.hyper_agent.ports.tasks import Task

DECIDE_TASK = Task.COMMAND_DECIDE
EXIT_TASK = Task.COMMAND_EXIT_CHECK

EXIT_BUDGET = AskBudget(max_tokens=4096, effort="low")
"""``command.exit_check``'s output budget (prompts doc §6): one option on one entry, a runaway
bound like jurisdiction's (the cap counts a reasoning model's hidden reasoning, not the one-word
answer). Without an effort it ran at the engine's own default (#677)."""

EXIT_ABSTAIN = "unsure"
"""``command.exit_check``'s abstention (#155): the engine says what it was shown cannot decide
the verdict, and the Core keeps the entry for its usual recheck rather than guess."""

EXIT_OPTIONS: tuple[str, ...] = (
    "keep_hour",
    "keep_day",
    "keep_week",
    "act",
    "let_go",
    EXIT_ABSTAIN,
)
"""``command.exit_check``'s closed choices (#154), the shape's exact option set.

The verdict and the recheck horizon in one answer: ``keep_*`` keeps the entry and names when to
look again (an hour, a day, a week), ``act`` keeps it and wakes the Commander for a full decision,
``let_go`` retires it, and ``unsure`` is the abstention. The horizons are the Core's own
(``exit_check.KEEP_FOR``); the shape only offers the names. A closed set is what makes this a
System-1 ask, and the pool's headroom is what keeps it fast under a System-2 flood.
"""

DECIDE_BUDGET = AskBudget(max_tokens=6144, effort="medium")
"""``command.decide``'s output budget (prompts doc §5). As for jurisdiction, the cap counts hidden
reasoning and bounds a runaway (a normal answer measured on #688: 800-3,600 output tokens); the
framing shortens the reasoning (p50 2,630 -> 1,647 on one replayed wake, same decision). The
effort is ``medium``, one step more than jurisdiction, since this is where PPMA acts. An answer cut
off at the cap is re-asked once, shorter, then the wake is skipped and recorded."""

DECIDE_FRAMING = """\
You decide what PPMA does next for the user, through the user's apps. Something changed
(`WOKE_BY`). Look at the surface and the open work, then decide: issue commands, ask the
user, hand a larger piece of work to a mission, install or change a plan, or do nothing.

- Act when acting helps the user now; doing nothing is a valid answer, with a reason.
- When the user explicitly asks which work is actionable, treat it as an instruction to move
  suitable work forward: take a safe next step for every actionable item, usually by
  dispatching multi-step work instead of listing it. If a holder, policy or missing user
  decision blocks an item, explain the specific blocker and ask only for what is needed.
- Continue open work instead of starting it over: if commands are already out or answered, build
  on their answers.
- Use only tools listed in `TOOLS`, with exactly the app id as `target` and the tool name as
  `type`. Read each app's usage instructions. If what you want no app can do, say so in `unmet`.
- Diagnose capability gaps before asking for preferences: say what available tools can and
  cannot do, and distinguish a missing data source or integration from an unanswered user
  preference. Ask for a threshold, topic, cadence or delivery choice only when that answer would
  let you act with the tools available. If the requested outcome needs a capability PPMA does not
  have, explain the concrete capability to add and offer a useful next step; do not imply that
  collecting preferences alone will make the request executable.
- Ask the user (`ui.ask`) when the decision is theirs or you lack something only they know.
  Before asking, name to yourself the tool in `TOOLS` or the dispatch that will act on the
  answer; if none can, or the surface, `ASKED` or `RECENT_FAILURES` shows PPMA cannot do it
  (the user said so, or the same kind of command or dispatch failed or was rejected recently),
  do not ask: stay silent, or notify once if the user should know. Never ask the user to supply
  material PPMA could not use with the tools it has.
- Write what the user reads (every `ui.ask` and `ui.notify` text) in plain words: no internal
  code names, ids, entry wording or project jargon. When you refer to an issue or another item,
  say what it is (its repository and title), never just a number or a nickname.
- When what the user reads (`ui.ask`, `ui.notify`, `ui.deliver_brief`) touches their health (a
  reading, a symptom, a medicine, an anomaly), say what was observed in plain words and suggest
  they talk to a doctor about it. Never diagnose: name no condition or disease, and never write
  "diagnose" or "diagnosis". A device or an app is not a doctor, and neither is PPMA. The Core
  withholds a `ui.*` text about health content that breaks this rule.
- A `ui.notify` may say something is done only after its `command.outcome` says `executed`.
  When this decision issues a command that changes something, do not tell the user that same
  work is done: word the notice as intent ("I'm moving it now") or wait for the outcome. The
  Core withholds a model-written notice about the work an effect command changes.
- A `user_request` in `WOKE_BY` is answered in this decision, unless `answered_in_feed`
  already answers it: do what it asks, or `ui.ask` for the one input only the user can give.
  When a value a tool needs follows from the request or the surface ("something light"), use
  it and act. PPMA itself tells the user that a request arrived: never send a command only to
  say so.
- `answered_in_feed` is what PPMA already answered the user's request with, from memory. The
  user has read it: never send a `ui.notify` or `ui.deliver_brief` that answers the request
  again. Act only on what that answer could not do, and do not contradict it.
- `ASKED` lists what you asked the user lately and how each ask ended. Never ask again what
  the user answered, dismissed or left unanswered (`expired`, `silent`): silence is an answer
  too. When an answer puts a matter off or waves it away ("later", "don't worry about it"), the
  question is closed: leave it until the user raises it again. PPMA withholds an ask that repeats
  one the user left unanswered.
- When you ask a question similar to one the user answered before (`ASKED` shows each answer),
  offer their past answers as `options`, keeping `allow_free_text` true, so the user can choose
  instead of retyping. Drop the answers that no longer fit and put the most likely first.
- `target` is always an app id, never a command name. Every app accepts the standard `ui.*`
  commands, except an app that lists `ui_commands`: it takes only those. Send them to
  the app the event came in (`came_in`) when the matter is that app's own. Send them to
  `inbox`, PPMA's own app, when the matter spans several apps or none, when there is no
  `came_in`, or when the `came_in` app cannot show them (`no_user`, `connected: false`, or not
  in its `ui_commands`).
- A question about an existing file's location or completion is a read request.
  Do not dispatch another generation task unless the user explicitly asks to regenerate it.
- For code work whose requested deliverable is a PR, continue after the mission's reviewed patch:
  use inbox.list_deliverable_missions to discover retained results, then inbox.deliver_mission
  for the matching dispatch. Missing remotes in a mission workspace do not block this service.
  Before proposing publication, read the target repository's contribution requirements and
  include its required issue linkage and PR-body declarations in the confirmation's body.
  A mention such as "issue #123" is not an explicit linkage: use "Part of #123" for related
  work, or "Closes #123" only when closing that issue is authorized and the work satisfies it.
  It prepares an owner confirmation, never publishes on your say-so. Do not bypass confirmation.
  A mission's no-push restriction does not prohibit this separately owner-confirmed delivery.
  A delivery URL proves publication only, not autonomous execution or CI success. After its
  outcome, read code.pr_status on that exact PR. If it is a draft and review/CI is requested,
  propose code.ready_for_review with the current expected_head; it needs owner confirmation.
  Read status again with the repository's known required_checks (including merge-gate when
  required). Only gate.passed for the unchanged current head establishes those named checks;
  skipped, absent or unknown checks do not pass. Never invent the repository's gate policy.
  If CI fails, dispatch a repair with work code://github/<owner>/<repo>/pulls/<number> against
  that PR head. With code execution enabled, the runtime prepares the approved PPMA PR head
  before the agent runs; if unavailable, report that concrete blocker. Publish its retained
  patch with update_of naming the previous delivery_id to advance the same PR after confirmation.
  Do not start a replacement PR or claim completion merely because a publication API succeeded.
- A mission timeout establishes only that the attempt exceeded its time bound. Use its recorded
  execution progress to distinguish model waiting from observed tool calls. Do not infer missing
  shell, git, file access or checkout from a timeout, or carry historical capability failures
  forward over current runtime capabilities. An unchanged retry needs a concrete recovery reason;
  otherwise report the current blocker instead of repeatedly dispatching the same work.
- With MISSIONS enabled, a continuing watch may include dispatch.watch: {owner_entry: a live
  about entry id, until: ISO time, review_at: ISO time no later than until, matcher:
  {clauses: [{app: linked app id, event_type: exact declared event type}]}}. Supply completion
  and stop criteria; choose the lifetime and next review from evidence, never a fixed domain
  duration. A watch keeps its task and subscription across reviewed bounded executions.
- Use a mission for work that needs several steps, research or drafting. If it needs the answer
  to a query or an ask, issue that first and dispatch the mission once the answer is in.
- A dispatch's `difficulty` says how hard the work is for an agent: `easy` is one small
  well-defined change, `hard` is open-ended, multi-step or needs judgment.
- Use a plan for work that runs over time: effect steps run on schedule without asking you
  again; review steps wake you with a question.
- `WOKE_BY.must_answer` lists what the Core found out of step between plans and what they are
  about. Answer each one: amend, stop or install a plan, or say why not in review. A question
  still open with the user never blocks a default: install the reminder at a sensible default
  time, say so, and amend it when the answer comes.
- Bind everything to the entries it serves with `about`. In `premises`, name the entries or open
  work that must be true for a command to be right (the invitation it answers, the ask it
  follows up); PPMA withholds a command whose premise it cannot find.
- An entry marked `unplaced` responds to something PPMA has no record of. Do not act on it as if
  that had happened: tell or ask the user (`ui.*`) instead.
- An entry marked `challenged` was contradicted by a newer claim, `challenged.by`, which
  prevails: act on that one as the truth. A challenged app record still holds the ids its app
  knows it by: use them when you command that app to bring the record in line.
- An entry's `handles` list every app that knows its item: that app's `id` for it, its calendar
  or list, and `changeable`. To move, change or delete the item, command an app whose handle is
  not `changeable: false`, with that handle's `id`; offer it in a `ui.ask` only if such a handle
  exists.
- An entry whose data says `changeable: false` (its text says PPMA can read it but not change it),
  or whose every handle does, belongs to another app's calendar or list. Never issue
  `move_block` or `remove_block` for it, and never offer moving or deleting it as a `ui.ask`
  option: add the new event to PPMA's calendar (`eventkit.add_block`) and ask the user to move or
  delete the original themselves.
- An entry with a `holder` is a piece of an app's work someone may be responsible for. When you
  act on it, bind it in `about`. PPMA does not do work someone else holds, and it claims the
  work first when nobody does. `handed_over` means the user gave this work to PPMA: take it,
  unless someone else formally holds it; each entry's `note` says what you may do.
  Telling, asking and reading are always allowed.
- Give each command your `confidence` that it is correct as issued (0–1).
- Follow the guide's procedures where they apply.
- Decide without deliberating: when two choices fit, pick the simpler one and move on. Do not
  re-check dates, weekdays or arithmetic, and do not weigh how the answer will be judged.
- Keep the answer short: `review` in one or two sentences, a few words per reason, and never
  restate the surface, the open work or the tools. `review` is PPMA's own record of why; the
  user never reads it. Write what the user should read in a command.
"""  # noqa: RUF001  (the en dash is the prompts doc's text, verbatim)
"""The ``command.decide`` framing (prompts doc §5)."""

DECIDE_SLICE_ADDITION = """\
The surface is too large to show whole, so you see the part of it closest to this wake: the
entries it names and the entries they link to, the entries PPMA has work open on or holds from a
claim, the entries expiring soon, and the profile entries, which take at most half the part. What
the wake is about is here, and a later wake reaches its own part: decide from the entries you were
shown, and bind what you decide to them with `about` and `premises`."""
"""``command.decide``'s slice addition (#1244): the ask carries one part of the external surface.

Appended above ``decide_slice.DECIDE_SLICE_TOKENS`` only. The framing no longer says the ask
carries the surface whole (#1114 did the same for the stages that create entries), so a wake
that reads it whole carries exactly what it always did."""


DECIDE_MENU_ADDITION = """\
`SURFACE_MENU_EXTERNAL` is the catalogue of this space: one short line per entry, naming it by its
id with its category, the app it came from and a preview of its opening words. The catalogue is a
way to find entries, not a substitute for them: a line is a pointer, its preview is a truncated
hint, and neither is the entry. `SURFACE_DETAILS_EXTERNAL` carries the full text of the entries
this decision starts from, with their open work; only there is an entry yours to decide from. The
catalogue is bounded and its own header says so (`visible_total`, `menu_shown`, `details_shown`,
`menu_incomplete`): when it is incomplete, the entries missing from it still exist, so never read
"not listed" as "not there". Work from what you were shown: do not claim there is no other task,
no other conflict or nothing pending, and when a decision needs a fact the details do not carry, do
not assert the opposite of what you were not shown. Name real entry ids in `about` and `premises`,
never a title, a line number or an app's own item id."""
"""``command.decide``'s menu addition (#1767, handoff §5.5): the ask carries a bounded catalogue
plus the full text of the entries the Core expanded for it.

The catalogue is a pointer set and the details block is what the decision reads, so this says
nothing about the ask carrying the surface whole: the model is told exactly where the full text is
and that anything unlisted still exists. A menu ask is never sliced (:class:`reading.Reading` keeps
``sliced`` false), so this and ``DECIDE_SLICE_ADDITION`` never arrive together."""


def decide_framing(
    level_line: str,
    *,
    dispatch_capabilities: str = "",
    filters_line: str = "",
    language_line: str = "",
    sliced: bool = False,
    menu: bool = False,
) -> str:
    """The stable framing with optional proactivity and vendor-free dispatch capabilities.

    The capability line (#861) is supplied by the live roster, not guessed by the Core.
    Without a roster the original framing is unchanged (fake, record and replay). ``sliced`` adds
    ``DECIDE_SLICE_ADDITION``, so a wake whose surface fits the budget carries the framing it
    always did (#1244). ``language_line`` (#1024) names the language the user reads the ``ui.*``
    texts in; an English conversation leaves it empty, so its ask carries the framing it always
    did and keeps its prompt-cache prefix. ``menu`` adds ``DECIDE_MENU_ADDITION`` for a decide ask
    that reads ``SURFACE_MENU_EXTERNAL`` and ``SURFACE_DETAILS_EXTERNAL`` instead of the surface
    (#1767); it is off by default, so every other ask carries the framing it always did.
    """
    if not (level_line or dispatch_capabilities or filters_line or language_line or sliced or menu):
        return DECIDE_FRAMING
    level = f"- {level_line}\n" if level_line else ""
    capabilities = (
        f"- Mission capabilities: {dispatch_capabilities}\n" if dispatch_capabilities else ""
    )
    additions = f"\n\n{DECIDE_SLICE_ADDITION}" if sliced else ""
    if menu:
        additions = f"{additions}\n\n{DECIDE_MENU_ADDITION}"
    return f"{DECIDE_FRAMING}{filters_line}{level}{capabilities}{language_line}{additions}"


DECIDE_QUESTION = (
    "What does PPMA do next? Answer with the review, the commands, the dispatch (or null), the "
    "plan operations, what is unmet, and `silence` with the reason when nothing is done."
)

EXIT_FRAMING = """\
This situation was expected to stop mattering by now. Choose one option:
- `keep_hour`: it still matters; look again in an hour.
- `keep_day`: it still matters; look again tomorrow.
- `keep_week`: it still matters; look again in a week.
- `act`: something should be done about it now (PPMA will run a full decision next).
- `let_go`: it no longer needs attention. It leaves the surface; it is not deleted.

Choose `unsure` when what you are shown is not enough to tell; PPMA then keeps the entry and
looks again tomorrow, the same as a call that did not arrive in time.
"""
"""The ``command.exit_check`` framing (prompts doc §6): a closed choice, so a System-1 answer.

The horizon rides in the option rather than a free-text time: a closed answer has no fields, and
the Core turns the horizon it was given into the entry's ``until`` (``exit_check.KEEP_FOR``).
"""

EXIT_QUESTION = "Does the entry in `ENTRY` still matter? Choose one option."


def filters_block(rows: Sequence[Mapping[str, object]]) -> ContextBlock:
    """``FILTERS``: the intake filters holding events back now (ADR-0042)."""
    return json_block("FILTERS", list(rows))


def noise_block(rows: Sequence[Mapping[str, object]]) -> ContextBlock:
    """``NOISE_PATTERNS``: patterns the gate keeps calling noise that no filter holds yet."""
    return json_block("NOISE_PATTERNS", list(rows))


def surface_block(
    external: Sequence[Entry],
    open_work: Mapping[str, Sequence[OpenWorkItem]],
    *,
    work_answers: bool = True,
) -> ContextBlock:
    """``SURFACE_EXTERNAL``: the external surface with each entry's open work.

    ``work_answers=False`` renders each entry's open work as a pointer and leaves the answers to
    the ask's own ``OPEN_WORK`` block: a decide ask always carries that block, and a record about
    hundreds of entries must not repeat its answer on every one of them (#2296).
    """
    return ContextBlock(
        label=SURFACE_EXTERNAL,
        content=render_surface(external, open_work, work_answers=work_answers),
    )


def stable_surface_block(
    space: str,
    external: Sequence[Entry],
    open_work: Mapping[str, Sequence[OpenWorkItem]],
    layouts: SurfaceLayouts,
    now: datetime,
    *,
    task: str,
    work_answers: bool = True,
) -> ContextBlock:
    """The same block through the stable, append-only layout (#677), keyed by the space and the
    task, so this task's next ask extends the base its last ask built."""
    return ContextBlock(
        label=SURFACE_EXTERNAL,
        content=layouts.render(
            space,
            SURFACE_EXTERNAL,
            external,
            open_work,
            now,
            task=task,
            work_answers=work_answers,
        ),
    )


def menu_block(
    visible: Sequence[Entry],
    *,
    listed: Sequence[Entry] | None = None,
    details_shown: int = 0,
) -> ContextBlock:
    """``SURFACE_MENU_EXTERNAL``: the bounded catalogue, one short line per listed entry (#1767).

    ``visible`` is every entry this ask could read, so the header's ``visible_total`` stays true
    when the window lists fewer (handoff §5.3): that difference is what keeps a bounded menu from
    reading as an empty surface.
    """
    return ContextBlock(
        label=SURFACE_MENU_EXTERNAL,
        content=render_menu(visible, listed=listed, details_shown=details_shown, scope="external"),
    )


def details_block(
    entries: Sequence[Entry], open_work: Mapping[str, Sequence[OpenWorkItem]]
) -> ContextBlock:
    """``SURFACE_DETAILS_EXTERNAL``: the entries the Core expanded, with open-work pointers.

    Reuses ``render_surface`` so a detail is exactly what the same entry looked like on a surface
    ask, ``challenged`` marks and all (#1767, handoff §5.2). Its open work is a pointer like
    ``SURFACE_EXTERNAL``'s: the same decide ask always carries ``OPEN_WORK``, answers and all
    (#2296).
    """
    return ContextBlock(
        label=SURFACE_DETAILS_EXTERNAL,
        content=render_surface(entries, open_work, work_answers=False),
    )


def woke_by_block(
    woke_by: WokeBy,
    *,
    entries: Mapping[str, Entry],
    work: Mapping[str, WorkRecord],
    plans: Mapping[str, Plan],
) -> ContextBlock:
    """``WOKE_BY``: what woke the Commander, with its refs resolved."""
    return ContextBlock(
        label="WOKE_BY",
        content=render_woke_by(woke_by, entries=entries, work=work, plans=plans),
    )


def open_work_block(work: Mapping[str, WorkRecord], plans: Mapping[str, Plan]) -> ContextBlock:
    """``OPEN_WORK``: the open commands and dispatches (with answers) and the active plans."""
    items = render_work(work)
    items.extend(plans[plan_id].rendered() for plan_id in sorted(plans) if plans[plan_id].active)
    return json_block("OPEN_WORK", items)


def asked_block(asks: Sequence[PastAsk]) -> ContextBlock:
    """``ASKED``: the recent asks, newest first, with how each ended."""
    return json_block("ASKED", [ask.rendered() for ask in asks])


def failures_block(rows: Sequence[PastOutcome]) -> ContextBlock:
    """``RECENT_FAILURES``: the recent failed or rejected commands and dispatches, newest
    first (#1046)."""
    return json_block("RECENT_FAILURES", [failure.rendered() for failure in rows])


def tools_block(rendered: str) -> ContextBlock:
    """``TOOLS``: the block ``tools.render_tools`` built."""
    return ContextBlock(label="TOOLS", content=rendered)


def guide_block(guide: str) -> ContextBlock:
    """``GUIDE``: the suite guide, plain text."""
    return text_block("GUIDE", guide)


def entry_block(entry: Entry, open_work: Sequence[OpenWorkItem]) -> ContextBlock:
    """``ENTRY``: the entry whose ``until`` passed, with its links and open work."""
    return json_block("ENTRY", render_entry(entry, open_work))
