"""``Ingestor.ingest``: one event through gate, extract and jurisdiction, as a proposal."""

import base64
import json

import pytest

from ppma.core.ingestor import prompts
from ppma.core.surface.entry import Claim, Origin, Tier
from ppma.hyper_agent.ports.ask import JsonShape
from ppma.hyper_agent.ports.errors import PermanentInferenceError, TransientInferenceError
from ppma_contracts.envelope import Message, ResourceRef
from tests.core.ingestor.helpers import (
    DECISION,
    EVENT,
    NOW,
    SPACE,
    at,
    build,
    delta,
    entries_of,
    entry,
    extract,
    gate,
    intake,
    jurisdiction,
    keys,
    message,
    observe,
    record,
    seed,
    tasks,
    user_request,
)

pytestmark = pytest.mark.anyio


async def test_plain_event_becomes_an_entry_with_nodes_timer_wake_and_basis() -> None:
    until = at(6).isoformat()
    ingestor, agent, _ = build(
        {
            "ingest.gate": gate("digest", ["episode"], "a logged meal"),
            "ingest.extract": extract(record("episode", "Lunch of 1200 kcal", kcal=1200)),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.8, until=until)),
        }
    )
    proposal = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)

    assert tasks(agent) == ["ingest.gate", "ingest.extract", "ingest.jurisdiction"]
    assert proposal.skipped is None
    assert proposal.changed == ("e0001",)
    created = entries_of(proposal)["e0001"]
    assert created.category == "episode"
    assert created.claim.text == "Lunch of 1200 kcal"
    assert created.claim.data == {"kcal": 1200}
    assert created.origin is Origin.EXTRACTED
    assert created.confidence == 0.8
    assert created.tier is Tier.SITUATION
    assert created.until == at(6)
    assert [replica.event_id for replica in created.evidence] == [EVENT]
    assert proposal.external_changed is True

    event_node = delta(proposal, f"skeleton/nodes/{EVENT}")
    assert event_node["summary"] == "a logged meal"
    assert event_node["refs"] == {"type": "diet.meal_logged", "app": "diet"}
    assert delta(proposal, "skeleton/nodes/e0001")["summary"] == "episode: Lunch of 1200 kcal"
    decision = delta(proposal, f"skeleton/nodes/{DECISION}")
    links = {(link["kind"], link["to"]) for link in decision["links"]}
    assert ("caused", EVENT) in links
    assert ("produced", "e0001") in links

    timer = delta(proposal, "scheduler/timers/until:e0001")
    assert timer == {
        "timer_id": "until:e0001",
        "due_at": until,
        "status": "pending",
        "payload": {"kind": "until", "entry_id": "e0001"},
    }
    wake = delta(proposal, f"surface/wake/{DECISION}")
    assert wake["kinds"] == ["surface_change"]
    assert set(wake["refs"]) == {"e0001", EVENT, "from:diet"}  # the app it came in (#428)
    assert proposal.wake is not None
    assert proposal.wake.kinds == ("surface_change",)

    kinds = [(ref.kind, ref.ref) for ref in proposal.basis]
    assert ("event", EVENT) in kinds
    assert ("memory", "e0001") in kinds
    assert kinds[-2][0] == "cost"
    assert kinds[-1] == ("model", "fake"), "three asks, one agent: named once"
    assert proposal.cost.calls == 3
    assert "observe (e0001): new" in proposal.rationale


async def test_a_read_only_app_item_says_so_on_the_entry_it_shaped() -> None:
    """#1092: ``eventkit`` reads every calendar but writes only its own. An item outside it
    carries ``ppma: false``, which the Core turns into a plain fact and a ``changeable`` flag."""
    ingestor, _, _ = build(
        {
            "ingest.gate": gate("digest", ["commitment"], "a new tennis block"),
            "ingest.extract": extract(record("commitment", "Tennis with Alex")),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.8)),
        }
    )
    event = message(
        kind="eventkit.event_added",
        app="eventkit",
        payload={"id": "ev-1", "title": "Tennis", "calendar": "Gmail", "ppma": False},
    )
    proposal = await ingestor.ingest(SPACE, event, skip_gate=False, decision_id=DECISION)

    created = entries_of(proposal)["e0001"]
    assert created.claim.text == (
        "Tennis with Alex. In your Gmail calendar; PPMA can read it but not change it."
    )
    assert created.claim.data == {
        "id": "ev-1",
        "changeable": False,
        "ppma": False,
        "calendar": "Gmail",
    }
    assert "read-only: e0001 is in your Gmail calendar" in proposal.rationale


async def test_an_item_in_a_calendar_the_owner_allowed_is_not_marked_read_only() -> None:
    """#1094: ``writable`` (the owner switched the calendar on) wins over ``ppma: false``."""
    ingestor, _, _ = build(
        {
            "ingest.gate": gate("digest", ["commitment"], "a new tennis block"),
            "ingest.extract": extract(record("commitment", "Tennis with Alex")),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.8)),
        }
    )
    event = message(
        kind="eventkit.event_added",
        app="eventkit",
        payload={
            "id": "ev-1",
            "title": "Tennis",
            "calendar": "Gmail",
            "ppma": False,
            "writable": True,
        },
    )
    proposal = await ingestor.ingest(SPACE, event, skip_gate=False, decision_id=DECISION)

    created = entries_of(proposal)["e0001"]
    assert "changeable" not in created.claim.data
    assert "not change it" not in created.claim.text


