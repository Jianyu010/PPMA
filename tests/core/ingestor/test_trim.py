"""``Ingestor.trim``: the trimming pass applies verbs as the Core and records the size."""

import json
from collections.abc import Mapping
from typing import Any

import pytest

from ppma.core.decisions import Delta
from ppma.core.ingestor import trim as trim_module
from ppma.core.ingestor import trim_slices
from ppma.core.ingestor.surfaces import load as load_surfaces
from ppma.core.ingestor.trim_slices import TRIM_PASS_SECONDS, entry_tokens, slice_ids
from ppma.core.surface.entry import Entry, EventSource, Hold, Lifecycle, Origin, Tier, Times
from ppma.core.surface.render import DEFAULT_THRESHOLD
from ppma.core.surface.size import (
    SIZE_KEY,
    TRIM_RETRY,
    aim_of,
    complete_record,
    measure,
    next_trigger,
    trigger_of,
)
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.hyper_agent.ports.errors import BudgetExhaustedError, PermanentInferenceError
from ppma_contracts.flow import Sensitivity
from tests.core.ingestor.helpers import (
    DECISION,
    EVENT,
    SPACE,
    at,
    build,
    delta,
    entries_of,
    entry,
    seed,
    tasks,
    write,
)

pytestmark = pytest.mark.anyio

OVERSIZE = "01J0000000000000000000OS01"


def _size_shown(request: AskRequest) -> int:
    """The size of the surfaces one ask actually carries."""
    shown = {block.label: block.content for block in request.context}
    return measure(shown["SURFACE_EXTERNAL"], shown["SURFACE_INTERNAL"])


def _trim(request: AskRequest) -> dict[str, Any]:
    return {
        "apply": [
            {"verb": "deactivate", "args": {"entry": "s1", "reason": "stale"}, "reason": "stale"},
            {
                "verb": "reinforce",
                "args": {"entry": "s2", "until": at(1).isoformat(), "summary": "sooner"},
                "reason": "bring until forward",
            },
            {"verb": "deactivate", "args": {"entry": "u1", "reason": "x"}, "reason": "x"},
        ],
        "deviations": [],
    }


async def test_trim_retires_moves_until_and_records_the_size() -> None:
    ingestor, agent, state = build({"ingest.trim": _trim})
    await seed(
        state,
        # The situation the ask retires carries most of the surface, so letting it go reaches
        # the half-of-trigger aim.
        entry("s1", until=at(5), text="An old situation " * 20),
        entry("s2", until=at(40), text="A long one"),
        entry("u1", tier=Tier.PROFILE, origin=Origin.USER, category="preference", text="Mine"),
    )
    measured = (await load_surfaces(state, SPACE, thresholds={}, default=DEFAULT_THRESHOLD)).size()
    # #1279 F5: a surface just over its trigger, so the rules cannot bring it under and the ask
    # runs (a trim whose surface loads at or under the trigger asks nothing).
    threshold = measured - 1
    proposal = await ingestor.trim(
        SPACE, measured=measured, threshold=threshold, decision_id=DECISION, caused_by=OVERSIZE
    )
    assert tasks(agent) == ["ingest.trim"]
    labels = [block.label for block in agent.requests[0].context]
    assert labels == ["VERBS", "SURFACE_EXTERNAL", "SURFACE_INTERNAL", "SIZE", "NOW"]
    # #1279: the ask is told the size it aims for (half the trigger), not just the current one.
    asked = json.loads(agent.requests[0].context[3].content)
    assert asked["aim"] == aim_of(threshold)
    # #1279 F1: `measured` is what the commit measured, before the rule pass; the ask is told the
    # size of what it is actually shown.
    assert asked["tokens"] == _size_shown(agent.requests[0])
    assert asked["tokens"] <= measured
    assert "Compress it as much as\nyou can" in agent.requests[0].instructions
    assert "Aim for about the `aim` size" in agent.requests[0].instructions

    changed = entries_of(proposal)
    assert not changed["s1"].active
    assert changed["s2"].until == at(1)
    assert changed["s2"].active
    assert "u1" not in changed
    assert "dropped deactivate" in proposal.rationale
    assert "stated by the user" in proposal.rationale
    assert delta(proposal, "scheduler/timers/until:s1")["status"] == "discarded"
    assert delta(proposal, "scheduler/timers/until:s2")["due_at"] == at(1).isoformat()
    size = next(ref for ref in proposal.basis if ref.kind == "size")
    assert size.ref.startswith(f"before={measured} after=")
    assert size.ref.endswith(f"threshold={threshold}")
    # #953: what the trim left moves the next trigger.
    after = int(size.ref.split("after=")[1].split()[0])
    assert delta(proposal, SIZE_KEY) == complete_record(after, at(0), aim=aim_of(threshold))
    # #1279: the pass left the surface below its aim, so the next trim runs at the trigger.
    assert "retry_at" not in delta(proposal, SIZE_KEY)
    decision = delta(proposal, f"skeleton/nodes/{DECISION}")
    assert {"kind": "caused", "to": OVERSIZE} in decision["links"]
    assert proposal.external_changed is True
    assert proposal.wake is not None


