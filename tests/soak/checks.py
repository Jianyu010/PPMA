"""The soak's pass checks: errors, no response, silent dead ends (#330).

A night passes when every check holds. Content is never judged: a check asks whether something
went wrong, whether PPMA answered at all, and whether it stopped with work left over, never what
it decided. Each check is a pure function of an ``Observation``.

(a) **errors**: ``error_logs`` (an ERROR log line), ``failed_triggers`` (a ``ppma.trigger_failed``
    event, or a decision recording a failure: v0 commits a stage or a Commander wake that failed
    for good as a decision whose rationale starts ``could not``, with only a WARNING log),
    ``failed_asks`` (a model question that failed for good), ``call_cap`` (the night's cap on
    live model calls was hit, ``--max-calls``), ``failed_dispatches``, ``unsettled``
    (settle barriers that gave up) and ``driver_problems`` (a rejected post, a drain that
    timed out, a phase that never settled).
(b) **no response**: ``requests_answered`` (every ``user.request`` got a command to the asking
    app) and ``events_decided`` (every app event has a decision triggered by it; an event
    inside an import session is covered by the decision on its ``import.finished``; a session closed
    by its idle timeout instead would be reported as undecided, which the fixed scenario, always
    posting ``import.finished``, never does).
(c) **silent dead end**: ``no_stall`` (no wait saw the take not idle with no progress),
    ``ends_idle`` (``/_local/status`` is ``idle`` at the end) and ``no_owed_answers`` (every command
    has an outcome, except a ``ui.ask`` or a command already expired at the end).
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from tests.soak import ledger
from tests.soak.driver import Observation

TRIGGER_FAILED = "ppma.trigger_failed"
FAILURE_RATIONALE = "could not "
"""How a v0 decision recording a failure begins (``could not decide on …``, ``could not ingest
chunk …``, ``could not run the exit check …``; PPMA#109)."""
LIMIT = 10
"""At most this many examples per failed check go in the report."""


@dataclass(frozen=True)
class Check:
    """One check's verdict: ``ok`` and, when not, up to ``LIMIT`` examples of what failed."""

    name: str
    group: str
    ok: bool
    details: tuple[str, ...] = ()

    def render(self) -> dict[str, Any]:
        """JSON-ready."""
        return {
            "name": self.name,
            "group": self.group,
            "ok": self.ok,
            "details": list(self.details),
        }


def _check(name: str, group: str, failures: list[str]) -> Check:
    return Check(name, group, not failures, tuple(failures[:LIMIT]))


def _kind(seen: Observation, kind: str) -> list[dict[str, Any]]:
    return ledger.of_kind(seen.ledger, kind)


def error_logs(seen: Observation) -> Check:
    """(a) No ERROR log line."""
    return _check("error_logs", "errors", list(seen.errors))


def failed_trigger_entries(seen: Observation) -> list[dict[str, Any]]:
    """Every recorded ``ppma.trigger_failed`` and every decision that records a failure.

    The ledger tap shows a ``ppma.trigger_failed`` as a ``failure`` entry
    (``runtime/observe/tap.py``); an ``event`` of that type is matched too, in case a tap ever
    records it as an event. The Core records one failure both ways (the event names the NOOP
    decision), so entries are counted once per decision id.
    """
    found: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for entry in seen.ledger:
        failed = (
            entry.get("kind") == "failure"
            or (entry.get("kind") == "event" and entry.get("type") == TRIGGER_FAILED)
            or (
                entry.get("kind") == "decision"
                and str(entry.get("rationale") or "").startswith(FAILURE_RATIONALE)
            )
        )
        if not failed:
            continue
        payload = entry.get("payload") or {}
        decision = entry.get("decision_id") or payload.get("decision_id")
        if decision is not None:
            if decision in seen_ids:
                continue
            seen_ids.add(str(decision))
        found.append(entry)
    return found


def failed_triggers(seen: Observation) -> Check:
    """(a) No trigger PPMA could not decide on."""
    return _check(
        "failed_triggers",
        "errors",
        [
            f"cursor {entry.get('cursor')}: "
            f"{entry.get('rationale') or entry.get('reason') or entry.get('payload')}"
            for entry in failed_trigger_entries(seen)
        ],
    )


def failed_asks(seen: Observation) -> Check:
    """(a) No model question failed for good (``inference.failures.permanent``)."""
    tasks = (seen.status.get("inference") or {}).get("tasks") or {}
    return _check(
        "failed_asks",
        "errors",
        [
            f"{task}: {counts.get('permanent')} failed for good"
            for task, counts in sorted(tasks.items())
            if counts.get("permanent")
        ],
    )


def call_cap(seen: Observation) -> Check:
    """(a) The night stayed under its cap on live model calls (``inference.cap``, #442)."""
    cap = (seen.status.get("inference") or {}).get("cap") or {}
    refused = int(cap.get("refused") or 0)
    failures = (
        [
            f"the cap of {cap.get('max_calls')} model calls was hit: {cap.get('sent')} sent, "
            f"{refused} refused"
        ]
        if refused
        else []
    )
    return _check("call_cap", "errors", failures)


def failed_dispatches(seen: Observation) -> Check:
    """(a) No failed dispatch, in the status or the ledger."""
    failures = [
        f"{item.get('id')}: {item.get('summary')}"
        for item in seen.status.get("failed_dispatches") or []
    ]
    reported = {item.get("id") for item in seen.status.get("failed_dispatches") or []}
    failures += [
        f"{entry.get('dispatch_id')}: {entry.get('summary')}"
        for entry in _kind(seen, "dispatch")
        if entry.get("status") == "failed" and entry.get("dispatch_id") not in reported
    ]
    return _check("failed_dispatches", "errors", failures)


def unsettled(seen: Observation) -> Check:
    """(a) No settle barrier gave up (``POST /_local/settle`` answered ``504``)."""
    count = seen.unsettled
    return _check("unsettled", "errors", [f"{count} settle waits gave up"] if count else [])


def driver_problems(seen: Observation) -> Check:
    """(a) The driver hit no rejected post, timed-out drain or unsettled phase."""
    return _check("driver_problems", "errors", list(seen.problems))


def requests_answered(seen: Observation) -> Check:
    """(b) Every ``user.request`` got a command: one its own decision issued, or any command to
    the asking app recorded after it (the Commander may answer on a later wake)."""
    decided = ledger.decided(seen.ledger)
    commands = _kind(seen, "command")
    missing = []
    for entry in ledger.app_events(seen.ledger):
        if entry.get("type") != "user.request":
            continue
        own = decided.get(str(entry.get("message_id")), [])
        later = [
            command
            for command in commands
            if command.get("target") == entry.get("source_app")
            and int(command.get("cursor") or 0) > int(entry.get("cursor") or 0)
        ]
        if not later and not any(decision.get("command_ids") for decision in own):
            missing.append(f"user.request {entry.get('message_id')} got no command")
    return _check("requests_answered", "no_response", missing)


def events_decided(seen: Observation) -> Check:
    """(b) Every app event got a decision (an imported one through its ``import.finished``)."""
    return _check("events_decided", "no_response", ledger.undecided_events(seen.ledger))


def no_stall(seen: Observation) -> Check:
    """(c) No wait saw the take not idle and nothing moving for the stall window."""
    return _check(
        "no_stall",
        "dead_end",
        [
            f"{stall.get('phase')}: {stall.get('state')} for {stall.get('seconds')}s, "
            f"waiting for {stall.get('waiting_for')}"
            for stall in seen.stalls
        ],
    )


def ends_idle(seen: Observation) -> Check:
    """(c) The take is ``idle`` at the end."""
    state = seen.status.get("state")
    return _check(
        "ends_idle",
        "dead_end",
        [] if state == "idle" else [f"state {state}, waiting for {seen.status.get('waiting_for')}"],
    )


def _owed(seen: Observation) -> list[str]:
    """Commands with no outcome that have not expired, apart from a ``ui.ask``."""
    answered = {str(entry.get("command_id")) for entry in _kind(seen, "outcome")}
    now = ledger.instant(seen.status.get("now"))
    owed = []
    for command in _kind(seen, "command"):
        if str(command.get("command_id")) in answered or command.get("type") == "ui.ask":
            continue
        expires = ledger.instant(command.get("expires_at"))
        if expires is not None and now is not None and expires <= now:
            continue
        owed.append(f"{command.get('type')} {command.get('command_id')} to {command.get('target')}")
    return owed


def no_owed_answers(seen: Observation) -> Check:
    """(c) Every command got an outcome, except a ``ui.ask`` or one expired by the end."""
    return _check("no_owed_answers", "dead_end", _owed(seen))


def owed_outcomes(seen: Observation) -> Check:
    """(c) The command half of ``no_owed_answers`` (spec §8.1 ``no_owed_outcomes``).

    The soak keeps both halves in the one strict check above so no nightly proof changes; the
    scenario runner reports this half and ``open_asks`` separately.
    """
    return _check("no_owed_outcomes", "dead_end", _owed(seen))


def open_asks(seen: Observation) -> Check:
    """(c) No ``ui.ask`` is still open at the end (spec §8.1 ``no_open_asks``).

    A question is open when no outcome answered it and it had not expired by the end. The
    per-case waiver for a deliberately silent user (spec §11.1) belongs to the runner: it holds
    the case manifest, and a check sees only one attempt's observation.
    """
    answered = {str(entry.get("command_id")) for entry in _kind(seen, "outcome")}
    now = ledger.instant(seen.status.get("now"))
    open_questions = []
    for command in _kind(seen, "command"):
        if command.get("type") != "ui.ask" or str(command.get("command_id")) in answered:
            continue
        expires = ledger.instant(command.get("expires_at"))
        if expires is not None and now is not None and expires <= now:
            continue
        open_questions.append(f"{command.get('command_id')} to {command.get('target')}")
    return _check("no_open_asks", "dead_end", open_questions)


CHECKS: tuple[Callable[[Observation], Check], ...] = (
    error_logs,
    failed_triggers,
    failed_asks,
    call_cap,
    failed_dispatches,
    unsettled,
    driver_problems,
    requests_answered,
    events_decided,
    no_stall,
    ends_idle,
    no_owed_answers,
)


def run_checks(seen: Observation) -> list[Check]:
    """Every check, in order."""
    return [check(seen) for check in CHECKS]


CASE_INVARIANTS: dict[str, tuple[Callable[[Observation], Check], ...]] = {
    "no_errors": (error_logs,),
    "no_failed_triggers": (failed_triggers,),
    "no_failed_dispatches": (failed_dispatches,),
    "settles": (unsettled, no_stall),
    "ends_idle": (ends_idle,),
    "no_owed_outcomes": (owed_outcomes,),
    "no_open_asks": (open_asks,),
    "requests_answered": (requests_answered,),
    "within_cap": (call_cap,),
}
"""Spec §8.1's default hard invariants, each with the checked-in checks that decide it.

Several names share one check (``no_owed_outcomes``/``no_open_asks`` split ``no_owed_answers``;
``settles`` needs both a given-up barrier and a stall). A name passes only when every check it
lists passes.

``flow_policy`` is deliberately absent. Its stated source is the flow table, which no attempt
artifact carries: ``status.flow.holds`` counts what the policy withheld and so can never show a
command that crossed a denied pair. A caller must report it not-checkable, never pass it (#1287).
"""