async def test_the_gate_sees_both_surfaces_and_one_line_categories() -> None:
    ingestor, agent, state = build({"ingest.gate": gate("noise", [], "nothing new")})
    await seed(
        state,
        entry("hi", confidence=0.9, text="On the external surface"),
        entry("lo", confidence=0.2, text="A hypothesis"),
    )
    await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    request = agent.requests[0]
    labels = [block.label for block in request.context]
    assert labels == ["CATEGORIES", "SURFACE_EXTERNAL", "SURFACE_INTERNAL", "EVENT", "NOW"]
    assert "On the external surface" in request.context[1].content
    assert "A hypothesis" in request.context[2].content
    assert "A hypothesis" not in request.context[1].content
    assert '"identity_hint"' not in request.context[0].content
    assert isinstance(request.shape, JsonShape)


async def test_noise_records_the_reason_on_the_event_node_and_changes_nothing() -> None:
    ingestor, agent, _ = build({"ingest.gate": gate("noise", [], "a heartbeat")})
    proposal = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    assert tasks(agent) == ["ingest.gate"]
    assert proposal.changed == ()
    assert proposal.wake is None
    assert proposal.skipped is None
    assert keys(proposal, "surface/entries/") == []
    assert delta(proposal, f"skeleton/nodes/{EVENT}")["summary"] == "noise: a heartbeat"
    assert proposal.rationale.startswith("noise: a heartbeat")
    assert sorted(keys(proposal, "skeleton/nodes/")) == sorted(
        [f"skeleton/nodes/{EVENT}", f"skeleton/nodes/{DECISION}"]
    )


async def test_skip_gate_goes_to_extract_with_every_category() -> None:
    ingestor, agent, _ = build(
        {
            "ingest.extract": extract(record("fact")),
            "ingest.jurisdiction": jurisdiction(observe()),
        }
    )
    proposal = await ingestor.ingest(
        SPACE, message(kind="command.outcome"), skip_gate=True, decision_id=DECISION
    )
    assert tasks(agent) == ["ingest.extract", "ingest.jurisdiction"]
    categories = next(b for b in agent.requests[0].context if b.label == "CATEGORIES")
    assert '"name": "procedure"' in categories.content
    assert '"name": "fact"' in categories.content
    assert delta(proposal, f"skeleton/nodes/{EVENT}")["summary"] == "command.outcome from diet"


async def test_other_categories_run_one_second_extract_pass() -> None:
    ingestor, agent, _ = build(
        {
            "ingest.gate": gate("digest", ["fact"]),
            "ingest.extract": [
                extract(record("fact", "Weight 78 kg"), other=["goal", "nonsense", "fact"]),
                extract(record("goal", "70 kg by Dec 31"), other=["preference"]),
            ],
            "ingest.jurisdiction": jurisdiction(observe(0, 0.9), observe(1, 0.9)),
        }
    )
    proposal = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    assert tasks(agent) == [
        "ingest.gate",
        "ingest.extract",
        "ingest.extract",
        "ingest.jurisdiction",
    ]
    second = next(b for b in agent.requests[2].context if b.label == "CATEGORIES")
    assert '"name": "goal"' in second.content
    assert '"name": "fact"' not in second.content
    records = next(b for b in agent.requests[3].context if b.label == "RECORDS")
    assert "Weight 78 kg" in records.content
    assert "70 kg by Dec 31" in records.content
    assert len(entries_of(proposal)) == 2
    assert "second extract pass: goal" in proposal.rationale


async def test_a_dropped_application_leaves_the_others_applied_and_is_named() -> None:
    ingestor, _, _ = build(
        {
            "ingest.gate": gate(),
            "ingest.extract": extract(record("fact")),
            "ingest.jurisdiction": jurisdiction(
                {"verb": "reinforce", "args": {"entry": "ghost"}, "reason": "more"},
                observe(0, 0.6),
                {"verb": "teleport", "args": {}, "reason": "?"},
            ),
        }
    )
    proposal = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    assert proposal.changed == ("e0001",)
    assert "dropped reinforce: precondition 'active:$entry': unknown entry 'ghost'" in (
        proposal.rationale
    )
    assert "dropped teleport: not a registered verb" in proposal.rationale


async def test_a_user_event_ignores_model_origin_and_confidence() -> None:
    ingestor, _, _ = build(
        {
            "ingest.intake": intake(
                record("preference", "Prefers morning runs"),
                apply=(observe(0, 0.3, origin="app", source_app="diet"),),
            )
        }
    )
    proposal = await ingestor.ingest(
        SPACE,
        user_request("I prefer morning runs"),
        skip_gate=True,
        decision_id=DECISION,
    )
    created = entries_of(proposal)["e0001"]
    assert created.origin is Origin.USER
    assert created.source_app is None
    assert created.confidence == 1.0
    wake = delta(proposal, f"surface/wake/{DECISION}")
    assert wake["kinds"] == ["surface_change", "user_request"]


async def test_an_asserted_app_record_is_the_apps_own_entry() -> None:
    ingestor, _, _ = build(
        {
            "ingest.gate": gate("digest", ["goal"]),
            "ingest.extract": extract(
                record("goal", "70 kg by Dec 31", asserted=True),
                record("fact", "Mail says: lunch at 12", asserted=False),
            ),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.4), observe(1, 0.4)),
        }
    )
    proposal = await ingestor.ingest(
        SPACE, message(app="health", kind="health.goal_set"), skip_gate=False, decision_id=DECISION
    )
    created = entries_of(proposal)
    own = created["e0001"]
    assert own.origin is Origin.APP
    assert own.source_app == "health"
    assert own.confidence == 1.0
    carried = created["e0002"]
    assert carried.origin is Origin.EXTRACTED
    assert carried.source_app is None
    assert carried.confidence == 0.4