async def test_a_failed_trim_is_skipped() -> None:
    ingestor, _, state = build({"ingest.trim": PermanentInferenceError("no")})
    await seed(state, entry("s1", until=at(5)))
    # #1279 F5: a real surface over a trigger it cannot fall under, so the ask runs and fails.
    measured = (await load_surfaces(state, SPACE, thresholds={}, default=DEFAULT_THRESHOLD)).size()
    proposal = await ingestor.trim(
        SPACE, measured=measured, threshold=measured - 1, decision_id=DECISION
    )
    assert proposal.skipped == "ingest.trim: no"
    # Only the record the facade keeps beside the failure: the trigger stays (#1148).
    assert [d.key for d in proposal.deltas] == [SIZE_KEY]
    assert "after" not in delta(proposal, SIZE_KEY)


# ---------------------------------------------------------------- the Core's own trim (#835)


def _aged(item: Entry, hours: float) -> Entry:
    """``item`` last seen ``hours`` from now (negative: in the past)."""
    times = Times(first_seen=at(-100), last_seen=at(hours), last_changed=at(hours))
    return item.model_copy(update={"times": times})


def _held(entry_id: str) -> Entry:
    work = f"code://github/o/r/issues/{entry_id}"
    hold = Hold(work=work, holder="other", who="someone", event_id=EVENT, held_since=at(-50))
    item = entry(
        entry_id,
        category="commitment",
        text="Someone else's issue",
        data={"work": work},
        origin=Origin.APP,
        source_app="code",
    )
    return _aged(item.model_copy(update={"hold": hold}), -90)


async def test_a_timed_out_trim_retires_only_the_overdue_situations() -> None:
    """The ``ingest.trim`` ask runs out of time (#835): the Core lets go of every situation past
    its ``until`` and keeps every situation still in its time, however large the surface is
    (#953: no size to reach)."""
    overdue = _aged(entry("old1", until=at(-2), text="A situation whose time passed"), -80)
    app_overdue = _aged(
        entry("old2", until=at(-1), text="Another past one", origin=Origin.APP, source_app="code"),
        -60,
    )
    stale = _aged(entry("old3", until=at(30), text="Untouched for days, still in time"), -90)
    fresh = _aged(entry("new1", until=at(5), text="A situation seen just now"), 0)
    ingestor, agent, state = build(
        {"ingest.trim": BudgetExhaustedError("ask time budget exhausted")}
    )
    await seed(state, fresh, overdue, stale, app_overdue)

    proposal = await ingestor.trim(
        SPACE, measured=200_000, threshold=1, decision_id=DECISION, caused_by=OVERSIZE
    )

    assert tasks(agent) == ["ingest.trim"]
    assert proposal.skipped is None
    changed = entries_of(proposal)
    assert sorted(changed) == ["old1", "old2"]
    assert not changed["old1"].active
    assert not changed["old2"].active
    assert "time had passed" in (changed["old1"].lifecycle.reason or "")
    assert "ask time budget exhausted" in proposal.rationale
    assert "core trim: retired 2 overdue situations" in proposal.rationale
    # #1148: a trim with a failed ask records no size, so the trigger stays; it retries later.
    assert delta(proposal, SIZE_KEY) == {"retry_at": (at(0) + TRIM_RETRY).isoformat()}


