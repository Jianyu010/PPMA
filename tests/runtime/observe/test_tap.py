"""Unit tests for ``ppma.runtime.observe.tap`` — rendering and cursor guarantees (PPMA#54)."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from ppma.core.observations import LedgerObserved, StateChangeObserved, StateObserved
from ppma.runtime.observe.tap import CursorPool, LedgerTap
from ppma.storage.ports.read import LedgerEntry
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid

_AT = datetime(2026, 10, 13, 6, 0, 0, tzinfo=UTC)
_SPACE = "demo"


def _entry(message: Message, seq: int = 1) -> LedgerEntry:
    return LedgerEntry(space=message.space, seq=seq, message=message, recorded_at=_AT)


def _command(decision_id: str) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.COMMAND,
        type="ui.notify",
        space=_SPACE,
        source=Source(app="ppma", app_version="0.0.0"),
        target="notes",
        occurred_at=_AT,
        expires_at=_AT + timedelta(hours=1),
        payload={"title": "t", "body": "b"},
        confidence=0.5,
        rationale="why",
        decision_id=decision_id,
    )


def _event(type_: str, *, app: str = "notes", payload: dict[str, object] | None = None) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type=type_,
        space=_SPACE,
        source=Source(app=app, app_version="1.0.0"),
        occurred_at=_AT,
        payload=payload or {},
    )


def _state(space: str, decision_id: str | None, *changes: tuple[str, Any]) -> StateObserved:
    return StateObserved(
        space=space,
        version=1,
        decision_id=decision_id,
        changes=tuple(
            StateChangeObserved(key=key, value=value, updated_at=_AT) for key, value in changes
        ),
    )


def test_event_entry_renders_message_fields() -> None:
    tap = LedgerTap(CursorPool())
    message = _event("notes.page_saved", payload={"page": 3})
    tap.observe(LedgerObserved(entry=_entry(message)))
    _, page = tap.snapshot(_SPACE, after=0, limit=10)
    assert page[0]["kind"] == "event"
    assert page[0]["message_id"] == message.id
    assert page[0]["source_app"] == "notes"
    assert page[0]["payload"] == {"page": 3}


def test_outcome_resolves_its_command_type_and_result() -> None:
    tap = LedgerTap(CursorPool())
    command = _command(new_ulid())
    tap.observe(LedgerObserved(entry=_entry(command)))
    outcome = _event(
        "command.outcome",
        payload={"status": "executed", "path": "auto", "result": {"ok": True}},
    )
    outcome = outcome.model_copy(update={"causation_id": command.id})
    tap.observe(LedgerObserved(entry=_entry(outcome, seq=2)))

    _, page = tap.snapshot(_SPACE, after=0, limit=10)
    rendered = next(entry for entry in page if entry["kind"] == "outcome")
    assert rendered["command_id"] == command.id
    assert rendered["command_type"] == "ui.notify"
    assert rendered["status"] == "executed"
    assert rendered["path"] == "auto"
    assert rendered["result"] == {"ok": True}


def test_outcome_with_unknown_command_type_is_null_not_invented() -> None:
    tap = LedgerTap(CursorPool())
    outcome = _event("command.outcome", payload={"status": "expired", "path": "asked"}).model_copy(
        update={"causation_id": "missing"}
    )
    tap.observe(LedgerObserved(entry=_entry(outcome)))
    _, page = tap.snapshot(_SPACE, after=0, limit=10)
    assert page[0]["command_type"] is None
    assert page[0]["path"] == "asked"


def test_decision_and_command_link_by_ids() -> None:
    tap = LedgerTap(CursorPool())
    decision_id = new_ulid()
    command = _command(decision_id)
    tap.observe(
        replace(
            _state(
                _SPACE,
                decision_id,
                (
                    f"decisions/{decision_id}",
                    {
                        "kind": "issue_command",
                        "rationale": "because",
                        "basis": [{"kind": "event", "ref": "m1", "note": None}],
                        "trigger": "m1",
                    },
                ),
            ),
            command_ids=(command.id,),
        )
    )
    tap.observe(LedgerObserved(entry=_entry(command)))

    _, page = tap.snapshot(_SPACE, after=0, limit=10)
    decision = next(entry for entry in page if entry["kind"] == "decision")
    assert decision["activation"] == "issue_command"
    assert decision["trigger"] == {"kind": "event", "ref": "m1"}
    assert decision["command_ids"] == [command.id]
    rendered_command = next(entry for entry in page if entry["kind"] == "command")
    assert rendered_command["confidence"] == 0.5
    assert rendered_command["decision_id"] == decision_id


def test_memory_entries_track_added_updated_retired() -> None:
    tap = LedgerTap(CursorPool())
    key = "memory/about_me/statements/s1"
    value = {"text": "prefers mornings", "origin": "user", "confidence": 1.0, "editable": True}
    tap.observe(_state(_SPACE, None, (key, value)))
    tap.observe(_state(_SPACE, None, (key, {**value, "text": "prefers early mornings"})))
    tap.observe(_state(_SPACE, None, (key, None)))

    _, page = tap.snapshot(_SPACE, after=0, limit=10)
    memory = [entry for entry in page if entry["kind"] == "memory"]
    assert [entry["op"] for entry in memory] == ["added", "updated", "retired"]
    assert memory[1]["text"] == "prefers early mornings"
    assert memory[2]["text"] == "prefers early mornings"  # retired entry keeps the last known text


def test_dispatch_entry_renders_summary_when_present() -> None:
    tap = LedgerTap(CursorPool())
    tap.observe(
        _state(
            _SPACE,
            "d-start",
            (
                "dispatches/disp1",
                {
                    "title": "Draft invites",
                    "status": "completed",
                    "decision_id": "d-start",
                    "summary": "done",
                },
            ),
        )
    )
    _, page = tap.snapshot(_SPACE, after=0, limit=10)
    assert page[0]["kind"] == "dispatch"
    assert page[0]["dispatch_id"] == "disp1"
    assert page[0]["summary"] == "done"


def test_cursors_are_monotonic_and_polling_does_not_duplicate() -> None:
    tap = LedgerTap(CursorPool())
    for index in range(3):
        tap.observe(LedgerObserved(entry=_entry(_event(f"notes.e{index}"), seq=index + 1)))

    head, first = tap.snapshot(_SPACE, after=0, limit=1)
    assert head == 3
    assert [entry["cursor"] for entry in first] == [1]
    _, second = tap.snapshot(_SPACE, after=first[-1]["cursor"], limit=10)
    assert [entry["cursor"] for entry in second] == [2, 3]
    _, again = tap.snapshot(_SPACE, after=0, limit=10)
    assert [entry["cursor"] for entry in again] == [1, 2, 3]


def test_spaces_are_isolated() -> None:
    tap = LedgerTap(CursorPool())
    tap.observe(LedgerObserved(entry=_entry(_event("notes.a"))))
    other = _event("mail.b", app="mail").model_copy(update={"space": "elsewhere"})
    tap.observe(LedgerObserved(entry=_entry(other)))

    _, demo = tap.snapshot(_SPACE, after=0, limit=10)
    _, elsewhere = tap.snapshot("elsewhere", after=0, limit=10)
    assert [entry["source_app"] for entry in demo] == ["notes"]
    assert [entry["source_app"] for entry in elsewhere] == ["mail"]


def test_snapshot_cannot_mutate_diagnostic_history() -> None:
    tap = LedgerTap(CursorPool())
    tap.observe(LedgerObserved(entry=_entry(_event("notes.a", payload={"nested": {"x": 1}}))))
    _, first = tap.snapshot(_SPACE, after=0, limit=10)
    first[0]["payload"]["nested"]["x"] = 2
    _, again = tap.snapshot(_SPACE, after=0, limit=10)
    assert again[0]["payload"]["nested"]["x"] == 1


def test_decision_links_are_complete_before_command_observation() -> None:
    from dataclasses import replace

    tap = LedgerTap(CursorPool())
    command = _command(new_ulid())
    observation = _state(
        _SPACE,
        command.decision_id,
        (f"decisions/{command.decision_id}", {"kind": "issue_command", "trigger": "m1"}),
    )
    observation = replace(observation, command_ids=(command.id,))
    tap.observe(observation)
    _, first = tap.snapshot(_SPACE, after=0, limit=10)
    assert first[0]["command_ids"] == [command.id]
    tap.observe(LedgerObserved(entry=_entry(command)))
    _, again = tap.snapshot(_SPACE, after=0, limit=10)
    assert again[0] == first[0]


def test_retirement_links_the_retiring_decision() -> None:
    tap = LedgerTap(CursorPool())
    key = "memory/about_me/statements/s1"
    value = {"text": "old belief", "origin": "inferred", "confidence": 0.7}
    tap.observe(_state(_SPACE, "creator", (key, value)))
    tap.observe(_state(_SPACE, "retirer", (key, None)))
    _, page = tap.snapshot(_SPACE, after=0, limit=10)
    assert page[-1]["decision_id"] == "retirer"
    assert page[-1]["text"] == "old belief"


def test_timer_entries_describe_only_committed_intents() -> None:
    tap = LedgerTap(CursorPool())
    due = (_AT + timedelta(hours=1)).isoformat()
    tap.observe(
        _state(
            _SPACE,
            "d1",
            (
                "scheduler/timers/t1",
                {
                    "timer_id": "t1",
                    "due_at": due,
                    "status": "pending",
                    "payload": {"kind": "surface_crossing", "hub_id": "h1"},
                },
            ),
        )
    )
    _, page = tap.snapshot(_SPACE, after=0, limit=10)
    assert len(page) == 1
    assert page[0]["kind"] == "timer"
    assert page[0]["due_at"] == due
    assert page[0]["name"] == "surface_crossing"
    assert page[0]["decision_id"] == "d1"
    tap.observe(
        _state(
            _SPACE,
            "d2",
            (
                "scheduler/timers/t1",
                {
                    "timer_id": "t1",
                    "due_at": due,
                    "status": "completed",
                    "payload": {},
                },
            ),
        )
    )
    _, page = tap.snapshot(_SPACE, after=0, limit=10)
    assert page[-1]["status"] == "completed"


def test_decision_trigger_kinds_name_their_source() -> None:
    tap = LedgerTap(CursorPool())
    refs = {
        "surface:7": "surface",
        "timer:expiry:c1": "timer",
        "dispatch:d1": "dispatch",
        "m1": "event",
    }
    for ref in refs:
        decision_id = new_ulid()
        tap.observe(
            _state(
                _SPACE,
                decision_id,
                (
                    f"decisions/{decision_id}",
                    {"kind": "noop", "rationale": "r", "basis": [], "trigger": ref},
                ),
            )
        )
    _, page = tap.snapshot(_SPACE, after=0, limit=10)
    assert {entry["trigger"]["ref"]: entry["trigger"]["kind"] for entry in page} == refs


def test_surface_entries_render_as_about_me_memory_and_plans_as_plans() -> None:
    tap = LedgerTap(CursorPool())
    key = "surface/entries/e1"
    entry = {
        "entry_id": "e1",
        "category": "episode",
        "claim": {"text": "Lunch 1200 kcal", "data": {}},
        "origin": "app",
        "confidence": 1.0,
        "tier": "situation",
        "lifecycle": {"state": "active"},
        "evidence": [{"event_id": "ev1", "at": _AT.isoformat(), "summary": "secret replica"}],
    }
    tap.observe(_state(_SPACE, "d1", (key, entry)))
    tap.observe(_state(_SPACE, "d2", (key, {**entry, "confidence": 0.9})))
    tap.observe(
        _state(_SPACE, "d3", (key, {**entry, "lifecycle": {"state": "retired", "reason": "done"}}))
    )
    tap.observe(
        _state(
            _SPACE,
            "d4",
            ("surface/plans/p1", {"version": 2, "status": "active", "steps": [{}, {}]}),
        )
    )

    _, page = tap.snapshot(_SPACE, after=0, limit=10)
    memory = [item for item in page if item["kind"] == "memory"]
    assert [item["op"] for item in memory] == ["added", "updated", "retired"]
    assert memory[0]["view"] == "about_me"
    assert memory[0]["statement_id"] == "e1"
    assert memory[0]["text"] == "Lunch 1200 kcal"
    assert memory[0]["origin"] == "app"
    assert memory[1]["confidence"] == 0.9
    assert "secret replica" not in str(page)
    plan = next(item for item in page if item["kind"] == "plan")
    assert plan == {
        "at": plan["at"],
        "kind": "plan",
        "plan_id": "p1",
        "version": 2,
        "status": "active",
        "steps": 2,
        "ends": None,
        "decision_id": "d4",
        "cursor": plan["cursor"],
    }


def test_a_failure_run_repeat_shows_its_count() -> None:
    """#955: a repeat of a run of identical failures carries ``repeats`` and ``since``."""
    tap = LedgerTap(CursorPool())
    first = _event("ppma.trigger_failed", app="ppma", payload={"trigger": "a", "reason": "r"})
    repeat = _event(
        "ppma.trigger_failed",
        app="ppma",
        payload={"trigger": "b", "reason": "r", "repeats": 10, "since": _AT.isoformat()},
    )
    tap.observe(LedgerObserved(entry=_entry(first)))
    tap.observe(LedgerObserved(entry=_entry(repeat, seq=2)))
    _, page = tap.snapshot(_SPACE, after=0, limit=10)
    assert [entry["kind"] for entry in page] == ["failure", "failure"]
    assert "repeats" not in page[0]
    assert (page[1]["repeats"], page[1]["since"]) == (10, _AT.isoformat())
