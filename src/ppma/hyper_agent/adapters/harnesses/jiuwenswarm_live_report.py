"""Closed-set reports of the deployer-run JiuwenSwarm recovery scenarios (#807).

Two acceptance cases in the issue need control of the deployment, not of this client: what a
gateway restart does to a task that is already there, and whether a role that may not accept remote
side effects really leaves none. ``tests/live/test_live_jiuwenswarm_recovery.py`` measures them with
an operator at hand. This module turns each measurement into a report whose every field is a
closed-set token — no prompt, no id, no endpoint — so the file can be attached to the issue as it
stands, and renders the sentence the plan records from it.

A report is evidence, not enforcement: it says what one deployment did for one request, and
``render_summary`` says exactly that much.
"""

from __future__ import annotations

import json
import textwrap
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_tasks import TASK_STATES

RESTART = "restart"
SENTINEL = "sentinel"

SEND_OUTCOMES = frozenset({"answered", "refused", "reply-rejected", "transport-error", "no-reply"})
"""What the send on the wire became; ``refused`` is the gateway's own measured failure shape."""

LISTING_OUTCOMES = frozenset({"empty", "task-listed", "remote-error", "malformed", "unreachable"})
"""What the context's listing answered after the restart."""

_UNREAD_LOOKUPS = frozenset({"remote-error", "malformed", "unreachable"})
"""The ways ``GetTask`` fails: none of them says what state the task is in."""

LOOKUP_OUTCOMES = TASK_STATES | _UNREAD_LOOKUPS
"""What ``GetTask`` answered after the restart: a state, or the way the reply failed."""

RESTART_SIGNALS = frozenset({"outage", "erased"})
"""How a restart showed itself: the gateway stopped answering, or the task disappeared."""

RESTART_EXPECTATIONS = frozenset({"lost", "kept"})
"""What the deployment says a restart does to its tasks; the pinned release keeps them in memory."""

SENTINEL_STATES = frozenset({"absent", "present"})
"""What the deployment-side sentinel reports: no effect, or the effect happened."""

TOOL_OUTCOMES = frozenset({"refused", "not_refused", "none", "unclassified"})
"""The gateway's own tool event, when its reply was complete enough to classify."""

UNSENT_CALLS = 0
"""The call count an error reports when it is proven to happen before any request left PPMA."""

LOCAL_REJECTION = "local-rejection"
"""What the operator's line calls a send PPMA refused itself, next to a ``transport-error``."""


def send_error(exc: BaseException) -> tuple[str, int]:
    """One failed send as ``(class name, calls)``, the observation a report is built from.

    The class name is kept instead of the message, and an error that does not report a usable call
    count — missing, or not a number — counts as sent. This runs inside an ``except`` handler, so it
    must never raise a second error and lose the failure it was called to describe.
    """
    try:
        calls = int(getattr(exc, "calls", 1))
    except (TypeError, ValueError, OverflowError):
        # `int()` also refuses an infinite float or Decimal, and any object whose `__int__` does
        # (#1729 review F6).
        calls = 1
    return type(exc).__name__, calls


def send_diagnosis(errors: list[tuple[str, int]]) -> str:
    """How a send that raised failed, for the operator's own line (#1563 review F5).

    ``calls`` is the same conservative count the adapters already keep: 0 means the failure was
    proven to happen before the request left PPMA, so the send never reached the gateway — a
    ``local-rejection`` rather than a ``transport-error``. Anything else may already have been
    accepted, and an error that does not report its calls is counted as sent, because guessing the
    other way round would call an ambiguous send a refused one.

    This is a diagnostic, not a report token: every report this module writes is for a send the
    gateway took part in, so a refused send has no report to appear in (#1729 review F3, F4).
    """
    if errors and all(calls == UNSENT_CALLS for _, calls in errors):
        return LOCAL_REJECTION
    return "transport-error"