async def test_a_failed_trim_keeps_the_last_complete_trims_result() -> None:
    """#1148: the size the last complete trim left, and so the trigger, survive a failed trim."""
    overdue = _aged(entry("old1", until=at(-2), text="A situation whose time passed"), -80)
    ingestor, _, state = build({"ingest.trim": BudgetExhaustedError("ask time budget exhausted")})
    await seed(state, overdue)
    last = complete_record(100_000, at(-5))
    await write(state, SPACE, [Delta(SIZE_KEY, last)])

    # The rules retire the one overdue situation; the surface that is left still measures over
    # this low trigger, so the ask runs and fails (#1279 keeps the shrink-first path honest).
    proposal = await ingestor.trim(
        SPACE, measured=200_000, threshold=1, decision_id=DECISION, caused_by=OVERSIZE
    )

    assert not entries_of(proposal)["old1"].active
    recorded = delta(proposal, SIZE_KEY)
    assert recorded == {**last, "retry_at": (at(0) + TRIM_RETRY).isoformat()}
    assert trigger_of(recorded, 64_000) == next_trigger(100_000, 64_000)


async def test_rules_shrink_an_oversize_surface_before_any_model_ask() -> None:
    """#1279: the Core retires what has run its course before it asks anything. When that brings
    the surface under the trigger, the pass makes no model call at all: the episodes whose
    ``until`` has passed leave, the ones still in their time and the held one stay. ``until``
    alone decides (owner, #1148)."""
    episodes = [
        _aged(
            entry(
                f"ep{n:02}",
                category="episode",
                text=f"PR #{n} was pushed again with checks pending, a routine round of review",
                origin=Origin.APP,
                source_app="code",
                until=at(-1 - n / 10),
            ),
            -10,
        )
        for n in range(30)
    ]
    current = _aged(entry("now1", category="episode", text="PR #99 merged", until=at(6)), -1)
    held = _held("h1")
    ingestor, agent, state = build(
        {"ingest.trim": BudgetExhaustedError("ask time budget exhausted")}
    )
    await seed(state, *episodes, current, held)
    loaded = await load_surfaces(state, SPACE, thresholds={}, default=DEFAULT_THRESHOLD)
    measured = loaded.size()
    threshold = measured // 2

    proposal = await ingestor.trim(
        SPACE, measured=measured, threshold=threshold, decision_id=DECISION, caused_by=OVERSIZE
    )

    assert tasks(agent) == []  # #1279: the rules were enough, so no model was asked
    assert "brought the surface under the" in proposal.rationale
    changed = entries_of(proposal)
    assert sorted(changed) == sorted(item.entry_id for item in episodes)
    assert not any(item.active for item in changed.values())
    size = next(ref for ref in proposal.basis if ref.kind == "size")
    after = int(size.ref.split("after=")[1].split()[0])
    assert after < threshold
    assert "core trim: retired 30 overdue situations" in proposal.rationale


async def test_a_surface_already_under_the_trigger_asks_no_model() -> None:
    """#1279 F5: the shortcut is keyed on the size, not on the rules having changed something. A
    pass whose surface already loads under the trigger (a stale ``measured``, a surface that shrank
    since the trigger fired) asks nothing and says so, even when the rules found nothing to let go.
    """
    ingestor, agent, state = build({"ingest.trim": BudgetExhaustedError("must not be asked")})
    await seed(state, entry("s1", until=at(5)), entry("s2", text="Another one"))
    measured = (await load_surfaces(state, SPACE, thresholds={}, default=DEFAULT_THRESHOLD)).size()
    threshold = measured + 10  # the trigger sits above what the surface loads at

    proposal = await ingestor.trim(
        SPACE, measured=measured, threshold=threshold, decision_id=DECISION, caused_by=OVERSIZE
    )

    assert tasks(agent) == []
    assert entries_of(proposal) == {}
    assert f"the surface loads at {measured}, under the {threshold} trigger" in proposal.rationale
    # The head line tells the truth too: the size measured never was over this trigger.
    assert f"trim: {measured} tokens, not over the {threshold} threshold" in proposal.rationale
    recorded = delta(proposal, SIZE_KEY)
    assert recorded["after"] <= threshold
    # Nothing was asked, so the rules must not throttle themselves (#1279 F4).
    assert "retry_at" not in recorded


