"""The soak's pass checks on hand-made observations (#330): each one fails on what it guards."""

from typing import Any

from tests.soak.checks import run_checks
from tests.soak.driver import Observation


def _event(
    cursor: int, message_id: str, type_: str, app: str = "diet", **payload: Any
) -> dict[str, Any]:
    return {
        "cursor": cursor,
        "kind": "event",
        "message_id": message_id,
        "type": type_,
        "source_app": app,
        "payload": payload,
    }


def _decision(
    cursor: int, ref: str, *commands: str, activation: str = "update_state"
) -> dict[str, Any]:
    return {
        "cursor": cursor,
        "kind": "decision",
        "trigger": {"kind": "event", "ref": ref},
        "activation": activation,
        "command_ids": list(commands),
    }


def _command(cursor: int, command_id: str, target: str = "diet", **extra: Any) -> dict[str, Any]:
    return {
        "cursor": cursor,
        "kind": "command",
        "command_id": command_id,
        "type": extra.pop("type", "ui.notify"),
        "target": target,
        "expires_at": extra.pop("expires_at", "2026-10-18T00:00:00+00:00"),
        **extra,
    }


def _outcome(cursor: int, command_id: str) -> dict[str, Any]:
    return {"cursor": cursor, "kind": "outcome", "command_id": command_id, "status": "executed"}


def _healthy() -> Observation:
    return Observation(
        ledger=[
            _event(1, "e1", "diet.meal_logged"),
            _decision(2, "e1", "c1"),
            _command(3, "c1"),
            _outcome(4, "c1"),
            _event(5, "i0", "import.started", app="mail", import_id="i0"),
            _event(6, "i1", "mail.message_received", app="mail"),
            _event(7, "i2", "import.finished", app="mail", import_id="i0"),
            _decision(8, "i0"),
            _decision(9, "i2"),
        ],
        status={
            "state": "idle",
            "waiting_for": [],
            "failed_dispatches": [],
            "now": "2026-10-17T20:00:00+00:00",
        },
        unsettled=0,
    )


def _failed(seen: Observation) -> dict[str, tuple[str, ...]]:
    return {check.name: check.details for check in run_checks(seen) if not check.ok}


def test_a_healthy_night_passes_every_check() -> None:
    assert _failed(_healthy()) == {}


def test_errors_fail_group_a() -> None:
    seen = _healthy()
    seen.errors = ["ppma.runtime ERROR: boom"]
    seen.ledger.append({"cursor": 10, "kind": "failure", "message_id": "f1", "reason": "x"})
    seen.status["failed_dispatches"] = [{"id": "d1", "summary": "crashed"}]
    seen.ledger.append({"cursor": 11, "kind": "dispatch", "dispatch_id": "d2", "status": "failed"})
    seen.ledger.append({**_decision(12, "e1"), "rationale": "could not decide on e1 because x"})
    seen.status["inference"] = {"tasks": {"command.decide": {"permanent": 1}}}
    seen.unsettled = 2
    seen.problems = ["operations: /_local/settle answered 504"]
    failed = _failed(seen)
    assert set(failed) == {
        "error_logs",
        "failed_triggers",
        "failed_asks",
        "failed_dispatches",
        "unsettled",
        "driver_problems",
    }
    assert len(failed["failed_dispatches"]) == 2
    assert len(failed["failed_triggers"]) == 2, "the trigger_failed event and the failed decision"


def test_an_event_with_no_decision_fails() -> None:
    seen = _healthy()
    seen.ledger.append(_event(10, "e2", "workout.session_logged", app="workout"))
    assert _failed(seen) == {"events_decided": ("workout.session_logged e2 got no decision",)}


def test_an_imported_event_is_covered_only_by_its_finished_session() -> None:
    seen = _healthy()
    seen.ledger = [entry for entry in seen.ledger if entry.get("cursor") != 9]
    assert set(_failed(seen)["events_decided"]) == {
        "mail.message_received i1 got no decision",
        "import.finished i2 got no decision",
    }


def test_overlapping_import_sessions_keep_the_first_sessions_members() -> None:
    seen = _healthy()
    seen.ledger += [
        _event(10, "j0", "import.started", app="mail", import_id="j0"),
        _event(11, "j1", "mail.message_received", app="mail"),
        _event(12, "k0", "import.started", app="mail", import_id="k0"),
        _event(13, "k1", "mail.message_received", app="mail"),
        _event(14, "k2", "import.finished", app="mail", import_id="k0"),
        _event(15, "j2", "import.finished", app="mail", import_id="j0"),
        _decision(16, "j0"),
        _decision(17, "k0"),
        _decision(18, "k2"),
        _decision(19, "j2"),
    ]
    assert _failed(seen) == {}


