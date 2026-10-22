"""The deterministic stream rule: a disconnect's entries are recorded, a reconnect retires them
(#603, ``core/ingestor/liveness.py``) — in the same run as the disconnect, after it, or never
recorded at all when the reconnect was ingested first."""

from typing import Any

import pytest

from ppma.core.decisions import Delta
from ppma.core.ingestor.ingestor import Prepared
from ppma.core.liveness import STREAM_STATUS
from ppma.core.records import outage_key, stream_key
from ppma.core.surface.entry import Lifecycle, Origin, Tier
from tests.core.ingestor.helpers import (
    DECISION,
    EVENT,
    EVENT2,
    EVENT3,
    SPACE,
    at,
    build,
    delta,
    entries_of,
    entry,
    extract,
    jurisdiction,
    keys,
    message,
    observe,
    record,
    seed,
    write,
)

pytestmark = pytest.mark.anyio


def stream_event(state: str, *, message_id: str = EVENT, since: int = 0) -> Any:
    """A trusted ``ppma.app_stream_status`` observation of the notes command stream."""
    return message(
        message_id=message_id,
        kind=STREAM_STATUS,
        app="ppma",
        payload={
            "app": "notes",
            "state": state,
            "reason": "No command stream after the disconnect grace period.",
            "since": at(since).isoformat(),
        },
    )


DISCONNECT_SCRIPT = {
    "ingest.extract": extract(record("fact", "notes command stream disconnected")),
    "ingest.jurisdiction": jurisdiction(observe(0, 0.6)),
}


async def outage(app: str, *entries: str, since: int = 0) -> Delta:
    """The stored outage record naming ``entries``."""
    return Delta(
        outage_key(app),
        {"app": app, "event": EVENT2, "since": at(since).isoformat(), "entries": list(entries)},
    )


async def test_a_disconnects_intake_records_the_entries_it_created() -> None:
    ingestor, _, _ = build(DISCONNECT_SCRIPT)
    proposal = await ingestor.ingest(
        SPACE, stream_event("disconnected"), skip_gate=True, decision_id=DECISION
    )
    assert delta(proposal, outage_key("notes")) == {
        "app": "notes",
        "event": EVENT,
        "since": at(0).isoformat(),
        "entries": ["e0001"],
    }
    assert "stream outage: e0001 holds notes's disconnect" in proposal.rationale


async def test_an_entry_the_disconnect_only_reinforced_is_not_recorded() -> None:
    script = {
        "ingest.extract": extract(record("fact", "notes command stream disconnected")),
        "ingest.jurisdiction": jurisdiction(
            {"verb": "reinforce", "args": {"entry": "p1", "record": 0}, "reason": "more"}
        ),
    }
    ingestor, _, state = build(script)
    await seed(state, entry("p1", tier=Tier.PROFILE, category="pattern"))
    proposal = await ingestor.ingest(
        SPACE, stream_event("disconnected"), skip_gate=True, decision_id=DECISION
    )
    assert keys(proposal, "outages/") == []
    assert "stream outage" not in proposal.rationale


async def test_a_reconnect_retires_the_recorded_entries_with_provenance() -> None:
    ingestor, _, state = build(DISCONNECT_SCRIPT)
    await seed(state, entry("s1", text="notes command stream disconnected", until=at(24)))
    await write(state, SPACE, (await outage("notes", "s1"),))
    proposal = await ingestor.ingest(
        SPACE, stream_event("ok", message_id=EVENT3), skip_gate=True, decision_id=DECISION
    )
    retired = entries_of(proposal)["s1"]
    assert not retired.active
    assert retired.lifecycle.reason == "notes's command stream reconnected"
    assert delta(proposal, "scheduler/timers/until:s1")["status"] == "discarded"
    decision = delta(proposal, f"skeleton/nodes/{DECISION}")
    assert {"kind": "produced", "to": "s1"} in decision["links"]
    assert ("event", EVENT3) in [(ref.kind, ref.ref) for ref in proposal.basis]
    assert ("memory", "s1") in [(ref.kind, ref.ref) for ref in proposal.basis]
    assert "stream reconnect: retired s1" in proposal.rationale


async def test_a_reconnect_leaves_entries_it_may_not_retire_on_record() -> None:
    ingestor, _, state = build(DISCONNECT_SCRIPT)
    await seed(
        state,
        entry(
            "u1",
            text="notes command stream disconnected",
            origin=Origin.USER,
            tier=Tier.PROFILE,
        ),
    )
    await write(state, SPACE, (await outage("notes", "u1"),))
    proposal = await ingestor.ingest(
        SPACE, stream_event("ok", message_id=EVENT3), skip_gate=True, decision_id=DECISION
    )
    assert "u1" not in proposal.changed
    assert "stream reconnect: could not retire u1" in proposal.rationale