async def test_a_rules_only_pass_records_its_aim_but_no_retry_time() -> None:
    """#1279 F4: the rules brought the surface under the trigger but not down to the aim. The
    record keeps the aim (so the next trigger cannot ratchet up) and no ``retry_at``: the rules
    shrank the surface for free, so they must not be throttled like a missed model ask."""
    kept = [
        _aged(entry(f"k{n}", text="A situation still in its time " * 30, until=at(30)), -1)
        for n in range(3)
    ]
    overdue = _aged(entry("o1", text="An overdue situation " * 4, until=at(-2)), -30)
    ingestor, agent, state = build({"ingest.trim": BudgetExhaustedError("must not be asked")})
    await seed(state, *kept, overdue)
    loaded = await load_surfaces(state, SPACE, thresholds={}, default=DEFAULT_THRESHOLD)
    measured = loaded.size()
    after_rules = loaded.only(tuple(item.entry_id for item in kept)).size()
    # Over the trigger as measured, under it once the rules let the overdue one go, and still
    # above the aim: the case the backoff must not fire on.
    threshold = after_rules + (measured - after_rules) // 2

    proposal = await ingestor.trim(
        SPACE, measured=measured, threshold=threshold, decision_id=DECISION, caused_by=OVERSIZE
    )

    assert tasks(agent) == []
    recorded = delta(proposal, SIZE_KEY)
    assert recorded["aim"] == aim_of(threshold)
    assert recorded["after"] <= threshold
    assert "retry_at" not in recorded


async def test_the_core_trim_never_retires_what_it_may_not() -> None:
    """With nothing overdue but stated, held, lasting or in-time entries, the Core's trim keeps
    them all: the user's and an app's lasting entries, held work, a lasting fact PPMA extracted,
    an extracted episode and a situation still in its time. A held overdue situation stays too."""
    situation = _aged(entry("s1", until=at(10)), -1)
    episode = _aged(entry("e1", category="episode", tier=Tier.PROFILE, text="Ran 5 km"), -99)
    held = _held("h1")
    held_overdue = _aged(entry("h2", until=at(-5)).model_copy(update={"hold": held.hold}), -90)
    protected = (
        entry("u1", tier=Tier.PROFILE, origin=Origin.USER, category="preference", text="Mine"),
        entry("a1", tier=Tier.PROFILE, origin=Origin.APP, source_app="diet", text="Target"),
        entry("f1", tier=Tier.PROFILE, text="Lives in Shenzhen"),
        held,
        held_overdue,
    )
    ingestor, _, state = build({"ingest.trim": {"apply": [], "deviations": []}})
    await seed(state, situation, episode, *protected)

    proposal = await ingestor.trim(
        SPACE, measured=200_000, threshold=1, decision_id=DECISION, caused_by=OVERSIZE
    )

    assert entries_of(proposal) == {}
    assert "core trim" not in proposal.rationale
    # Nothing changed, yet the trim's result is on record: the next trigger moves (#953).
    assert "after" in delta(proposal, SIZE_KEY)
    # #1279: the pass could not reach its aim (half the trigger), so it backs off.
    assert delta(proposal, SIZE_KEY)["retry_at"] == (at(0) + TRIM_RETRY).isoformat()


# ---------------------------------------------------------------- sliced trims (#953)


def _seen(item: Entry, hours: float) -> Entry:
    """``item`` last seen ``hours`` from now; first seen a day ago, as ``entry`` makes it."""
    times = Times(first_seen=at(-24), last_seen=at(hours), last_changed=at(hours))
    return item.model_copy(update={"times": times})