async def test_rule_2_fallback_keeps_a_user_request_the_model_ignored() -> None:
    ingestor, _, _ = build({"ingest.intake": intake()})
    proposal = await ingestor.ingest(
        SPACE, user_request("Book a dentist"), skip_gate=True, decision_id=DECISION
    )
    created = entries_of(proposal)["e0001"]
    assert created.category == "episode"
    assert created.claim.text == "User asked: Book a dentist"
    assert created.origin is Origin.USER
    assert created.confidence == 1.0
    assert created.tier is Tier.SITUATION
    assert created.until == at(24)
    assert [replica.event_id for replica in created.evidence] == [EVENT]
    assert delta(proposal, "scheduler/timers/until:e0001")["due_at"] == at(24).isoformat()
    assert proposal.wake is not None
    assert "user_request" in proposal.wake.kinds
    assert "rule 2: episode e0001" in proposal.rationale


async def test_rule_2_does_not_double_an_entry_the_verbs_made() -> None:
    ingestor, _, _ = build(
        {"ingest.intake": intake(record("commitment", "Dentist, Friday"), apply=(observe(0, 0.9),))}
    )
    proposal = await ingestor.ingest(
        SPACE, user_request("Book a dentist"), skip_gate=True, decision_id=DECISION
    )
    assert list(entries_of(proposal)) == ["e0001"]
    assert "rule 2" not in proposal.rationale


async def test_a_moved_until_rewrites_the_same_timer_key() -> None:
    ingestor, _, state = build(
        {
            "ingest.gate": gate(),
            "ingest.extract": extract(record("fact")),
            "ingest.jurisdiction": jurisdiction(
                {
                    "verb": "reinforce",
                    "args": {"entry": "s1", "record": 0, "until": at(48).isoformat()},
                    "reason": "still going",
                }
            ),
        }
    )
    await seed(state, entry("s1", until=at(12)))
    proposal = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    timer = delta(proposal, "scheduler/timers/until:s1")
    assert timer["due_at"] == at(48).isoformat()
    assert timer["status"] == "pending"
    assert proposal.changed == ("s1",)
    decision = delta(proposal, f"skeleton/nodes/{DECISION}")
    assert {"kind": "relied", "to": "s1"} in decision["links"]
    assert ("memory", "s1") in [(ref.kind, ref.ref) for ref in proposal.basis]


async def test_retiring_discards_the_pending_timer() -> None:
    ingestor, _, state = build(
        {
            "ingest.gate": gate(),
            "ingest.extract": extract(record("fact")),
            "ingest.jurisdiction": jurisdiction(
                {"verb": "resolve", "args": {"entry": "s1", "reason": "done"}, "reason": "done"}
            ),
        }
    )
    await seed(state, entry("s1", until=at(12)))
    proposal = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    timer = delta(proposal, "scheduler/timers/until:s1")
    assert timer["status"] == "discarded"
    assert timer["timer_id"] == "until:s1"
    assert not entries_of(proposal)["s1"].active
    assert delta(proposal, "skeleton/nodes/s1")["summary"].endswith("(retired)")
    assert proposal.external_changed is True


async def test_an_unchanged_evidence_only_entry_keeps_its_timer() -> None:
    ingestor, _, state = build(
        {
            "ingest.gate": gate(),
            "ingest.extract": extract(record("fact")),
            "ingest.jurisdiction": jurisdiction(
                {"verb": "reinforce", "args": {"entry": "s1", "record": 0}, "reason": "again"}
            ),
        }
    )
    await seed(state, entry("s1", until=at(12)))
    proposal = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    assert keys(proposal, "scheduler/timers/") == []
    assert proposal.changed == ("s1",)


async def test_an_internal_only_change_does_not_wake() -> None:
    ingestor, _, _ = build(
        {
            "ingest.gate": gate(),
            "ingest.extract": extract(record("fact")),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.2)),
        }
    )
    proposal = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    assert proposal.changed == ("e0001",)
    assert proposal.external_changed is False
    assert proposal.wake is None
    assert keys(proposal, "surface/wake/") == []


async def test_extra_wake_kinds_force_a_wake() -> None:
    ingestor, _, _ = build({"ingest.extract": extract(), "ingest.jurisdiction": jurisdiction()})
    proposal = await ingestor.ingest(
        SPACE,
        message(kind="command.outcome"),
        skip_gate=True,
        decision_id=DECISION,
        wake_kinds=("answer",),
    )
    assert proposal.wake is not None
    assert proposal.wake.kinds == ("answer",)


async def test_a_malformed_answer_twice_skips_without_deltas() -> None:
    ingestor, agent, _ = build({"ingest.gate": gate(), "ingest.extract": {"records": "not a list"}})
    proposal = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    assert proposal.skipped is not None
    assert proposal.skipped.startswith("ingest.extract:")
    assert proposal.deltas == ()
    assert proposal.changed == ()
    assert proposal.wake is None
    assert proposal.rationale.startswith("skipped: ingest.extract")
    assert tasks(agent) == ["ingest.gate", "ingest.extract"]
    assert proposal.cost.calls == 1  # the gate ran; the failed stage adds nothing
    assert (proposal.basis[0].kind, proposal.basis[0].ref) == ("event", EVENT)


