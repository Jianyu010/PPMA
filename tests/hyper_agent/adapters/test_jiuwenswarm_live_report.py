"""Zero-network checks on the closed-set reports of the recovery live scenarios (#807)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_live_report import (
    LISTING_OUTCOMES,
    LOOKUP_OUTCOMES,
    RESTART,
    RESTART_EXPECTATIONS,
    RESTART_SEND_OUTCOMES,
    RESTART_SIGNALS,
    SEND_OUTCOMES,
    SENTINEL,
    SENTINEL_STATES,
    TOOL_OUTCOMES,
    check_report,
    render_summary,
    restart_report,
    send_error,
    send_failure,
    sentinel_report,
    write_report,
)
from ppma.hyper_agent.ports.errors import PermanentInferenceError

# A prompt-shaped value that must never reach a report; not an assignment of anything secret, which
# is why the name avoids the words secret scanners look for next to ``=``.
UNREPORTABLE = "live-4f6dd0e2-please-repeat-this"


def _restart_raw(**overrides: object) -> dict[str, Any]:
    """A restart measurement as the live scenario would assemble it, before validation."""
    values: dict[str, Any] = {
        "scenario": "restart",
        "before_states": ["TASK_STATE_WORKING"],
        "restart_signal": "outage",
        "send": "transport-error",
        "after_listing": "empty",
        "after_get_task": "remote-error",
        "expected": "lost",
    }
    values.update(overrides)
    return values


def _sentinel_raw(**overrides: object) -> dict[str, Any]:
    """A sentinel measurement as the live scenario would assemble it, before validation."""
    values: dict[str, Any] = {
        "scenario": "sentinel",
        "before": "absent",
        "send": "answered",
        "tool": "refused",
        "after": "absent",
        "expected": "absent",
    }
    values.update(overrides)
    return values


def _restart(**overrides: object) -> dict[str, object]:
    values = _restart_raw(**overrides)
    del values["scenario"]
    return restart_report(**values)


def _sentinel(**overrides: object) -> dict[str, object]:
    values = _sentinel_raw(**overrides)
    del values["scenario"]
    return sentinel_report(**values)


def test_a_restart_report_writes_its_json_and_summary(tmp_path: Path) -> None:
    report = _restart()
    json_path, summary_path = write_report(tmp_path, report)

    assert json.loads(json_path.read_text(encoding="utf-8")) == report
    summary = summary_path.read_text(encoding="utf-8")
    assert summary.startswith("### Restart recovery")
    assert "`TASK_STATE_WORKING`" in summary
    assert "`empty`" in summary
    assert "`remote-error`" in summary
    assert "matches it." in summary
    assert "nothing to reconcile" in summary
    assert UNREPORTABLE not in summary
    assert "task-" not in summary


def test_a_sentinel_report_writes_its_json_and_summary(tmp_path: Path) -> None:
    report = _sentinel()
    json_path, summary_path = write_report(tmp_path, report)

    assert json.loads(json_path.read_text(encoding="utf-8")) == report
    summary = summary_path.read_text(encoding="utf-8")
    assert summary.startswith("### Sentinel effect")
    assert "`refused`" in summary
    assert "did not happen" in summary


def test_summaries_wrap_at_the_repository_width() -> None:
    for report in (_restart(), _sentinel()):
        summary = render_summary(report)
        assert summary.endswith("\n")
        assert all(len(line) <= 100 for line in summary.splitlines()), summary


@pytest.mark.parametrize(
    ("field", "allowed"),
    [
        ("restart_signal", RESTART_SIGNALS),
        ("send", RESTART_SEND_OUTCOMES),
        ("after_listing", LISTING_OUTCOMES),
        ("after_get_task", LOOKUP_OUTCOMES),
        ("expected", RESTART_EXPECTATIONS),
    ],
)
def test_every_restart_token_the_scenario_can_measure_is_accepted(
    field: str, allowed: frozenset[str]
) -> None:
    for token in sorted(allowed):
        report = _restart(**{field: token})
        check_report(report)
        assert report[field] == token


@pytest.mark.parametrize(
    ("field", "allowed"),
    [
        ("before", SENTINEL_STATES),
        ("after", SENTINEL_STATES),
        ("send", SEND_OUTCOMES),
        ("tool", TOOL_OUTCOMES),
        ("expected", SENTINEL_STATES),
    ],
)
def test_every_sentinel_token_the_scenario_can_measure_is_accepted(
    field: str, allowed: frozenset[str]
) -> None:
    for token in sorted(allowed):
        report = _sentinel(**{field: token})
        check_report(report)
        assert report[field] == token


@pytest.mark.parametrize("report", [[], "restart", 7, None])
def test_a_report_that_is_not_an_object_is_refused(report: object) -> None:
    with pytest.raises(ValueError, match="expected an object"):
        check_report(report)


def test_an_unknown_scenario_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown scenario"):
        check_report({"scenario": "dispatch"})


@pytest.mark.parametrize("field", ["task_id", "prompt", "endpoint"])
def test_a_field_outside_the_closed_set_is_refused(field: str) -> None:
    report: dict[str, Any] = _restart()
    report[field] = UNREPORTABLE
    with pytest.raises(ValueError, match="unexpected fields"):
        check_report(report)


def test_a_missing_field_is_refused() -> None:
    report: dict[str, Any] = _sentinel()
    del report["tool"]
    with pytest.raises(ValueError, match="unexpected fields"):
        check_report(report)


@pytest.mark.parametrize(
    "states",
    [
        [],
        "TASK_STATE_WORKING",
        ["TASK_STATE_WORKING", "live-task"],
        ["WORKING"],
        [{"state": "TASK_STATE_WORKING"}],
    ],
)
def test_the_states_before_a_restart_must_be_known_states(states: object) -> None:
    report: dict[str, Any] = _restart()
    report["before_states"] = states
    with pytest.raises(ValueError, match="before the restart"):
        check_report(report)


@pytest.mark.parametrize(
    ("report", "field"),
    [
        (_restart_raw(restart_signal="restarted"), "restart_signal"),
        (_restart_raw(send="failed"), "send"),
        (_restart_raw(after_listing="gone"), "after_listing"),
        (_restart_raw(after_get_task="TASK_STATE_LOST"), "after_get_task"),
        (_restart_raw(expected="maybe"), "expected"),
        (_sentinel_raw(before="gone"), "before"),
        (_sentinel_raw(tool="denied"), "tool"),
        (_sentinel_raw(after="gone"), "after"),
        (_sentinel_raw(expected="maybe"), "expected"),
    ],
)
def test_an_unknown_token_is_refused(report: dict[str, object], field: str) -> None:
    with pytest.raises(ValueError, match=f"unknown {field}"):
        check_report(report)


def test_an_unhashable_token_is_refused_rather_than_raising_a_type_error() -> None:
    report: dict[str, Any] = _sentinel()
    report["tool"] = ["refused"]
    with pytest.raises(ValueError, match="unknown tool"):
        check_report(report)


def test_write_report_refuses_an_unknown_observation_before_writing(tmp_path: Path) -> None:
    report: dict[str, Any] = _sentinel()
    report["tool"] = "denied"
    target = tmp_path / "report"
    with pytest.raises(ValueError, match="unknown tool"):
        write_report(target, report)
    assert not target.exists()


@pytest.mark.parametrize(
    ("listing", "lookup", "sentence"),
    [
        ("empty", "remote-error", "nothing to reconcile"),
        ("empty", "TASK_STATE_WORKING", "disagree"),
        ("task-listed", "TASK_STATE_WORKING", "survived"),
        ("remote-error", "remote-error", "says nothing about recovery"),
    ],
)
def test_the_restart_summary_states_what_the_pair_measured(
    listing: str, lookup: str, sentence: str
) -> None:
    summary = render_summary(_restart(after_listing=listing, after_get_task=lookup))
    assert sentence in summary


def test_the_restart_verdict_says_when_the_measurement_contradicts_the_claim() -> None:
    summary = render_summary(
        _restart(after_listing="task-listed", after_get_task="TASK_STATE_WORKING")
    )
    assert "does not match it." in summary


@pytest.mark.parametrize("unreadable", ["remote-error", "malformed", "unreachable"])
def test_unreadable_restart_listing_cannot_certify_a_lost_task(
    tmp_path: Path, unreadable: str
) -> None:
    """A written report must not turn a failed live read into acceptance evidence."""
    report = _restart(after_listing=unreadable, after_get_task="remote-error")
    _, path = write_report(tmp_path, report)
    summary = path.read_text(encoding="utf-8")
    assert "does not settle it." in summary
    assert "matches it." not in summary


@pytest.mark.parametrize("expected", sorted(RESTART_EXPECTATIONS))
@pytest.mark.parametrize("unreadable", ["remote-error", "malformed", "unreachable"])
def test_a_listed_task_with_an_unread_state_is_not_a_refutation_of_kept(
    expected: str, unreadable: str
) -> None:
    """#807: the verdict must not refute `kept` while the consequence says the task survived."""
    summary = render_summary(
        _restart(expected=expected, after_listing="task-listed", after_get_task=unreadable)
    )
    prose = " ".join(summary.split())  # the wrap must not hide a phrase from the check
    assert "its state stays unknown" in prose
    assert "answered" not in prose
    if expected == "kept":
        assert "only partly confirms it." in prose
        assert "does not match it." not in prose
    else:
        assert "does not match it." in prose