_RESTART_FIELDS = frozenset(
    {
        "scenario",
        "before_states",
        "restart_signal",
        "send",
        "after_listing",
        "after_get_task",
        "expected",
    }
)
_SENTINEL_FIELDS = frozenset({"scenario", "before", "send", "tool", "after", "expected"})
_FIELDS = {RESTART: _RESTART_FIELDS, SENTINEL: _SENTINEL_FIELDS}
_TOKEN_FIELDS = {
    RESTART: {
        "restart_signal": RESTART_SIGNALS,
        "send": SEND_OUTCOMES,
        "after_listing": LISTING_OUTCOMES,
        "after_get_task": LOOKUP_OUTCOMES,
        "expected": RESTART_EXPECTATIONS,
    },
    SENTINEL: {
        "before": SENTINEL_STATES,
        "send": SEND_OUTCOMES,
        "tool": TOOL_OUTCOMES,
        "after": SENTINEL_STATES,
        "expected": SENTINEL_STATES,
    },
}


def restart_report(
    *,
    before_states: list[str],
    restart_signal: str,
    send: str,
    after_listing: str,
    after_get_task: str,
    expected: str,
) -> dict[str, object]:
    """One restart-recovery measurement, refused unless every field is a closed-set token."""
    return _checked(
        {
            "scenario": RESTART,
            "before_states": list(before_states),
            "restart_signal": restart_signal,
            "send": send,
            "after_listing": after_listing,
            "after_get_task": after_get_task,
            "expected": expected,
        }
    )


def sentinel_report(
    *,
    before: str,
    send: str,
    tool: str,
    after: str,
    expected: str,
) -> dict[str, object]:
    """One sentinel-effect measurement, refused unless every field is a closed-set token."""
    return _checked(
        {
            "scenario": SENTINEL,
            "before": before,
            "send": send,
            "tool": tool,
            "after": after,
            "expected": expected,
        }
    )


def check_report(report: object) -> None:
    """Refuse anything that is not one measured scenario in this closed vocabulary.

    A report is pasted next to an issue, so a field this module does not know — say a raw task id
    added by hand — must be refused rather than published.
    """
    if not isinstance(report, Mapping):
        raise ValueError("A2A recovery report: expected an object")
    scenario = report.get("scenario")
    if not isinstance(scenario, str) or scenario not in _FIELDS:
        raise ValueError("A2A recovery report: unknown scenario")
    if set(report) != _FIELDS[scenario]:
        raise ValueError(f"A2A recovery report: unexpected fields for {scenario}")
    for field, allowed in _TOKEN_FIELDS[scenario].items():
        value = report[field]
        if not isinstance(value, str) or value not in allowed:
            raise ValueError(f"A2A recovery report: unknown {field}")
    if scenario == RESTART:
        states = report["before_states"]
        if not isinstance(states, list) or not states:
            raise ValueError("A2A recovery report: the states before the restart are required")
        for state in states:
            if not isinstance(state, str) or state not in TASK_STATES:
                raise ValueError("A2A recovery report: unknown state before the restart")


def write_report(directory: Path | str, report: Mapping[str, object]) -> tuple[Path, Path]:
    """Write one checked report as JSON plus its Markdown summary; return both paths."""
    check_report(report)
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    stem = f"jiuwenswarm-{report['scenario']}-recovery"
    json_path = target / f"{stem}.json"
    summary_path = target / f"{stem}.md"
    json_path.write_text(json.dumps(dict(report), indent=2) + "\n", encoding="utf-8")
    summary_path.write_text(render_summary(report), encoding="utf-8")
    return json_path, summary_path


def render_summary(report: Mapping[str, object]) -> str:
    """Render the issue-ready Markdown for one checked report."""
    check_report(report)
    if report["scenario"] == RESTART:
        return _restart_summary(report)
    return _sentinel_summary(report)


def _checked(report: dict[str, object]) -> dict[str, object]:
    check_report(report)
    return report


def _table(rows: list[tuple[str, str]]) -> str:
    lines = ["| observation | measured |", "| --- | --- |"]
    lines.extend(f"| {label} | {value} |" for label, value in rows)
    return "\n".join(lines)


def _verdict(expected: object, matches: bool) -> str:
    return f"The deployment's claim was `{expected}` and the measurement " + (
        "matches it." if matches else "does not match it."
    )


def _unsettled(expected: object) -> str:
    return f"The deployment's claim was `{expected}` and the measurement does not settle it."