async def test_a_permanent_error_in_jurisdiction_is_contained() -> None:
    ingestor, _, _ = build(
        {
            "ingest.gate": gate(),
            "ingest.extract": extract(record("fact")),
            "ingest.jurisdiction": PermanentInferenceError("replay miss"),
        }
    )
    proposal = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    assert proposal.skipped == "ingest.jurisdiction: replay miss"
    assert proposal.deltas == ()


async def test_a_transient_error_propagates() -> None:
    ingestor, _, _ = build({"ingest.gate": TransientInferenceError("timeout")})
    with pytest.raises(TransientInferenceError):
        await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)


async def test_resources_reach_gate_and_extract_as_attachments() -> None:
    ingestor, agent, _ = build(
        {
            "ingest.gate": gate(),
            "ingest.extract": extract(),
            "ingest.jurisdiction": jurisdiction(),
        }
    )
    resource = ResourceRef(uri="mail://1/body.pdf", mime_type="application/pdf", title="Body")
    plain = ResourceRef(uri="notes://page/7")
    await ingestor.ingest(
        SPACE, message(resources=[resource, plain]), skip_gate=False, decision_id=DECISION
    )
    for request in agent.requests[:2]:
        names = [(a.name, a.mime_type, a.uri, a.data) for a in request.attachments]
        assert names == [
            ("Body", "application/pdf", "mail://1/body.pdf", None),
            ("notes://page/7", "application/octet-stream", "notes://page/7", None),
        ]
    assert agent.requests[2].attachments == ()
    event = next(b for b in agent.requests[0].context if b.label == "EVENT")
    assert "mail://1/body.pdf" in event.content


async def test_a_photo_reaches_only_the_asks_that_look_at_it() -> None:
    """#601, §13.3: gate and extract carry the bytes; jurisdiction reads their records and gets
    none. The attachment never lengthens an ask's one wall budget (§15)."""
    ingestor, agent, _ = build(
        {"ingest.gate": gate(), "ingest.extract": extract(), "ingest.jurisdiction": jurisdiction()}
    )
    photo = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8" + b"x" * 16).decode()
    resource = ResourceRef(uri=photo, mime_type="image/jpeg", title="lunch.jpg")
    await ingestor.ingest(
        SPACE, message(resources=[resource]), skip_gate=False, decision_id=DECISION
    )
    assert tasks(agent) == ["ingest.gate", "ingest.extract", "ingest.jurisdiction"]
    gate_asked, extract_asked, jurisdiction_asked = agent.requests
    assert [attachment.uri for attachment in gate_asked.attachments] == [photo]
    assert [attachment.uri for attachment in extract_asked.attachments] == [photo]
    assert jurisdiction_asked.attachments == ()
    # Each ask leaves its wall bound to the deployment, so each still has exactly one (#564).
    assert [request.budget.max_seconds for request in agent.requests] == [None, None, None]
    for request, marker in ((gate_asked, "attached"), (jurisdiction_asked, "not attached")):
        event = json.loads(
            next(block for block in request.context if block.label == "EVENT").content
        )
        assert event["resources"][0]["uri"] == f"data:image/jpeg (18 bytes, {marker})"


async def test_jurisdiction_sees_records_verbs_and_the_event_summary() -> None:
    ingestor, agent, _ = build(
        {
            "ingest.gate": gate("digest", ["fact"], "weight logged"),
            "ingest.extract": extract(record("fact", "Weight 78 kg", kg=78)),
            "ingest.jurisdiction": jurisdiction(),
        }
    )
    await ingestor.ingest(SPACE, message(payload={"kg": 78}), skip_gate=False, decision_id=DECISION)
    request = agent.requests[2]
    labels = [block.label for block in request.context]
    assert labels == [
        "CATEGORIES",
        "VERBS",
        "SURFACE_EXTERNAL",
        "SURFACE_INTERNAL",
        "EVENT",
        "RECORDS",
        "NOW",
    ]
    event = request.context[4].content
    assert '"summary": "weight logged"' in event
    assert '"payload"' not in event
    assert '"index": 0' in request.context[5].content
    assert '"name": "observe"' in request.context[1].content
    assert json.loads(request.context[-1].content)["time"] == NOW.isoformat()


async def test_an_inline_picture_is_attached_once_never_pasted_into_the_prompt() -> None:
    """#370: the EVENT block names a ``data:`` resource and its size; its bytes reach the model
    only as the attachment (a 144 KB photo made every Ingestor prompt ~196 KB of base64)."""
    ingestor, agent, _ = build(
        {
            "ingest.gate": gate(),
            "ingest.extract": extract(),
            "ingest.jurisdiction": jurisdiction(),
        }
    )
    photo = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8" + b"x" * 3000).decode()
    resource = ResourceRef(uri=photo, mime_type="image/jpeg", title="lunch.jpg")
    await ingestor.ingest(
        SPACE, message(resources=[resource]), skip_gate=False, decision_id=DECISION
    )
    for request in agent.requests:
        for block in request.context:
            assert "base64," not in block.content, (request.task, block.label)
    assert agent.requests[0].attachments[0].uri == photo
    event = json.loads(next(b for b in agent.requests[1].context if b.label == "EVENT").content)
    assert event["resources"] == [
        {
            "uri": "data:image/jpeg (3002 bytes, attached)",
            "mime_type": "image/jpeg",
            "title": "lunch.jpg",
        }
    ]


def test_extract_asks_what_an_attached_picture_shows_and_estimates_nothing() -> None:
    """#370 boundary: identifications from a picture are recorded; numbers the event does not
    give (the app's job) are not estimated."""
    framing = prompts.EXTRACT_FRAMING
    assert "picture" in framing
    assert "what is in" in framing
    assert "estimate" in framing