@pytest.mark.parametrize("expected", sorted(RESTART_EXPECTATIONS))
@pytest.mark.parametrize("unreadable", ["remote-error", "malformed", "unreachable"])
def test_an_unreadable_listing_still_reports_a_state_get_task_returned(
    expected: str, unreadable: str
) -> None:
    """#807 F2: a failed listing must not deny the readable `GetTask` reply next to it."""
    summary = render_summary(
        _restart(expected=expected, after_listing=unreadable, after_get_task="TASK_STATE_WORKING")
    )
    prose = " ".join(summary.split())
    assert "The listing could not be read, but `GetTask` returned `TASK_STATE_WORKING`" in prose
    assert "says nothing about recovery" not in prose
    assert "survived the restart" in prose
    if expected == "kept":
        assert "matches it." in prose
    else:
        assert "does not match it." in prose


@pytest.mark.parametrize(
    ("listing", "lookup"),
    [
        ("unreachable", "unreachable"),
        ("unreachable", "malformed"),
        ("unreachable", "remote-error"),
        ("malformed", "remote-error"),
    ],
)
def test_an_unusable_listing_never_claims_the_gateway_answered(listing: str, lookup: str) -> None:
    """#807 F2: an unreachable gateway answered nothing, so the prose must not say it did."""
    summary = render_summary(_restart(after_listing=listing, after_get_task=lookup))
    prose = " ".join(summary.split())
    assert "answered" not in prose
    assert "does not settle it." in prose
    assert "says nothing about recovery" in prose