def test_slices_keep_categories_whole_and_split_an_oversized_one_by_last_seen() -> None:
    facts = [entry("f1"), entry("f2")]
    goals = [
        _seen(entry("g1", category="goal"), -1),
        _seen(entry("g2", category="goal"), -30),
        _seen(entry("g3", category="goal"), -10),
    ]
    preference = entry("p1", category="preference")
    retired = entry("f9").model_copy(update={"lifecycle": Lifecycle(state="retired")})
    entries = {item.entry_id: item for item in (*facts, *goals, preference, retired)}
    # Two facts (or two goals) fill a slice; a fact and a goal cost the same.
    budget = entry_tokens(facts[0], {}) * 2

    assert slice_ids(entries, {}, budget=budget) == [
        ["f1", "f2"],
        ["g2", "g3"],
        ["g1"],
        ["p1"],
    ]
    assert slice_ids(entries, {}, budget=10**6) == [["f1", "f2", "g2", "g3", "g1", "p1"]]


def _labelled(entry_id: str, category: str, label: Sensitivity) -> Entry:
    source = EventSource(app="app", type="app.thing", owner_label=label)
    return entry(entry_id, category=category).model_copy(update={"shaped_by": (source,)})


async def _sliced(
    monkeypatch: pytest.MonkeyPatch, script: Any, size: Mapping[str, Any] | None = None
) -> Any:
    """A trim over facts (health) and goals (general) whose budget fits one category per ask;
    ``size`` is the ``SIZE_KEY`` record the last trim left."""
    items = [
        _labelled("f1", "fact", Sensitivity.HEALTH),
        _labelled("f2", "fact", Sensitivity.HEALTH),
        _labelled("g1", "goal", Sensitivity.GENERAL),
        _labelled("g2", "goal", Sensitivity.GENERAL),
    ]
    monkeypatch.setattr(trim_module, "TRIM_SLICE_TOKENS", entry_tokens(items[0], {}) * 2 + 1)
    ingestor, agent, state = build({"ingest.trim": script})
    await seed(state, *items)
    if size is not None:
        await write(state, SPACE, [Delta(SIZE_KEY, dict(size))])
    measured = (await load_surfaces(state, SPACE, thresholds={}, default=DEFAULT_THRESHOLD)).size()
    # #1279 F5: over a trigger the rules cannot fall under, so every slice is asked.
    proposal = await ingestor.trim(
        SPACE, measured=measured, threshold=measured - 1, decision_id=DECISION, caused_by=OVERSIZE
    )
    return proposal, agent


def _shown(request: AskRequest) -> str:
    return "".join(b.content for b in request.context if b.label.startswith("SURFACE_"))


def _retire(entry_id: str) -> dict[str, Any]:
    application = {"verb": "deactivate", "args": {"entry": entry_id, "reason": "old"}}
    return {"apply": [{**application, "reason": "old"}], "deviations": []}