async def test_an_observe_of_an_app_record_identity_reinforces_it() -> None:
    """#389: a mail saying "Alex is a tennis partner" must add evidence to the app's record,
    not put a second entry with the same identity on the surface."""
    ingestor, _, state = build(
        {
            "ingest.gate": gate("digest", ["relation"]),
            "ingest.extract": extract(
                record(
                    "relation",
                    "Alex is a tennis partner",
                    subject="User",
                    relation="Tennis  partner",
                    object="alex",
                )
            ),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.92)),
        }
    )
    await seed(
        state,
        entry(
            "r1",
            category="relation",
            text="Alex is a tennis partner",
            data={"subject": "user", "relation": "tennis partner", "object": "Alex"},
            origin=Origin.APP,
            source_app="contacts",
            confidence=1.0,
            tier=Tier.PROFILE,
        ),
    )
    proposal = await ingestor.ingest(
        SPACE, message(app="mail", kind="mail.received"), skip_gate=False, decision_id=DECISION
    )
    entries = entries_of(proposal)
    assert list(entries) == ["r1"]
    reinforced = entries["r1"]
    assert reinforced.confidence == 1.0
    assert [replica.event_id for replica in reinforced.evidence] == [EVENT]
    assert "same relation as r1" in proposal.rationale
    assert ("memory", "r1") in [(ref.kind, ref.ref) for ref in proposal.basis]


async def test_an_observe_of_a_different_object_creates_an_entry() -> None:
    ingestor, _, state = build(
        {
            "ingest.gate": gate("digest", ["relation"]),
            "ingest.extract": extract(
                record(
                    "relation",
                    "Sam is a tennis partner",
                    subject="User",
                    relation="Tennis partner",
                    object="Sam",
                )
            ),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.92)),
        }
    )
    await seed(
        state,
        entry(
            "r1",
            category="relation",
            text="Alex is a tennis partner",
            data={"subject": "user", "relation": "tennis partner", "object": "Alex"},
            origin=Origin.APP,
            source_app="contacts",
            confidence=1.0,
            tier=Tier.PROFILE,
        ),
    )
    proposal = await ingestor.ingest(
        SPACE, message(app="mail", kind="mail.received"), skip_gate=False, decision_id=DECISION
    )
    entries = entries_of(proposal)
    assert "e0001" in entries
    assert "r1" not in entries


async def test_an_observe_with_a_bogus_link_id_still_creates_the_entry() -> None:
    """#764: a model putting a non-existent entry id in an observe's links must not lose it."""
    ingestor, _, _ = build(
        {
            "ingest.gate": gate("digest", ["episode"]),
            "ingest.extract": extract(record("episode", "Lunch of 1450 kcal", kcal=1450)),
            "ingest.jurisdiction": jurisdiction(
                observe(0, 0.9, links=[{"kind": "about", "to": "01J0000000000000000000EV99"}])
            ),
        }
    )
    proposal = await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    created = entries_of(proposal)["e0001"]
    assert created.claim.text == "Lunch of 1450 kcal"
    assert created.links == ()
    assert "dropped observe" not in proposal.rationale
    assert "ignored link to unknown entry '01J0000000000000000000EV99'" in proposal.rationale


async def test_an_observe_of_a_changed_value_is_not_folded_into_the_old_one() -> None:
    """A second lunch, or a fact whose value moved, shares the identity but not the data."""
    ingestor, _, state = build(
        {
            "ingest.gate": gate("digest", ["episode"]),
            "ingest.extract": extract(
                record(
                    "episode",
                    "Dinner logged, 900 kcal",
                    source="diet",
                    occurrence="meal_logged",
                    kcal=900,
                )
            ),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.95)),
        }
    )
    await seed(
        state,
        entry(
            "m1",
            category="episode",
            text="Lunch logged, 620 kcal",
            data={"source": "diet", "occurrence": "meal_logged", "kcal": 620},
            confidence=0.95,
        ),
    )
    proposal = await ingestor.ingest(
        SPACE, message(app="diet", kind="diet.meal_logged"), skip_gate=False, decision_id=DECISION
    )
    entries = entries_of(proposal)
    assert "e0001" in entries
    assert "m1" not in entries


async def test_two_lunches_with_the_same_details_stay_two_episodes() -> None:
    """An episode's hint (source, occurrence) names a kind of thing: never redirected."""
    ingestor, _, state = build(
        {
            "ingest.gate": gate("digest", ["episode"]),
            "ingest.extract": extract(
                record("episode", "Lunch logged", source="diet", occurrence="meal_logged")
            ),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.95)),
        }
    )
    await seed(
        state,
        entry(
            "m1",
            category="episode",
            text="Lunch logged",
            data={"source": "diet", "occurrence": "meal_logged"},
            confidence=0.95,
        ),
    )
    proposal = await ingestor.ingest(
        SPACE, message(app="diet", kind="diet.meal_logged"), skip_gate=False, decision_id=DECISION
    )
    entries = entries_of(proposal)
    assert "e0001" in entries
    assert "m1" not in entries