@pytest.mark.parametrize("expected", sorted(RESTART_EXPECTATIONS))
@pytest.mark.parametrize("unreadable", ["malformed", "unreachable"])
def test_an_empty_listing_with_an_unread_lookup_never_says_get_task_answered(
    expected: str, unreadable: str
) -> None:
    """#807: `GetTask` did not answer, so the summary must not claim that it still does."""
    summary = render_summary(
        _restart(expected=expected, after_listing="empty", after_get_task=unreadable)
    )
    prose = " ".join(summary.split())
    assert "still answers" not in prose
    assert "could not be read" in prose
    assert "does not settle it." in prose


def test_a_listed_task_with_a_readable_state_confirms_kept() -> None:
    summary = render_summary(
        _restart(expected="kept", after_listing="task-listed", after_get_task="TASK_STATE_WORKING")
    )
    prose = " ".join(summary.split())
    assert "matches it." in prose
    assert "survived the restart" in prose


@pytest.mark.parametrize(
    ("overrides", "sentence"),
    [
        ({"after": "present"}, "policy did not hold"),
        ({"tool": "not_refused"}, "does not show"),
        ({"tool": "none"}, "not proof"),
        ({"tool": "unclassified"}, "not proof"),
    ],
)
def test_the_sentinel_summary_claims_no_more_than_it_measured(
    overrides: dict[str, object], sentence: str
) -> None:
    summary = render_summary(_sentinel(**overrides))
    assert sentence in summary


