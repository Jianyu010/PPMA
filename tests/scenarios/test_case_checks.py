"""Spec §8.1's per-attempt verdicts from a real attempt directory (#1287): what it decides, what
it refuses to decide, and that an unrecorded signal is never a pass."""

import json
from pathlib import Path
from typing import Any

import pytest

from tests.scenarios import invariants
from tests.scenarios.case_checks import Verdicts, assess
from tests.scenarios.vote import DEFAULT_HARD_INVARIANTS

NOW = "2026-10-17T20:00:00+00:00"
HEALTHY_LOG = "app started\nunsettled: 0\n"


def _event(cursor: int, message_id: str, type_: str, app: str = "diet") -> dict[str, Any]:
    return {
        "cursor": cursor,
        "kind": "event",
        "message_id": message_id,
        "type": type_,
        "source_app": app,
        "payload": {},
    }


def _decision(cursor: int, ref: str, *commands: str) -> dict[str, Any]:
    return {
        "cursor": cursor,
        "kind": "decision",
        "trigger": {"kind": "event", "ref": ref},
        "activation": "update_state",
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


def _ledger() -> list[dict[str, Any]]:
    return [
        _event(1, "e1", "diet.meal_logged"),
        _decision(2, "e1", "c1"),
        _command(3, "c1"),
        _outcome(4, "c1"),
    ]


CAP = {"max_calls": 10, "sent": 3, "refused": 0}


def _status(**extra: Any) -> dict[str, Any]:
    return {
        "state": "idle",
        "waiting_for": [],
        "failed_dispatches": [],
        "now": NOW,
        "inference": {"cap": dict(CAP)},
        **extra,
    }


def _attempt(
    tmp_path: Path,
    *,
    ledger: list[dict[str, Any]] | None = None,
    feed: list[dict[str, Any]] | None = None,
    log: str = HEALTHY_LOG,
    policy: dict[str, Any] | None = None,
    **status: Any,
) -> Path:
    (tmp_path / "ledger.json").write_text(
        json.dumps({"entries": _ledger() if ledger is None else ledger}), encoding="utf-8"
    )
    (tmp_path / "status.json").write_text(json.dumps(_status(**status)), encoding="utf-8")
    (tmp_path / "feed.json").write_text(json.dumps([] if feed is None else feed), encoding="utf-8")
    (tmp_path / "log.txt").write_text(log, encoding="utf-8")
    if policy is not None:
        (tmp_path / "flow.json").write_text(json.dumps(policy), encoding="utf-8")
    return tmp_path


POLICY = {
    "space": "family",
    "clearances": [{"label": "financial", "target": "ledger_app", "level": "limited"}],
    "labels": ["health", "financial", "personal"],
    "pending": [],
}
HOLDS: dict[str, Any] = {
    "total": 1,
    "ask": 0,
    "deny": 0,
    "limited": 1,
    "pairs": [
        {"label": "financial", "target": "ledger_app", "ask": 0, "deny": 0, "limited": 1},
    ],
}


def test_a_recorded_log_decides_nine_names_and_leaves_only_the_flow_table(tmp_path: Path) -> None:
    verdicts = assess(_attempt(tmp_path))
    assert verdicts.unverified == ("flow_policy",), "no attempt artifact carries the flow table"
    assert sorted(verdicts.decided) == [
        "ends_idle",
        "no_errors",
        "no_failed_dispatches",
        "no_failed_triggers",
        "no_open_asks",
        "no_owed_outcomes",
        "requests_answered",
        "settles",
        "within_cap",
    ]
    assert all(verdicts.decided.values()), verdicts.decided
    assert not verdicts.verified(), "an unverified name is not a green attempt"


def test_a_recorded_flow_policy_decides_the_flow_table(tmp_path: Path) -> None:
    verdicts = assess(_attempt(tmp_path, policy=POLICY, flow={"holds": HOLDS}))
    assert verdicts.unverified == ()
    assert verdicts.decided["flow_policy"] is True
    assert verdicts.verified()


def test_a_hold_off_the_published_level_fails_flow_policy(tmp_path: Path) -> None:
    """The server held at ``deny`` a pair its own policy pins ``limited``: not green."""
    rows = [{**HOLDS["pairs"][0], "limited": 0, "deny": 1}]
    holds = {**HOLDS, "limited": 0, "deny": 1, "pairs": rows}
    verdicts = assess(_attempt(tmp_path, policy=POLICY, flow={"holds": holds}))
    assert verdicts.decided["flow_policy"] is False
    assert "flow_policy" not in verdicts.unverified, "the evidence decides it, and it fails"


def test_a_policy_without_the_hold_tally_is_still_unverified(tmp_path: Path) -> None:
    """``flow.json`` alone is half the two artifacts ``flow_policy`` needs (#1287)."""
    verdicts = assess(_attempt(tmp_path, policy=POLICY))
    assert verdicts.unverified == ("flow_policy",)
    assert "flow_policy" not in verdicts.decided


def test_a_partial_hold_tally_is_unverified_not_green(tmp_path: Path) -> None:
    """An empty or half-written tally must not read as "nothing was held" (#1287 F2)."""
    for holds in ({}, {"total": 1}, {"total": 1, "pairs": []}):
        verdicts = assess(_attempt(tmp_path, policy=POLICY, flow={"holds": holds}))
        assert verdicts.unverified == ("flow_policy",), holds
        assert "flow_policy" not in verdicts.decided


def test_a_log_without_the_settle_count_decides_neither_errors_nor_settles(
    tmp_path: Path,
) -> None:
    verdicts = assess(_attempt(tmp_path, log="app started\n"))
    assert verdicts.unverified == ("flow_policy", "no_errors", "settles")
    assert verdicts.decided["ends_idle"] is True


def test_an_unreadable_settle_count_is_not_read_as_zero(tmp_path: Path) -> None:
    verdicts = assess(_attempt(tmp_path, log="unsettled: not-a-number\n"))
    assert "settles" in verdicts.unverified


def test_a_settle_that_gave_up_fails_settles(tmp_path: Path) -> None:
    verdicts = assess(_attempt(tmp_path, log="unsettled: 1\n"))
    assert verdicts.decided["settles"] is False
    assert not verdicts.verified()


def test_an_error_line_fails_no_errors(tmp_path: Path) -> None:
    verdicts = assess(_attempt(tmp_path, log="error: ppma.runtime ERROR: boom\nunsettled: 0\n"))
    assert verdicts.decided["no_errors"] is False


def test_an_owed_command_fails_no_owed_outcomes(tmp_path: Path) -> None:
    ledger = [*_ledger(), _command(10, "c9", target="calendar")]
    verdicts = assess(_attempt(tmp_path, ledger=ledger))
    assert verdicts.decided["no_owed_outcomes"] is False
    assert verdicts.decided["no_open_asks"] is True


def test_a_quiet_ask_is_not_owed_but_is_still_open(tmp_path: Path) -> None:
    ledger = [*_ledger(), _command(10, "c4", type="ui.ask")]
    verdicts = assess(_attempt(tmp_path, ledger=ledger))
    assert verdicts.decided["no_owed_outcomes"] is True
    assert verdicts.decided["no_open_asks"] is False


def test_a_take_that_did_not_end_idle_fails_ends_idle(tmp_path: Path) -> None:
    verdicts = assess(_attempt(tmp_path, state="waiting"))
    assert verdicts.decided["ends_idle"] is False


def test_a_refused_call_fails_within_cap(tmp_path: Path) -> None:
    verdicts = assess(
        _attempt(tmp_path, inference={"cap": {"max_calls": 3, "sent": 3, "refused": 1}})
    )
    assert verdicts.decided["within_cap"] is False


def test_a_request_with_no_command_fails_requests_answered(tmp_path: Path) -> None:
    ledger = [*_ledger(), _event(10, "r1", "user.request"), _decision(11, "r1")]
    verdicts = assess(_attempt(tmp_path, ledger=ledger))
    assert verdicts.decided["requests_answered"] is False


def test_a_converse_reply_is_pinned_to_the_original_request_and_decision(tmp_path: Path) -> None:
    entries = [
        *_ledger(),
        _event(10, "r1", "user.request"),
        {**_decision(11, "r1"), "decision_id": "d1"},
    ]
    answer = {
        "kind": "answer",
        "status": "delivered",
        "app": "diet",
        "request_id": "r1",
        "decision_id": "d1",
        "body": "Tell me what you mean.",
    }
    assert assess(_attempt(tmp_path, ledger=entries, feed=[answer])).decided["requests_answered"]
    for edit in ({"request_id": "r2"}, {"decision_id": "other"}, {"status": "pending"}):
        assert not assess(_attempt(tmp_path, ledger=entries, feed=[{**answer, **edit}])).decided[
            "requests_answered"
        ]


def test_a_status_without_the_cap_block_leaves_within_cap_unverified(tmp_path: Path) -> None:
    """A partial artifact never wrote its counters; that is not "refused nothing"."""
    verdicts = assess(_attempt(tmp_path, inference={}))
    assert "within_cap" in verdicts.unverified
    assert "within_cap" not in verdicts.decided


def test_a_partial_status_leaves_the_fields_it_never_wrote_unverified(tmp_path: Path) -> None:
    """A dispatch list or a state that was never written is not "nothing failed" and "idle"."""
    verdicts = assess(_attempt(tmp_path, failed_dispatches=None, state=None))
    assert {"ends_idle", "no_failed_dispatches"} <= set(verdicts.unverified)
    assert "no_failed_dispatches" not in verdicts.decided


def test_a_settle_marker_before_the_last_line_is_not_a_complete_log(tmp_path: Path) -> None:
    """A marker further up belongs to an earlier run appended into the same file."""
    verdicts = assess(_attempt(tmp_path, log="unsettled: 0\nerror: happened later\n"))
    assert {"no_errors", "settles"} <= set(verdicts.unverified)


def test_verified_needs_the_whole_required_set_decided_and_held() -> None:
    """A verdicts value that never ran through `assess` has no unverified list to trust."""
    assert not Verdicts().verified()
    assert not Verdicts(decided=dict.fromkeys(["ends_idle"], True)).verified()
    everything = dict.fromkeys(DEFAULT_HARD_INVARIANTS, True)
    assert Verdicts(decided=everything).verified()
    assert not Verdicts(decided={**everything, "settles": False}).verified()


def test_missing_evidence_is_refused_rather_than_passed(tmp_path: Path) -> None:
    with pytest.raises(invariants.MissingEvidence):
        assess(tmp_path)


def test_the_verdicts_are_the_voter_s_names(tmp_path: Path) -> None:
    verdicts: Verdicts = assess(_attempt(tmp_path))
    assert set(verdicts.decided) | set(verdicts.unverified) == set(DEFAULT_HARD_INVARIANTS)
