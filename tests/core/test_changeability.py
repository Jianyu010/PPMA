"""#1123: the newest changeability report per item, kept when the event is recorded."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from ppma.core import changeability
from ppma.core.commit import Committer
from ppma.core.ingestor.changeability import apply_newest
from ppma.core.records import SYSTEM_SPACE
from ppma.core.surface.entry import Claim, Entry, Origin, Tier, Times
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 10, 22, 6, 16, tzinfo=UTC)
SPACE = "space1"


def _report(writable: bool, minutes: int, *, item: str = "ev-1", app: str = "eventkit") -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type="eventkit.event_changed",
        space=SPACE,
        source=Source(app=app, app_version="0.1.0"),
        occurred_at=NOW + timedelta(minutes=minutes),
        payload={"id": item, "calendar": "Gmail", "ppma": False, "writable": writable},
    )


def _built() -> tuple[Committer, InMemoryStateStore]:
    ledger = InMemoryEventLedger(clock=lambda: NOW)
    state = InMemoryStateStore(clock=lambda: NOW)
    return Committer(ledger, state, clock=lambda: NOW), state


async def _stored(state: InMemoryStateStore, item: str = "ev-1") -> changeability.Report | None:
    record = await state.get(SYSTEM_SPACE, changeability.record_key(SPACE, "eventkit", item))
    return changeability.parse(record.value) if record is not None else None


def _entry(entry_id: str, data: dict[str, Any], *, source_app: str | None = "eventkit") -> Entry:
    return Entry(
        entry_id=entry_id,
        category="commitment",
        claim=Claim(text="Tennis with Alex.", data=data),
        origin=Origin.APP,
        source_app=source_app,
        confidence=1.0,
        tier=Tier.SITUATION,
        times=Times(first_seen=NOW, last_seen=NOW, last_changed=NOW),
    )


async def test_an_older_report_recorded_at_the_same_time_never_replaces_the_newer() -> None:
    """Review F4: the check-then-write is serialised, whichever commit runs first."""
    for order in ((1, 0), (0, 1)):
        committer, state = _built()
        reports = [_report(minutes == 1, minutes) for minutes in order]
        await asyncio.gather(*(committer.record_inbound(report) for report in reports))
        stored = await _stored(state)
        assert stored is not None
        assert stored.writable is True


async def test_a_failed_record_write_never_fails_ingress_and_a_retry_repairs_it() -> None:
    """Review F5: the event is on the ledger already; a retry of the same id writes the record."""
    committer, state = _built()
    report = _report(True, 1)
    real = committer.commit_system

    async def broken(*args: Any, **kwargs: Any) -> Any:
        if any(delta.key.startswith(changeability.PREFIX) for delta in (args[0] if args else ())):
            raise RuntimeError("state store down")
        return await real(*args, **kwargs)

    committer.commit_system = broken  # type: ignore[method-assign]  # inject one failure
    first = await committer.record_inbound(report)
    assert not first.duplicate
    assert await _stored(state) is None

    committer.commit_system = real  # type: ignore[method-assign]  # the store is back
    again = await committer.record_inbound(report)
    assert again.duplicate
    stored = await _stored(state)
    assert stored is not None
    assert stored.writable is True


async def test_item_ids_differing_only_in_case_share_one_record() -> None:
    """Review F7: keys are case-folded, as entries match ids."""
    committer, state = _built()
    await committer.record_inbound(_report(False, 0, item="EV-1"))
    await committer.record_inbound(_report(True, 1, item="ev-1"))
    stored = await _stored(state, "Ev-1")
    assert stored is not None
    assert stored.writable is True
    assert len(await state.list(SYSTEM_SPACE, prefix=changeability.space_prefix(SPACE))) == 1


def test_the_newest_of_several_matching_reports_wins_on_an_entry() -> None:
    """Review F7: an entry naming two reported items reads as the newest report."""
    older = changeability.report_of(_report(False, 0, item="ev-1"))
    newest = changeability.report_of(_report(True, 1, item="work-1"))
    assert older is not None
    assert newest is not None
    entries = {"e1": _entry("e1", {"id": "ev-1", "work": "WORK-1", "changeable": False})}
    apply_newest(entries, [newest, older])
    assert entries["e1"].claim.data.get("changeable") is not False


def test_another_apps_report_of_the_same_id_leaves_the_entry_alone() -> None:
    """Review F8: an entry an app shaped matches only that app's reports."""
    other = changeability.report_of(_report(False, 1, item="ev-1", app="tasks"))
    assert other is not None
    entries = {"e1": _entry("e1", {"id": "ev-1"})}
    assert apply_newest(entries, [other]) == ()
    assert "changeable" not in entries["e1"].claim.data


