"""The deterministic stream rule: a disconnect's entries are recorded, a reconnect retires them
(#603, ``core/ingestor/liveness.py``)."""

from typing import Any

import pytest

from ppma.core.decisions import Delta
from ppma.core.liveness import STREAM_STATUS
from ppma.core.records import outage_key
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


def stream_event(state: str, *, message_id: str = EVENT) -> Any:
    """A trusted ``ppma.app_stream_status`` observation of the notes command stream."""
    return message(
        message_id=message_id,
        kind=STREAM_STATUS,
        app="ppma",
        payload={
            "app": "notes",
            "state": state,
            "reason": "No command stream after the disconnect grace period.",
            "since": at(0).isoformat(),
        },
    )


DISCONNECT_SCRIPT = {
    "ingest.extract": extract(record("fact", "notes command stream disconnected")),
    "ingest.jurisdiction": jurisdiction(observe(0, 0.6)),
}


async def outage(app: str, *entries: str) -> Delta:
    """The stored outage record naming ``entries``."""
    return Delta(
        outage_key(app),
        {"app": app, "event": EVENT2, "since": at(0).isoformat(), "entries": list(entries)},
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
    assert keys(proposal, "streams/outages/") == []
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