async def test_a_relation_whose_detail_moved_is_a_new_observation() -> None:
    ingestor, _, state = build(
        {
            "ingest.gate": gate("digest", ["relation"]),
            "ingest.extract": extract(
                record(
                    "relation",
                    "Alex is a tennis partner since 2025",
                    subject="user",
                    relation="tennis partner",
                    object="Alex",
                    since="2025",
                )
            ),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.8)),
        }
    )
    await seed(
        state,
        entry(
            "r1",
            category="relation",
            text="Alex is a tennis partner since 2023",
            data={
                "subject": "user",
                "relation": "tennis partner",
                "object": "Alex",
                "since": "2023",
            },
            confidence=0.7,
            tier=Tier.PROFILE,
        ),
    )
    proposal = await ingestor.ingest(
        SPACE, message(app="mail", kind="mail.received"), skip_gate=False, decision_id=DECISION
    )
    entries = entries_of(proposal)
    assert "e0001" in entries
    assert "r1" not in entries


async def test_an_app_s_own_record_of_an_inferred_relation_keeps_its_own_entry() -> None:
    """Folding the app's record into PPMA's inference as evidence would drop its authority."""
    ingestor, _, state = build(
        {
            "ingest.gate": gate("digest", ["relation"]),
            "ingest.extract": extract(
                record(
                    "relation",
                    "Alex is a tennis partner",
                    asserted=True,
                    subject="user",
                    relation="tennis partner",
                    object="Alex",
                )
            ),
            "ingest.jurisdiction": jurisdiction(observe(0, 1.0)),
        }
    )
    await seed(
        state,
        entry(
            "r1",
            category="relation",
            text="Alex is probably a tennis partner",
            data={"subject": "user", "relation": "tennis partner", "object": "Alex"},
            origin=Origin.INFERRED,
            confidence=0.6,
            tier=Tier.PROFILE,
        ),
    )
    proposal = await ingestor.ingest(
        SPACE,
        message(app="contacts", kind="contacts.updated"),
        skip_gate=False,
        decision_id=DECISION,
    )
    entries = entries_of(proposal)
    assert entries["e0001"].origin is Origin.APP
    assert "r1" not in entries


async def test_an_extracted_record_of_an_inferred_relation_reinforces_it() -> None:
    ingestor, _, state = build(
        {
            "ingest.gate": gate("digest", ["relation"]),
            "ingest.extract": extract(
                record(
                    "relation",
                    "Alex is a tennis partner",
                    subject="user",
                    relation="tennis partner",
                    object="Alex",
                )
            ),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.7)),
        }
    )
    await seed(
        state,
        entry(
            "r1",
            category="relation",
            text="Alex is probably a tennis partner",
            data={"subject": "user", "relation": "tennis partner", "object": "Alex"},
            origin=Origin.INFERRED,
            confidence=0.6,
            tier=Tier.PROFILE,
        ),
    )
    proposal = await ingestor.ingest(
        SPACE, message(app="mail", kind="mail.received"), skip_gate=False, decision_id=DECISION
    )
    entries = entries_of(proposal)
    assert "e0001" not in entries
    assert entries["r1"].confidence == 0.7
    assert len(entries["r1"].evidence) == 1


async def test_an_unplaced_response_is_redirected_onto_a_held_entry_too() -> None:
    """An unplaced response still teaches existing entries (ADR-0032 Amendment 1 point 2 deferred):
    its duplicate observe reinforces the held entry, which stays placed; the Core's episode carries
    the mark, since the response created no entry of its own."""
    ingestor, _, state = build(
        {
            "ingest.gate": gate("digest", ["relation"]),
            "ingest.extract": extract(
                record(
                    "relation",
                    "Alex is a tennis partner",
                    subject="user",
                    relation="tennis partner",
                    object="Alex",
                )
            ),
            "ingest.jurisdiction": {
                "apply": [observe(0, 0.8)],
                "deviations": [],
                "unplaced": ["an invitation to play"],
            },
        }
    )
    await seed(
        state,
        entry(
            "r1",
            category="relation",
            text="Alex is a tennis partner",
            data={"subject": "user", "relation": "tennis partner", "object": "Alex"},
            confidence=0.7,
            tier=Tier.PROFILE,
        ),
    )
    proposal = await ingestor.ingest(
        SPACE, message(app="mail", kind="mail.received"), skip_gate=False, decision_id=DECISION
    )
    entries = entries_of(proposal)
    assert "r1" in entries, "the reinforce changed the held entry"
    assert entries["r1"].unplaced is None
    (marked,) = [e for e in entries.values() if e.unplaced is not None]
    assert marked.category == "episode"


async def test_an_observe_raises_an_inferred_entry_confidence() -> None:
    ingestor, _, state = build(
        {
            "ingest.gate": gate("digest", ["relation"]),
            "ingest.extract": extract(
                record(
                    "relation",
                    "Alex is a tennis partner",
                    subject="User",
                    relation="Tennis partner",
                    object="Alex",
                )
            ),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.9)),
        }
    )
    await seed(
        state,
        entry(
            "r1",
            category="relation",
            text="Alex is a tennis partner",
            data={"subject": "user", "relation": "tennis partner", "object": "alex"},
            origin=Origin.EXTRACTED,
            confidence=0.6,
            tier=Tier.PROFILE,
        ),
    )
    proposal = await ingestor.ingest(
        SPACE, message(app="mail", kind="mail.received"), skip_gate=False, decision_id=DECISION
    )
    entries = entries_of(proposal)
    assert list(entries) == ["r1"]
    assert entries["r1"].confidence == 0.9