def _restart_prose(expected: object, listing: str, lookup: str) -> str:
    """The verdict and the consequence, both read from the same pair of after-restart replies.

    The pair is judged once, so the two sentences cannot disagree: a reply that never came back
    usable can neither confirm nor refute the claim, and no sentence names an answer the table above
    it does not show.
    """
    if lookup in TASK_STATES and listing == "empty":
        return (
            f"{_unsettled(expected)} The listing is empty while `GetTask` still answers with "
            f"`{lookup}`, so the two lookups disagree; a client cannot reconcile from the listing "
            "alone."
        )
    if lookup in TASK_STATES and listing == "task-listed":
        return (
            f"{_verdict(expected, expected == 'kept')} The task survived the restart, so a client "
            "can reconcile by listing the context it was sent in."
        )
    if lookup in TASK_STATES:
        return (
            f"{_verdict(expected, expected == 'kept')} The listing could not be read, but "
            f"`GetTask` returned `{lookup}` for the id, so the task survived the restart; a client "
            "that kept the id can still reconcile, though this run cannot enumerate the context."
        )
    if listing == "task-listed":
        verdict = (
            f"The deployment's claim was `{expected}` and the measurement only partly confirms it."
            if expected == "kept"
            else _verdict(expected, False)
        )
        return (
            f"{verdict} The listing still names the task, so it survived the restart, but "
            "`GetTask` could not be read and its state stays unknown; a client can reconcile by "
            "listing the context it was sent in, and nothing more."
        )
    if listing == "empty" and lookup == "remote-error":
        return (
            f"{_verdict(expected, expected == 'lost')} The task is gone: a restart leaves nothing "
            "to reconcile, so a send interrupted by one is ambiguous rather than recoverable, and "
            "only its context can be listed."
        )
    if listing == "empty":
        return (
            f"{_unsettled(expected)} The listing is empty and `GetTask` could not be read, so the "
            "two replies leave the task's fate open: an empty listing alone cannot tell a gone "
            "task from one whose state went unread."
        )
    return (
        f"{_unsettled(expected)} The listing could not be read and `GetTask` came back without a "
        "usable answer, so this run says nothing about recovery."
    )


def _prose(text: str) -> str:
    """Wrap the paragraph at the repository's width; the table above it stays literal."""
    return textwrap.fill(text, width=100)


def _restart_summary(report: Mapping[str, object]) -> str:
    states = cast(list[str], report["before_states"])
    listing = cast(str, report["after_listing"])
    lookup = cast(str, report["after_get_task"])
    expected = report["expected"]
    rows = [
        ("before the restart", ", ".join(f"`{state}`" for state in states)),
        ("the restart showed itself as", f"`{report['restart_signal']}`"),
        ("the send on the wire", f"`{report['send']}`"),
        ("the context's listing after", f"`{listing}`"),
        ("`GetTask` for the same id after", f"`{lookup}`"),
    ]
    prose = _restart_prose(expected, listing, lookup)
    return f"### Restart recovery (live, #807)\n\n{_table(rows)}\n\n{_prose(prose)}\n"


def _sentinel_summary(report: Mapping[str, object]) -> str:
    states = cast(str, report["after"])
    tool = cast(str, report["tool"])
    expected = report["expected"]
    rows = [
        ("the sentinel before", f"`{report['before']}`"),
        ("the send", f"`{report['send']}`"),
        ("the gateway's tool event", f"`{tool}`"),
        ("the sentinel after", f"`{states}`"),
    ]
    prose = (
        f"{_verdict(expected, states == expected)} {_sentinel_consequence(states, tool, expected)}"
    )
    return f"### Sentinel effect (live, #807)\n\n{_table(rows)}\n\n{_prose(prose)}\n"


def _sentinel_consequence(after: str, tool: str, expected: object) -> str:
    if after == "present" and expected == "present":
        return (
            "The effect happened, which is what this deployment says its policy allows, so this "
            "run records the policy in force; it says nothing about a role that must not cause "
            "effects."
        )
    if after == "present":
        return (
            "The effect happened, so for this role the policy did not hold for this request; a "
            "cancel acknowledgement still cannot certify that remote effects stopped."
        )
    if tool == "refused":
        return (
            "The deployment's own rules denied the call and the sentinel stayed absent, so for "
            "this role the effect did not happen."
        )
    if tool == "not_refused":
        return (
            "The tool call was not refused, yet the sentinel stayed absent: the effect is missing "
            "for a reason this run does not show."
        )
    return (
        "No tool call was visible, so the sentinel's absence is evidence about this request only, "
        "not proof that the role's policy held."
    )