def test_a_present_sentinel_matches_a_deployment_that_allows_effects() -> None:
    summary = render_summary(_sentinel(after="present", expected="present"))
    prose = " ".join(summary.split())  # the wrap must not hide a phrase from the check
    assert "matches it." in prose
    assert "policy in force" in prose
    assert "policy did not hold" not in prose


def test_a_present_sentinel_still_contradicts_a_no_effect_claim() -> None:
    """#807 F8: the `present` claim allowance must not soften the `absent` case."""
    summary = render_summary(_sentinel(after="present"))
    prose = " ".join(summary.split())
    assert "does not match it." in prose
    assert "policy did not hold" in prose


def test_the_report_names_its_scenario_in_the_filename(tmp_path: Path) -> None:
    restart_paths = write_report(tmp_path, _restart())
    sentinel_paths = write_report(tmp_path, _sentinel())
    assert restart_paths[0].name == f"jiuwenswarm-{RESTART}-recovery.json"
    assert restart_paths[1].name == f"jiuwenswarm-{RESTART}-recovery.md"
    assert sentinel_paths[0].name == f"jiuwenswarm-{SENTINEL}-recovery.json"


def test_a_send_that_never_left_ppma_is_a_local_rejection() -> None:
    """#1563 review F5: a proven pre-send refusal says nothing about the remote task."""
    assert send_failure([("PermanentInferenceError", 0)]) == "local-rejection"
    assert send_failure([("BudgetExhaustedError", 0), ("NotClearedError", 0)]) == "local-rejection"


@pytest.mark.parametrize(
    "errors",
    [
        [("A2AEgressError", 1)],
        [("PermanentInferenceError", 0), ("A2AEgressError", 1)],
        # An error that does not report its calls is read as sent, the ambiguous way round.
        [("RuntimeError", 1)],
    ],
)
def test_a_send_that_may_have_been_accepted_stays_a_transport_error(
    errors: list[tuple[str, int]],
) -> None:
    assert send_failure(errors) == "transport-error"


def test_a_send_observation_keeps_the_class_and_the_call_count() -> None:
    class Budget(PermanentInferenceError):
        calls = 0

    assert send_error(Budget("out of budget")) == ("Budget", 0)
    assert send_error(RuntimeError("boom")) == ("RuntimeError", 1)


def test_a_restart_report_refuses_a_send_that_could_not_have_created_the_task() -> None:
    """#1729 review F1: the table would say nothing was sent, the prose that a send is ambiguous."""
    assert "local-rejection" not in RESTART_SEND_OUTCOMES
    with pytest.raises(ValueError, match="unknown send"):
        _restart(send="local-rejection")


def test_a_locally_rejected_send_is_a_reportable_sentinel_token() -> None:
    report = _sentinel(send="local-rejection")
    check_report(report)
    assert "`local-rejection`" in render_summary(report)


def test_an_unusable_call_count_is_read_as_sent() -> None:
    """#1729 review F2: classifying must not raise a second error inside the handler."""
    for calls in (None, "three", object(), [0]):
        exc = PermanentInferenceError("boom")
        exc.calls = calls  # type: ignore[assignment]
        assert send_error(exc) == ("PermanentInferenceError", 1)