async def test_two_observes_of_one_identity_make_one_entry() -> None:
    ingestor, _, _ = build(
        {
            "ingest.gate": gate("digest", ["relation"]),
            "ingest.extract": extract(
                record(
                    "relation",
                    "Alex is a tennis partner",
                    subject="User",
                    relation="Tennis partner",
                    object="Alex",
                ),
                record(
                    "relation",
                    "Alex, tennis",
                    subject="user",
                    relation="tennis  partner",
                    object="alex",
                ),
            ),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.9), observe(1, 0.9)),
        }
    )
    proposal = await ingestor.ingest(
        SPACE, message(app="mail", kind="mail.received"), skip_gate=False, decision_id=DECISION
    )
    entries = entries_of(proposal)
    assert list(entries) == ["e0001"]
    assert len(entries["e0001"].evidence) == 2


async def test_an_observe_without_all_identity_fields_creates_an_entry() -> None:
    ingestor, _, state = build(
        {
            "ingest.gate": gate("digest", ["relation"]),
            "ingest.extract": extract(
                record("relation", "Alex is a tennis partner", subject="User", relation="Tennis")
            ),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.9)),
        }
    )
    await seed(
        state,
        entry(
            "r1",
            category="relation",
            text="Alex is a tennis partner",
            data={"subject": "user", "relation": "tennis", "object": "Alex"},
            origin=Origin.APP,
            source_app="contacts",
            confidence=1.0,
            tier=Tier.PROFILE,
        ),
    )
    proposal = await ingestor.ingest(
        SPACE, message(app="mail", kind="mail.received"), skip_gate=False, decision_id=DECISION
    )
    entries = entries_of(proposal)
    assert "e0001" in entries
    assert entries["e0001"].category == "relation"
    assert "r1" not in entries


def test_an_untitled_inline_resource_is_named_without_its_bytes() -> None:
    """#370 review: ``attachments_of`` named an untitled resource by its URI, so a ``data:``
    attachment's name (rendered in the prompt, and a file name) was the whole base64."""
    photo = "data:image/png;base64," + base64.b64encode(b"\x89PNG" + b"x" * 3000).decode()
    (attachment,) = prompts.attachments_of([ResourceRef(uri=photo, mime_type="image/png")])
    assert attachment.name == "data:image/png (3004 bytes, attached)"
    assert attachment.uri == photo
    (plain,) = prompts.attachments_of([ResourceRef(uri="notes://page/7")])
    assert plain.name == "notes://page/7"


def test_an_inline_resource_without_a_media_type_takes_the_uri_s() -> None:
    """#372 review: ``mime_type`` is optional; a ``data:image/…`` resource is still a picture."""
    (attachment,) = prompts.attachments_of(
        [ResourceRef(uri="data:image/jpeg;base64,/9j/", title="lunch.jpg")]
    )
    assert attachment.mime_type == "image/jpeg"
    (plain,) = prompts.attachments_of([ResourceRef(uri="notes://page/7")])
    assert plain.mime_type == "application/octet-stream"


async def test_a_ppma_event_names_no_app_it_came_in() -> None:
    # #434 review: a mission report is a `ppma.*` event; `ppma` is no app to tell the user in.
    ingestor, _, _ = build(
        {
            "ingest.extract": extract(record("fact", "The plan has no gaps")),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.8)),
        }
    )
    report = message(kind="ppma.mission_reported", app="ppma", payload={"report": "No gaps."})
    proposal = await ingestor.ingest(SPACE, report, skip_gate=True, decision_id=DECISION)
    wake = delta(proposal, f"surface/wake/{DECISION}")
    assert not [ref for ref in wake["refs"] if ref.startswith("from:")]


async def test_an_older_entry_the_event_only_reinforced_is_not_marked_read_only() -> None:
    """#1092 review F2: only the item's own entry carries the fact, never a reinforced one."""
    from ppma.core.ingestor.changeability import mark_unchangeable

    event = message(
        kind="eventkit.event_added",
        app="eventkit",
        payload={"id": "ev-1", "title": "Tennis", "calendar": "Gmail", "ppma": False},
    )
    ingestor, _, _ = build(
        {
            "ingest.gate": gate("digest", ["commitment"], "a new tennis block"),
            "ingest.extract": extract(record("commitment", "Tennis with Alex")),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.8)),
        }
    )
    proposal = await ingestor.ingest(SPACE, event, skip_gate=False, decision_id=DECISION)
    entries = dict(entries_of(proposal))
    created = entries["e0001"]
    plain = created.model_copy(update={"claim": Claim(text="Tennis with Alex.", data={})})
    # Present before this replay, only reinforced by the event: never the item's own entry.
    assert mark_unchangeable({"e0001": plain}, [event], before=frozenset({"e0001"})) == ()
    # New in this replay and shaped by the event: it is the item's own entry.
    assert mark_unchangeable({"e0001": plain}, [event], before=frozenset())


async def test_a_calendar_switched_on_later_takes_the_mark_off() -> None:
    """#1094/#1092 review F3: a `writable` event clears the mark an earlier read-only one set."""
    from ppma.core.ingestor.changeability import mark_unchangeable

    ingestor, _, _ = build(
        {
            "ingest.gate": gate("digest", ["commitment"], "a new tennis block"),
            "ingest.extract": extract(record("commitment", "Tennis with Alex")),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.8)),
        }
    )
    event = message(
        kind="eventkit.event_added",
        app="eventkit",
        payload={"id": "ev-1", "title": "Tennis", "calendar": "Gmail", "ppma": False},
    )
    proposal = await ingestor.ingest(SPACE, event, skip_gate=False, decision_id=DECISION)
    entries = dict(entries_of(proposal))
    assert entries["e0001"].claim.data["changeable"] is False

    later = message(
        kind="eventkit.event_changed",
        app="eventkit",
        payload={"id": "ev-1", "calendar": "Gmail", "ppma": False, "writable": True},
    )
    notes = mark_unchangeable(entries, [later])
    assert notes
    assert "changeable" not in entries["e0001"].claim.data
    assert "not change it" not in entries["e0001"].claim.text