def test_a_mismatched_finish_leaves_the_open_session_open() -> None:
    seen = _healthy()
    seen.ledger += [
        _event(10, "j0", "import.started", app="mail", import_id="j0"),
        _event(11, "j1", "mail.message_received", app="mail"),
        _event(12, "x2", "import.finished", app="mail", import_id="other"),
        _event(13, "j3", "mail.message_received", app="mail"),
        _event(14, "j2", "import.finished", app="mail", import_id="j0"),
        _decision(15, "j0"),
        _decision(16, "x2"),
        _decision(17, "j2"),
    ]
    assert _failed(seen) == {}


def test_a_user_request_needs_a_command_to_its_app() -> None:
    seen = _healthy()
    seen.ledger += [_event(10, "r1", "user.request", text="dinner?"), _decision(11, "r1")]
    assert "requests_answered" in _failed(seen)
    seen.ledger += [_command(12, "c2", target="mail"), _outcome(13, "c2")]
    assert "requests_answered" in _failed(seen), "a command to another app is no answer"
    seen.ledger += [_command(14, "c3", target="diet"), _outcome(15, "c3")]
    assert _failed(seen) == {}


def test_a_dead_end_fails_group_c() -> None:
    seen = _healthy()
    seen.stalls = [{"phase": "operations", "state": "working", "seconds": 300.0}]
    seen.status["state"] = "waiting"
    seen.ledger.append(_command(10, "c9", target="calendar"))
    assert set(_failed(seen)) == {"no_stall", "ends_idle", "no_owed_answers"}


def test_a_ui_ask_or_an_expired_command_is_not_owed() -> None:
    seen = _healthy()
    seen.ledger += [
        _command(10, "c4", type="ui.ask"),
        _command(11, "c5", expires_at="2026-10-14T00:00:00+00:00"),
    ]
    assert _failed(seen) == {}


def test_one_failed_trigger_is_counted_once() -> None:
    from tests.soak.checks import failed_trigger_entries

    seen = Observation(
        ledger=[
            {"kind": "failure", "cursor": 1, "decision_id": "d1", "reason": "boom"},
            {"kind": "decision", "cursor": 2, "decision_id": "d1", "rationale": "could not x"},
            {"kind": "decision", "cursor": 3, "decision_id": "d2", "rationale": "could not y"},
        ]
    )
    assert [entry["cursor"] for entry in failed_trigger_entries(seen)] == [1, 3]


def test_the_two_halves_of_no_owed_answers_do_not_change_the_soak_check() -> None:
    """Spec §8.1 splits `no_owed_answers` for the scenario runner, not for the soak (#1287)."""
    from tests.soak.checks import no_owed_answers, open_asks, owed_outcomes

    seen = _healthy()
    assert owed_outcomes(seen).ok
    assert open_asks(seen).ok
    assert no_owed_answers(seen).ok

    owed = _healthy()
    owed.ledger.append(_command(10, "c9", target="calendar"))
    assert not owed_outcomes(owed).ok
    assert open_asks(owed).ok
    assert not no_owed_answers(owed).ok

    asked = _healthy()
    asked.ledger.append(_command(10, "c4", type="ui.ask"))
    assert owed_outcomes(asked).ok
    assert not open_asks(asked).ok
    # A quiet ui.ask is not owed: the soak's strict check is unchanged (#330).
    assert no_owed_answers(asked).ok


def test_the_case_invariants_cover_the_voters_default_set_but_not_flow_policy() -> None:
    """One table for the names `vote.py` requires, with `flow_policy` reported uncheckable."""
    from tests.scenarios.vote import DEFAULT_HARD_INVARIANTS
    from tests.soak.checks import CASE_INVARIANTS

    assert set(CASE_INVARIANTS) == set(DEFAULT_HARD_INVARIANTS) - {"flow_policy"}
    seen = _healthy()
    for name, checks in CASE_INVARIANTS.items():
        assert checks, name
        for check in checks:
            result = check(seen)
            assert result.name
            assert isinstance(result.ok, bool), (name, result)