async def test_a_large_surface_is_trimmed_in_slices(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each slice gets its own ask showing only its entries, told which part it is and stamped
    with the labels of what it shows; every slice's answer applies to the one working copy."""

    def answer(request: AskRequest) -> dict[str, Any]:
        return _retire("f1" if '"f1"' in _shown(request) else "g2")

    proposal, agent = await _sliced(monkeypatch, answer)

    assert tasks(agent) == ["ingest.trim", "ingest.trim"]
    shown = {_shown(request): request for request in agent.requests}
    facts = next(request for text, request in shown.items() if '"f1"' in text)
    goals = next(request for text, request in shown.items() if '"g1"' in text)
    assert '"g1"' not in _shown(facts)
    assert '"f2"' not in _shown(goals)
    slices = {b.content for r in agent.requests for b in r.context if b.label == "SLICE"}
    assert slices == {'{"of": 2, "part": 1}', '{"of": 2, "part": 2}'}
    assert "you see one part of it" in facts.instructions
    assert facts.sensitivity == frozenset({"health"})
    assert goals.sensitivity == frozenset({"general"})

    changed = entries_of(proposal)
    assert not changed["f1"].active
    assert not changed["g2"].active
    # #953: the record of the size still moves the next trigger.
    assert "after" in delta(proposal, SIZE_KEY)
    assert any(ref.kind == "size" for ref in proposal.basis)


async def test_a_failed_slice_is_noted_and_the_others_apply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def answer(request: AskRequest) -> Any:
        if '"g1"' in _shown(request):
            return PermanentInferenceError("too slow")
        return _retire("f1")

    proposal, _ = await _sliced(monkeypatch, answer)

    assert proposal.skipped is None
    assert sorted(entries_of(proposal)) == ["f1"]
    assert "ingest.trim slice 2/2: too slow" in proposal.rationale
    # #1148: one failed slice is enough to keep the trigger where it was.
    assert "after" not in delta(proposal, SIZE_KEY)
    assert "retry_at" in delta(proposal, SIZE_KEY)


async def test_a_sliced_trim_is_skipped_only_when_every_slice_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proposal, agent = await _sliced(monkeypatch, PermanentInferenceError("down"))

    assert tasks(agent) == ["ingest.trim", "ingest.trim"]
    assert proposal.skipped == "ingest.trim slice 1/2: down; ingest.trim slice 2/2: down"
    # Only the record the facade keeps beside the failure: the trigger stays (#1148).
    assert [d.key for d in proposal.deltas] == [SIZE_KEY]
    assert "after" not in delta(proposal, SIZE_KEY)


TENNIS = {"event_id": "7A0F6AF9:BCDE3ED5", "start": "16:30", "end": "17:30"}


def _retire_tennis(request: AskRequest) -> dict[str, Any]:
    return {
        "apply": [
            {
                "verb": "deactivate",
                "args": {"entry": "tennis", "reason": "the user moved it; this entry is stale"},
                "reason": "stale",
            },
            {
                "verb": "reinforce",
                "args": {"entry": "tennis", "until": at(-1).isoformat(), "summary": "over"},
                "reason": "bring until forward",
            },
        ],
        "deviations": [],
    }


async def test_a_trim_never_retires_an_app_event_still_in_its_time() -> None:
    """#1122: the calendar still holds the event, so its entry (and its event id) stays."""
    ingestor, _, state = build({"ingest.trim": _retire_tennis})
    tennis = entry(
        "tennis",
        category="commitment",
        text="Tennis match with friends 16:30-17:30",
        data=TENNIS,
        origin=Origin.APP,
        source_app="eventkit",
        until=at(3),
    )
    await seed(state, tennis)
    # #1279 F5: a surface just over its trigger, so the ask runs rather than the rules-only path.
    measured = (await load_surfaces(state, SPACE, thresholds={}, default=DEFAULT_THRESHOLD)).size()
    threshold = measured - 1
    proposal = await ingestor.trim(
        SPACE, measured=measured, threshold=threshold, decision_id=DECISION, caused_by=OVERSIZE
    )
    assert "tennis" not in entries_of(proposal)
    assert "states what 'eventkit' holds" in proposal.rationale
    assert "bring its until forward" in proposal.rationale


async def test_a_trim_lets_go_of_an_app_event_whose_time_has_passed() -> None:
    ingestor, _, state = build({"ingest.trim": _retire_tennis})
    tennis = entry("tennis", data=TENNIS, origin=Origin.APP, source_app="eventkit", until=at(-2))
    await seed(state, tennis)
    measured = (await load_surfaces(state, SPACE, thresholds={}, default=DEFAULT_THRESHOLD)).size()
    proposal = await ingestor.trim(
        SPACE, measured=measured, threshold=measured - 1, decision_id=DECISION, caused_by=OVERSIZE
    )
    assert not entries_of(proposal)["tennis"].active


async def test_a_trim_pass_is_bounded_as_a_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1148 F1: the pass holds the ingest lock, so each ask gets at most what is left of
    ``TRIM_PASS_SECONDS``, and a slice not asked before it runs out fails (the trigger stays)."""
    proposal, agent = await _sliced(monkeypatch, _retire("f1"))
    assert all(r.budget.max_seconds <= TRIM_PASS_SECONDS for r in agent.requests)

    monkeypatch.setattr(trim_slices, "TRIM_PASS_SECONDS", 0.0)
    proposal, agent = await _sliced(monkeypatch, _retire("f1"))
    assert tasks(agent) == []
    assert "slice 1/2: not asked, the pass's time budget ran out" in proposal.rationale
    assert proposal.skipped is not None


async def test_a_retry_starts_at_the_slice_the_last_pass_never_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1158 F2: a pass out of time records the first slice it never asked; the next pass asks
    from there, wrapping round, so the tail is not skipped on every retry. Answers still apply
    in slice order."""
    monkeypatch.setattr(trim_slices, "TRIM_PASS_SECONDS", 0.0)
    proposal, _ = await _sliced(monkeypatch, _retire("f1"), size={"resume_slice": 2})
    assert delta(proposal, SIZE_KEY)["resume_slice"] == 2

    monkeypatch.setattr(trim_slices, "TRIM_PASS_SECONDS", 240.0)
    monkeypatch.setattr(trim_module, "TRIM_CONCURRENCY", 1)
    proposal, agent = await _sliced(monkeypatch, _retire("f1"), size={"resume_slice": 2})
    order = [b.content for r in agent.requests for b in r.context if b.label == "SLICE"]
    assert order == ['{"of": 2, "part": 2}', '{"of": 2, "part": 1}']
    # Every slice answered: the pass is complete and the record forgets where to resume.
    assert "resume_slice" not in delta(proposal, SIZE_KEY)
    assert delta(proposal, SIZE_KEY)["complete"] is True


async def test_an_unsliced_trim_counts_departed_entries_its_layout_still_carries() -> None:
    """#1387: the trim's stable layout keeps a departed health entry's old line in its base, so
    the ask is stamped with ``health`` though the entry is no longer on the surface."""
    from ppma.core.ingestor import prompts
    from ppma.core.surface.layout import SURFACE_EXTERNAL, SurfaceLayouts
    from tests.core.ingestor.helpers import clock

    health = _labelled("h1", "fact", Sensitivity.HEALTH)
    goals = [_labelled(f"g{n}", "goal", Sensitivity.GENERAL) for n in range(1, 13)]
    layouts = SurfaceLayouts()
    layouts.render(SPACE, SURFACE_EXTERNAL, (health, *goals), {}, clock(), task=prompts.TRIM)
    gone = health.model_copy(update={"lifecycle": Lifecycle(state="retired", reason="old")})
    ingestor, agent, state = build(
        {"ingest.trim": {"apply": [], "deviations": []}}, layouts=layouts
    )
    await seed(state, gone, *goals)

    measured = (await load_surfaces(state, SPACE, thresholds={}, default=DEFAULT_THRESHOLD)).size()
    await ingestor.trim(
        SPACE, measured=measured, threshold=measured - 1, decision_id=DECISION, caused_by=OVERSIZE
    )

    (request,) = agent.requests
    assert '"removed": true' in _shown(request)
    assert request.sensitivity is not None
    assert "health" in request.sensitivity


async def test_an_idle_unsliced_trim_is_not_stamped_with_a_line_its_render_dropped() -> None:
    """#1393 F2: after an idle gap the trim's render rebases, so the departed health entry's old
    line is gone from what the ask carries, and its label must not stamp the ask either."""
    from datetime import timedelta

    from ppma.core.ingestor import prompts
    from ppma.core.surface.layout import IDLE_REBASE, SURFACE_EXTERNAL, SurfaceLayouts
    from tests.core.ingestor.helpers import clock

    health = _labelled("h1", "fact", Sensitivity.HEALTH)
    goals = [_labelled(f"g{n}", "goal", Sensitivity.GENERAL) for n in range(1, 13)]
    layouts = SurfaceLayouts()
    earlier = clock() - IDLE_REBASE - timedelta(minutes=1)
    layouts.render(SPACE, SURFACE_EXTERNAL, (health, *goals), {}, earlier, task=prompts.TRIM)
    gone = health.model_copy(update={"lifecycle": Lifecycle(state="retired", reason="old")})
    ingestor, agent, state = build(
        {"ingest.trim": {"apply": [], "deviations": []}}, layouts=layouts
    )
    await seed(state, gone, *goals)

    measured = (await load_surfaces(state, SPACE, thresholds={}, default=DEFAULT_THRESHOLD)).size()
    await ingestor.trim(
        SPACE, measured=measured, threshold=measured - 1, decision_id=DECISION, caused_by=OVERSIZE
    )

    (request,) = agent.requests
    assert '"h1"' not in _shown(request)
    assert request.sensitivity is not None
    assert "health" not in request.sensitivity