def test_an_item_id_with_a_slash_stays_inside_its_own_key() -> None:
    """Review F8: every key part is quoted."""
    key = changeability.record_key(SPACE, "eventkit", "a/b")
    assert key == f"{changeability.space_prefix(SPACE)}eventkit/a%2Fb"


async def test_a_resent_duplicate_with_another_payload_never_replaces_the_record() -> None:
    """Review F10: the ledger's copy is what is noted, not a refused re-sent payload."""
    committer, state = _built()
    first = _report(True, 1)
    await committer.record_inbound(first)
    resent = first.model_copy(
        update={
            "payload": {**first.payload, "writable": False},
            "occurred_at": NOW + timedelta(minutes=5),
        }
    )
    assert (await committer.record_inbound(resent)).duplicate
    stored = await _stored(state)
    assert stored is not None
    assert stored.writable is True


def test_an_older_read_only_event_still_names_its_item_on_its_new_entry() -> None:
    """Review F9: a newer writable report skips the read-only fact, never the item id."""
    from ppma.core.ingestor.changeability import mark_unchangeable
    from ppma.core.surface.entry import Evidence

    older = _report(False, 0)
    newest = changeability.report_of(_report(True, 1))
    assert newest is not None
    shaped = _entry("e1", {}).model_copy(
        update={"evidence": (Evidence(event_id=older.id, at=NOW, summary="tennis"),)}
    )
    entries = {"e1": shaped}
    key = (newest.app, changeability.item_key(newest.item_id))
    assert mark_unchangeable(entries, [older], before=frozenset(), newest={key: newest}) == ()
    assert entries["e1"].claim.data == {"id": "ev-1"}
    assert "not change it" not in entries["e1"].claim.text


def test_on_a_timestamp_tie_intake_follows_the_recorded_report() -> None:
    """Review F13: the store keeps the later-recorded of two equal-time reports; so does intake."""
    from ppma.core.ingestor.changeability import mark_unchangeable

    first = _report(False, 0)
    tied = changeability.report_of(_report(True, 0))
    assert tied is not None
    entries = {"e1": _entry("e1", {"id": "ev-1", "changeable": False})}
    key = (tied.app, changeability.item_key(tied.item_id))
    mark_unchangeable(entries, [first], before=frozenset(entries), newest={key: tied})
    assert entries["e1"].claim.data.get("changeable") is not False


def test_a_container_name_with_a_dot_loses_its_clause_when_cleared_or_restamped() -> None:
    """Review F17: an email-address calendar, as in the #1123 showcase."""
    read_only = changeability.report_of(_report(False, 0))
    switched_on = changeability.report_of(_report(True, 2))
    assert read_only is not None
    assert switched_on is not None
    on_mail = replace(read_only, container="jianyu@example.com")
    entries = {"e1": _entry("e1", {"id": "ev-1"})}
    apply_newest(entries, [on_mail])
    assert entries["e1"].claim.text == (
        "Tennis with Alex. In your jianyu@example.com calendar; PPMA can read it but not change it."
    )

    apply_newest(entries, [replace(on_mail, container="Work", at=NOW + timedelta(minutes=1))])
    assert entries["e1"].claim.text == (
        "Tennis with Alex. In your Work calendar; PPMA can read it but not change it."
    )

    entries = {"e1": _entry("e1", {"id": "ev-1"})}
    apply_newest(entries, [on_mail])
    apply_newest(entries, [switched_on])
    assert entries["e1"].claim.text == "Tennis with Alex."