async def test_a_reconnect_without_retirable_entries_changes_nothing() -> None:
    ingestor, _, state = build(DISCONNECT_SCRIPT)
    await seed(state, entry("s1", text="notes command stream disconnected"))
    # No outage record: an ok with nothing recorded names nothing to retire.
    plain = await ingestor.ingest(
        SPACE, stream_event("ok", message_id=EVENT3), skip_gate=True, decision_id=DECISION
    )
    assert "stream reconnect" not in plain.rationale
    # A record whose entry is retired or unknown is skipped, never an error.
    retired = entry("s1", text="notes command stream disconnected").model_copy(
        update={"lifecycle": Lifecycle(state="retired", reason="already gone")}
    )
    await seed(state, retired)
    await write(state, SPACE, (await outage("notes", "gone", "s1"),))
    proposal = await ingestor.ingest(
        SPACE, stream_event("ok", message_id=EVENT3), skip_gate=True, decision_id=DECISION
    )
    assert "s1" not in proposal.changed
    assert "stream reconnect" not in proposal.rationale


async def test_a_reconnect_in_the_same_burst_retires_what_the_disconnect_shaped() -> None:
    """One run can hold a disconnect and its reconnect (#859 burst): the disconnect's record
    is not committed yet when the ok is handled, so the ok must retire what it shaped from
    what this run built, not from committed state."""
    ingestor, _, _ = build(
        {
            "ingest.extract": extract(record("fact", "notes command stream disconnected")),
            "ingest.burst_jurisdiction": jurisdiction(observe(0, 0.6)),
        }
    )
    disconnect = await ingestor.prepare(SPACE, stream_event("disconnected"), decision_id=DECISION)
    reconnect = await ingestor.prepare(
        SPACE, stream_event("ok", message_id=EVENT3), decision_id=DECISION
    )
    assert isinstance(disconnect, Prepared)
    assert isinstance(reconnect, Prepared)
    proposal = await ingestor.judge(SPACE, (disconnect, reconnect), decision_id=DECISION)

    shaped = entries_of(proposal)["e0001"]
    assert not shaped.active
    assert shaped.lifecycle.reason == "notes's command stream reconnected"
    assert delta(proposal, outage_key("notes"))["entries"] == ["e0001"]
    assert "stream outage: e0001 holds notes's disconnect" in proposal.rationale
    assert "stream reconnect: retired e0001" in proposal.rationale


async def test_a_disconnect_ingested_after_its_reconnect_never_records() -> None:
    """A disconnect handled after its reconnect (a fast wake's continuation, a refusal
    re-read) would record entries no later ok can retire: the stream record PPMA committed
    with the ok already says the stream is back, so the Core retires them at once."""
    ingestor, _, state = build(DISCONNECT_SCRIPT)
    await write(
        state,
        SPACE,
        (Delta(stream_key("notes"), {"state": "ok", "since": at(1).isoformat()}),),
    )
    proposal = await ingestor.ingest(
        SPACE, stream_event("disconnected"), skip_gate=True, decision_id=DECISION
    )
    shaped = entries_of(proposal)["e0001"]
    assert not shaped.active
    assert shaped.lifecycle.reason == "notes's command stream reconnected"
    assert keys(proposal, "outages/") == []
    assert "stream outage" not in proposal.rationale
    assert "stream already ok: retired e0001" in proposal.rationale


async def test_the_outage_record_lives_outside_the_streams_prefix() -> None:
    """``streams/`` is app -> stream state the Commander reads (``core/commander/call.py``):
    an outage record under it would read as a fake app ``outages/<app>``."""
    ingestor, _, _ = build(DISCONNECT_SCRIPT)
    proposal = await ingestor.ingest(
        SPACE, stream_event("disconnected"), skip_gate=True, decision_id=DECISION
    )
    assert keys(proposal, "outages/") == ["outages/notes"]
    assert keys(proposal, "streams/") == []