async def test_an_older_report_taken_in_late_never_overrides_a_newer_one() -> None:
    """#1123: intake can reach reports out of order (a lagging lane, a re-read); the newest
    report recorded for the item wins in both directions."""
    from datetime import timedelta

    from ppma.core.changeability import Report, item_key, report_of
    from ppma.core.ingestor.changeability import mark_unchangeable

    def report(writable: bool, minutes: int) -> Message:
        return message(
            message_id=f"01M5H41XSV1C2Z1400000000{minutes:02d}",
            kind="eventkit.event_changed",
            app="eventkit",
            payload={"id": "ev-1", "calendar": "Gmail", "ppma": False, "writable": writable},
            occurred_at=NOW + timedelta(minutes=minutes),
        )

    def newest(event: Message) -> dict[tuple[str, str], Report]:
        found = report_of(event)
        assert found is not None
        return {(found.app, item_key(found.item_id)): found}

    tennis = entry("e0001", text="Tennis with Alex.", data={"id": "ev-1"})
    switched_on = report(True, 1)

    # The read-only report reached after the switch went back on: the switch stays on.
    entries = {"e0001": tennis}
    notes = mark_unchangeable(
        entries, [report(False, 0)], before=frozenset(entries), newest=newest(switched_on)
    )
    assert notes == ()
    assert entries["e0001"] == tennis

    # A mark an older read-only report set comes off when intake reaches it late, too.
    marked = {"e0001": tennis}
    assert mark_unchangeable(marked, [report(False, 0)], before=frozenset(marked))
    mark_unchangeable(
        marked, [report(False, 0)], before=frozenset(marked), newest=newest(switched_on)
    )
    assert marked["e0001"].claim.data.get("changeable") is not False
    assert "not change it" not in marked["e0001"].claim.text

    # The newest report is read-only: an older switch-on report does not clear the mark.
    later_off = report(False, 2)
    assert mark_unchangeable(marked, [later_off], before=frozenset(marked))
    assert (
        mark_unchangeable(marked, [switched_on], before=frozenset(marked), newest=newest(later_off))
        == ()
    )
    assert marked["e0001"].claim.data["changeable"] is False


async def test_an_item_moved_into_ppmas_own_calendar_loses_the_mark() -> None:
    """#1092 review F9: ``ppma: true`` with no ``writable`` clears an earlier read-only mark."""
    from ppma.core.ingestor.changeability import mark_unchangeable

    ingestor, _, _ = build(
        {
            "ingest.gate": gate("digest", ["commitment"], "a new tennis block"),
            "ingest.extract": extract(record("commitment", "Tennis with Alex")),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.8)),
        }
    )
    event = message(
        kind="eventkit.event_added",
        app="eventkit",
        payload={"id": "ev-1", "title": "Tennis", "calendar": "Gmail", "ppma": False},
    )
    proposal = await ingestor.ingest(SPACE, event, skip_gate=False, decision_id=DECISION)
    entries = dict(entries_of(proposal))
    moved = message(
        kind="eventkit.event_changed",
        app="eventkit",
        payload={"id": "ev-1", "calendar": "PPMA", "ppma": True},
    )
    assert mark_unchangeable(entries, [moved])
    assert "changeable" not in entries["e0001"].claim.data
    assert "calendar" not in entries["e0001"].claim.data


async def test_a_second_container_replaces_the_fact_instead_of_adding_one() -> None:
    """#1092 review F11: an item seen in another calendar carries one fact sentence, not two."""
    from ppma.core.ingestor.changeability import mark_unchangeable

    ingestor, _, _ = build(
        {
            "ingest.gate": gate("digest", ["commitment"], "a new tennis block"),
            "ingest.extract": extract(record("commitment", "Tennis with Alex")),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.8)),
        }
    )
    event = message(
        kind="eventkit.event_added",
        app="eventkit",
        payload={"id": "ev-1", "title": "Tennis", "calendar": "Gmail", "ppma": False},
    )
    proposal = await ingestor.ingest(SPACE, event, skip_gate=False, decision_id=DECISION)
    entries = dict(entries_of(proposal))
    again = message(
        kind="eventkit.event_changed",
        app="eventkit",
        payload={"id": "ev-1", "calendar": "Work", "ppma": False},
    )
    mark_unchangeable(entries, [again])
    text = entries["e0001"].claim.text
    assert text.count("PPMA can read it but not change it") == 1
    assert "Work" in text
    assert "Gmail" not in text


async def test_the_gate_names_the_event_its_question_is_about() -> None:
    """A shadow run of the gate question joins the outcome of the event it asked about (#160).

    The event, not this decision: the command that this event goes on to produce is issued by a
    later Commander decision, so the ingest decision's id would never match its command record
    (#1770 F11).
    """
    ingestor, agent, _ = build(
        {
            "ingest.gate": gate("digest", ["episode"], "a logged meal"),
            "ingest.extract": extract(record("episode", "Lunch of 1200 kcal")),
            "ingest.jurisdiction": jurisdiction(observe(0, 0.8)),
        }
    )
    await ingestor.ingest(SPACE, message(), skip_gate=False, decision_id=DECISION)
    (asked,) = [request for request in agent.requests if request.task == "ingest.gate"]
    assert asked.correlation == EVENT
    assert asked.correlation != DECISION, "the decision that settles it does not exist yet"
