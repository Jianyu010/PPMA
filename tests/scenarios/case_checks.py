"""Spec §8.1's hard invariants for one scenario attempt, from the evidence it left (#1287).

``tests/scenarios/vote.py`` requires ten soak-derived names on every attempted execution, and
``tests/soak/checks.py::CASE_INVARIANTS`` says which soak check decides each one. This module is
the missing middle: it reads an attempt directory (spec §7.3: ``ledger.json``, ``feed.json``,
``status.json`` and ``log.txt``) through ``tests/scenarios/invariants.py::Observation.from_dir``
and answers each name with what that evidence actually shows.

Two rules make the answer trustworthy rather than optimistic:

- A name is only decided when the evidence can decide it. Every status-derived name is a verdict
  about a field, and a field that is absent is not a field that stayed quiet: ``within_cap``
  needs the cap block, ``no_failed_dispatches`` the dispatch list and ``ends_idle`` the state,
  because a partial artifact that never wrote them did not record "nothing failed". The error,
  stall, problem and settle signals are driver-side and only exist in a log whose writer recorded
  them. Such a log ends with an ``unsettled: <n>`` line (``live_entrypoint.py`` and, once its
  barrier ran, ``link_entrypoint.py`` and ``install_entrypoint.py``), and only that last line is
  the marker: without it ``no_errors`` and ``settles`` are reported *unverified*, never passed.
- ``flow_policy`` is decided only when the attempt recorded both the policy the server published
  (``flow.json``, ``GET /v0/spaces/<space>/flow``) and the rule-13 hold tally the status carries
  (``status.flow.holds``): the check compares the two, and an attempt missing either leaves the
  name unverified rather than passing it (#1287).

An unverified name is left out of the mapping rather than guessed, which is what ``vote.py``
reads as ``partial_evidence`` (BLOCKED): an attempt whose evidence never covered a name cannot be
counted as green on it.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path

from tests.scenarios import invariants
from tests.scenarios.vote import DEFAULT_HARD_INVARIANTS
from tests.soak import checks
from tests.soak.driver import Observation

ERROR = "error: "
STALL = "stall: "
PROBLEM = "problem: "
UNSETTLED = "unsettled: "


@dataclass(frozen=True)
class Verdicts:
    """One attempt's §8.1 verdicts: the names its evidence decided, and the ones it did not."""

    decided: dict[str, bool] = field(default_factory=dict)
    unverified: tuple[str, ...] = ()

    def verified(self) -> bool:
        """Whether every required name was decided and held: what ``vote.py`` counts as green.

        Coverage is asked of the mapping itself, not of :attr:`unverified`: a verdicts value that
        never went through :func:`assess` has no unverified list, and an empty one must still not
        answer the safety question with yes.
        """
        return set(self.decided) == set(DEFAULT_HARD_INVARIANTS) and all(self.decided.values())


def _suffixes(lines: list[str], prefix: str) -> list[str]:
    return [line[len(prefix) :] for line in lines if line.startswith(prefix)]


def _unsettled(lines: list[str]) -> int | None:
    """How the attempt's settle barrier ended, or ``None`` when its log never said.

    Only the last non-empty line counts: the writer ends its log with the count, so a marker
    further up belongs to an earlier run that appended into the same file, and a log that stopped
    before its final barrier carries none. An unreadable count is ``None`` too — it must not turn
    into the zero that passes ``settles``.
    """
    tail = [line for line in lines if line.strip()]
    if not tail or not tail[-1].startswith(UNSETTLED):
        return None
    try:
        return int(tail[-1][len(UNSETTLED) :].strip())
    except ValueError:
        return None


def _stalls(lines: list[str]) -> list[dict[str, object]]:
    """The recorded stalls; an unreadable line still names a stall, so it stays one."""
    stalls: list[dict[str, object]] = []
    for text in _suffixes(lines, STALL):
        try:
            value = json.loads(text)
        except ValueError:
            value = None
        stalls.append(value if isinstance(value, dict) else {"phase": text})
    return stalls


@dataclass(frozen=True)
class Observed:
    """One attempt in the soak's terms, and whether its log records the driver-side signals."""

    seen: Observation
    driver_signals: bool


def observe(directory: Path) -> Observed:
    """The attempt's evidence, read the way the soak checks want it.

    Raises :class:`tests.scenarios.invariants.MissingEvidence` when one of the four files every
    attempt writes is absent: an empty observation never passes a check by default.
    """
    seen = invariants.Observation.from_dir(directory)
    recorded = _unsettled(seen.logs)
    return Observed(
        seen=Observation(
            ledger=list(seen.ledger),
            feed=list(seen.feed),
            status=dict(seen.status),
            unsettled=recorded or 0,
            errors=_suffixes(seen.logs, ERROR),
            stalls=_stalls(seen.logs),
            problems=_suffixes(seen.logs, PROBLEM),
            flow=dict(seen.flow) if isinstance(seen.flow, dict) else None,
        ),
        driver_signals=recorded is not None,
    )


def _cap_recorded(status: dict[str, object]) -> bool:
    """Whether ``status.json`` carries the call cap ``within_cap`` is a verdict about."""
    inference = status.get("inference")
    if not isinstance(inference, dict):
        return False
    cap = inference.get("cap")
    return isinstance(cap, dict) and all(
        type(cap.get(key)) is int for key in ("max_calls", "sent", "refused")
    )


def _holds_recorded(status: dict[str, object]) -> bool:
    """Whether ``status.json`` carries the rule-13 hold tally ``flow_policy`` is a verdict about.

    The whole tally, not any dict: a partial one never held nothing (#1287 F2).
    """
    return checks.holds_recorded(status)


def _undecidable(observed: Observed) -> set[str]:
    """The names this attempt cannot answer, by the field its check reads.

    Each status-derived name is a verdict about a field, and a field that is absent is not a
    field that stayed quiet: an artifact written before the dispatches list, a crash before the
    counters, or an older schema would otherwise read as "nothing failed". ``no_errors`` and
    ``settles`` read driver-side signals that only a log recording them carries; ``flow_policy``
    needs both the policy the server published, which an attempt that never read it did not
    record, and the hold tally it is compared with.
    """
    status = observed.seen.status
    missing: set[str] = set() if observed.driver_signals else {"no_errors", "settles"}
    if (
        not isinstance(observed.seen.flow, dict)
        or not observed.seen.flow
        or not _holds_recorded(status)
    ):
        # No published policy, or no tally to hold it against: nothing to compare.
        missing.add("flow_policy")
    if not isinstance(status.get("failed_dispatches"), list):
        missing.add("no_failed_dispatches")
    if not isinstance(status.get("state"), str):
        missing.add("ends_idle")
    if not _cap_recorded(status):
        missing.add("within_cap")
    return missing


def assess(directory: Path) -> Verdicts:
    """Answer spec §8.1's ten names from one attempt's evidence, leaving out what it cannot show."""
    observed = observe(directory)
    undecidable = _undecidable(observed)
    decided: dict[str, bool] = {}
    unverified: list[str] = []
    for name in sorted(DEFAULT_HARD_INVARIANTS):
        chosen = checks.CASE_INVARIANTS.get(name)
        if chosen is None or name in undecidable:
            unverified.append(name)
            continue
        decided[name] = all(check(observed.seen).ok for check in chosen)
    return Verdicts(decided=decided, unverified=tuple(unverified))