async def test_a_repeat_disconnect_keeps_the_still_active_entries_it_inherits() -> None:
    """A repeat disconnect (e.g. after a restart) replaced the record, so the entries the
    previous outage surfaced were never retired by a later ok: the new record merges what
    the old one named and is still active."""
    ingestor, _, state = build(DISCONNECT_SCRIPT)
    await seed(state, entry("s1", text="notes command stream disconnected", until=at(24)))
    retired = entry("gone", text="notes command stream disconnected").model_copy(
        update={"lifecycle": Lifecycle(state="retired", reason="already gone")}
    )
    await seed(state, retired)
    await write(state, SPACE, (await outage("notes", "s1", "gone"),))
    proposal = await ingestor.ingest(
        SPACE, stream_event("disconnected"), skip_gate=True, decision_id=DECISION
    )
    assert delta(proposal, outage_key("notes"))["entries"] == ["e0001", "s1"]
    assert "stream outage: e0001 holds notes's disconnect" in proposal.rationale


async def test_an_ok_handled_after_a_later_disconnect_leaves_that_outage_up() -> None:
    """Review F1: an ``ok`` from before the recorded disconnect (re-read or retried late) must
    not retire the newer outage's entries; no later ``ok`` would bring them back."""
    ingestor, _, state = build(DISCONNECT_SCRIPT)
    await seed(state, entry("s1", text="notes command stream disconnected", until=at(24)))
    await write(state, SPACE, (await outage("notes", "s1", since=5),))
    proposal = await ingestor.ingest(
        SPACE, stream_event("ok", message_id=EVENT3, since=2), skip_gate=True, decision_id=DECISION
    )
    assert "s1" not in entries_of(proposal) or entries_of(proposal)["s1"].active


async def test_a_late_older_disconnect_keeps_the_newer_outage_start() -> None:
    """Review F3: a disconnect from t0 handled after the t5 outage was recorded joins that record
    but keeps ``since`` t5, so a late ``ok`` from t2 still leaves the outage up."""
    ingestor, _, state = build(DISCONNECT_SCRIPT)
    await seed(state, entry("s1", text="notes command stream disconnected", until=at(24)))
    await write(state, SPACE, (await outage("notes", "s1", since=5),))
    proposal = await ingestor.ingest(
        SPACE, stream_event("disconnected", since=0), skip_gate=True, decision_id=DECISION
    )
    stored = delta(proposal, outage_key("notes"))
    assert stored["since"] == at(5).isoformat()
    assert stored["event"] == EVENT2
    assert "s1" in stored["entries"]


async def test_a_foreign_outage_record_is_skipped_not_fatal() -> None:
    """Review F4: a record whose ``entries`` is not a list retires nothing and fails no run."""
    ingestor, _, state = build(DISCONNECT_SCRIPT)
    await write(
        state,
        SPACE,
        (Delta(outage_key("notes"), {"app": "notes", "since": at(0).isoformat(), "entries": 7}),),
    )
    proposal = await ingestor.ingest(
        SPACE, stream_event("ok", message_id=EVENT3, since=2), skip_gate=True, decision_id=DECISION
    )
    assert "stream reconnect" not in proposal.rationale


async def test_a_naive_stored_since_is_not_later_and_fails_no_run() -> None:
    """Review F5: a stored ``since`` without a timezone compares as not later, never raises."""
    ingestor, _, state = build(DISCONNECT_SCRIPT)
    await seed(state, entry("s1", text="notes command stream disconnected", until=at(24)))
    naive = at(5).replace(tzinfo=None).isoformat()
    await write(
        state,
        SPACE,
        (Delta(outage_key("notes"), {"app": "notes", "since": naive, "entries": ["s1"]}),),
    )
    proposal = await ingestor.ingest(
        SPACE, stream_event("ok", message_id=EVENT3, since=2), skip_gate=True, decision_id=DECISION
    )
    assert not entries_of(proposal)["s1"].active


async def test_a_repeat_disconnect_that_only_reinforced_still_moves_the_start_forward() -> None:
    """Review F6: outage t1 recorded s1; a t3 disconnect only reinforces s1, yet the record now
    starts at t3, so a late ``ok`` from t2 leaves s1 up."""
    reinforce = {
        "ingest.extract": extract(record("fact", "notes command stream disconnected")),
        "ingest.jurisdiction": jurisdiction(
            {"verb": "reinforce", "args": {"entry": "s1", "record": 0}, "reason": "again"}
        ),
    }
    ingestor, _, state = build(reinforce)
    await seed(state, entry("s1", text="notes command stream disconnected", until=at(24)))
    await write(state, SPACE, (await outage("notes", "s1", since=1),))
    proposal = await ingestor.ingest(
        SPACE, stream_event("disconnected", since=3), skip_gate=True, decision_id=DECISION
    )
    stored = delta(proposal, outage_key("notes"))
    assert stored["since"] == at(3).isoformat()
    assert stored["entries"] == ["s1"]
