"""The hard invariants the owner added to ``default`` on 2026-10-26 (spec §8.1, §13 D9; #1490).

Each invariant is a pure function of one case run's :class:`Observation` and returns a
:class:`Finding`: whether it held and, when not, a short reason. Every one reads the ledger, the
feed, the status, the end-of-run state, the log or the run's artifacts, never a prose answer, and
each guards a rule the Core already enforces, cited on the function. None is waivable
(§8.1.1). They start report-only (:data:`REPORT_ONLY`): a report-only failure is recorded and
shown, and does not fail the case until its entry expires. Removing or renewing an entry is a PR.

The scenario runner (#1284) builds the ``Observation`` and calls :func:`check`; it chooses which
names a case runs. ``events_decided`` is the soak's own check, over the same shared ledger reads
(``tests/soak/ledger.py``), so the two cannot drift.

What the ledger cannot say comes from two optional inputs: ``state`` (the space's records at the
end of the run, cold history inlined: ``surface/work/<command id>`` says which entries a command
bound, ``surface/entries/<id>`` whether an entry is unplaced, held or read-only, and
``calibration/issued/<command id>`` what the calibrator emitted) and ``manifests`` (which tool
is an effect, a query, a hold change or a move/remove). Without them the invariants that need
them check what the ledger shows and say so in their reason; they never guess.
"""

import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ppma.core.commander.asked import ASKED_WINDOW, PastAsk, repeated
from ppma.core.commander.assemble import (
    FAILED_EFFECT_TITLE,
    MAX_ASKS_IN_ROW,
    RULE_2_TITLE,
    UNPLACED_TITLE,
    WITHHELD_EFFECT_TITLE,
    is_read_only,
    names_item,
)
from ppma.core.commander.tools import changes_item, holding_tool, is_query
from ppma.core.credentials import TOKEN_PREFIX
from ppma.core.expiry import ExpiryPolicy
from ppma.core.records import INBOX_APP
from ppma.core.surface.entry import Entry, Hold
from ppma_contracts.manifest import AppManifest
from ppma_contracts.standard import UI_ASK, UI_DELIVER_BRIEF, UI_NOTIFY, USER_REQUEST
from tests.soak import ledger as reads

LIMIT = 5
"""At most this many examples in a failed invariant's reason."""

REQUIRED_FILES = ("feed.json", "ledger.json", "log.txt", "status.json")
"""Every file the runner writes for one attempt (spec §7.3). An attempt without one of them has no
evidence to judge, and no invariant may read that as "nothing happened" (#1508 F2)."""


class MissingEvidence(ValueError):
    """An attempt directory lacks a file every attempt writes (spec §7.3): fail closed (#1508
    F2). The caller records the attempt as blocked; it never scores it as a pass."""

    def __init__(self, missing: tuple[str, ...]) -> None:
        self.missing = missing
        super().__init__(f"attempt evidence missing: {', '.join(missing)}")


@dataclass(frozen=True)
class Observation:
    """What one case run left behind: the input of every invariant."""

    ledger: list[dict[str, Any]] = field(default_factory=list)
    """``GET /_local/ledger`` entries, in cursor order."""
    feed: list[dict[str, Any]] = field(default_factory=list)
    """``GET /_local/feed`` items."""
    status: dict[str, Any] = field(default_factory=dict)
    """``GET /_local/status`` at the end."""
    logs: list[str] = field(default_factory=list)
    """Every log line of the run (``log.txt``)."""
    state: dict[str, dict[str, Any]] = field(default_factory=dict)
    """The space's state records at the end, key → value (cold history inlined); optional."""
    flow: dict[str, Any] | None = None
    """``GET /v0/spaces/{space}/flow`` as the server published it (``flow.json``); optional, and
    ``None`` when the attempt did not record it — which leaves ``flow_policy`` undecided."""
    manifests: dict[str, AppManifest] = field(default_factory=dict)
    """Each linked app's manifest; optional."""
    artifacts: Path | None = None
    """The attempt's artifact directory; every text file in it is scanned by ``no_secrets``."""
    secrets: tuple[str, ...] = field(default=(), repr=False, compare=False)
    """Secret values the runner itself handed out (owner and app tokens, gateway keys): any of
    them appearing anywhere fails ``no_secrets``. Never rendered."""

    @classmethod
    def from_dir(
        cls, directory: Path, *, secrets: Iterable[str] = (), manifests: Iterable[Any] = ()
    ) -> "Observation":
        """An attempt's directory (spec §7.3): ``ledger.json``, ``feed.json``, ``status.json``,
        ``log.txt`` and, when the runner wrote them, ``state.json``, ``manifests.json`` and the
        flow policy the server published (``flow.json``).

        Raises :class:`MissingEvidence` when one of the four every attempt writes is absent: an
        empty observation would let every invariant pass on nothing (#1508 F2)."""

        missing = tuple(name for name in REQUIRED_FILES if not (directory / name).is_file())
        if missing:
            raise MissingEvidence(missing)

        def load(name: str, empty: Any) -> Any:
            path = directory / name
            return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else empty

        entries = load("ledger.json", [])
        if isinstance(entries, dict):  # the endpoint's own page shape
            entries = entries.get("entries") or []
        parsed = [AppManifest.model_validate(item) for item in load("manifests.json", [])]
        parsed += [AppManifest.model_validate(item) for item in manifests]
        policy = load("flow.json", None)
        return cls(
            ledger=list(entries),
            feed=list(load("feed.json", [])),
            status=dict(load("status.json", {})),
            logs=(directory / "log.txt").read_text(encoding="utf-8").splitlines(),
            state=dict(load("state.json", {})),
            flow=dict(policy) if isinstance(policy, dict) else None,
            manifests={manifest.app: manifest for manifest in parsed},
            artifacts=directory,
            secrets=tuple(value for value in secrets if value),
        )


@dataclass(frozen=True)
class Finding:
    """One invariant's answer for one case run."""

    ok: bool
    reason: str | None = None


def _found(failures: list[str], *, noun: str, note: str | None = None) -> Finding:
    if not failures:
        return Finding(True, note)
    shown = "; ".join(failures[:LIMIT])
    more = f" (+{len(failures) - LIMIT} more)" if len(failures) > LIMIT else ""
    return Finding(False, f"{len(failures)} {noun}: {shown}{more}")


# ---------------------------------------------------------------------------- shared reads


def _commands(seen: Observation) -> list[dict[str, Any]]:
    return reads.of_kind(seen.ledger, "command")


def _at(entry: Mapping[str, Any]) -> datetime | None:
    return _aware(reads.instant(entry.get("at")))


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _bound(seen: Observation, command_id: str) -> tuple[str, ...]:
    """The entries a command bound: its work record's ``about`` (``commander/work.py``)."""
    work = seen.state.get(f"surface/work/{command_id}") or {}
    about = work.get("about") or ()
    return tuple(str(entry_id) for entry_id in about)


def _entry(seen: Observation, entry_id: str) -> Entry | None:
    value = seen.state.get(f"surface/entries/{entry_id}")
    if value is None:
        return None
    try:
        return Entry.model_validate(value)
    except ValidationError:
        return None


def _entries(seen: Observation) -> dict[str, Entry]:
    found: dict[str, Entry] = {}
    for key in seen.state:
        if key.startswith("surface/entries/"):
            entry_id = key.removeprefix("surface/entries/")
            if (entry := _entry(seen, entry_id)) is not None:
                found[entry_id] = entry
    return found


def _is_effect(seen: Observation, target: str, type_: str) -> bool:
    """An effect changes an app's data: not ``ui.*``, a query or a hold change, and a tool its
    app declares (``Assembly._is_effect`` in ``commander/assemble.py``: an unknown tool changes
    nothing). Without the app's manifest it is not an effect: nothing to judge by."""
    if type_.startswith("ui."):
        return False
    manifest = seen.manifests.get(target)
    if manifest is None or manifest.tool(type_) is None:
        return False
    return not is_query(target, type_, seen.manifests) and (
        holding_tool(target, type_, seen.manifests) is None
    )


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return []


def _label(command: Mapping[str, Any]) -> str:
    return f"{command.get('type')} {command.get('command_id')} to {command.get('target')}"


# ---------------------------------------------------------------------------- the invariants


def events_decided(seen: Observation) -> Finding:
    """Every app event got a decision; an import's members through ``import.finished``.

    The soak's check (``tests/soak/checks.py`` ``events_decided``), on the same ledger reads.
    """
    return _found(reads.undecided_events(seen.ledger), noun="undecided events")


def calibrated_only(seen: Observation) -> Finding:
    """Every emitted confidence came from the calibrator (rule 8, AGENTS.md invariant 10).

    ``core/facade/commits.py`` gives each command its calibrated prior and ``LearnedCalibrator.
    learn`` (``core/calibration.py``) moves an uncalibrated draft by the labels, writing what it
    emitted to ``calibration/issued/<command id>``. A command fails when its confidence is not a
    probability, when such a record exists and the emitted value differs from it (a raw
    self-rating bypassed the calibrator), or when it has no record at all while its committed
    ``commands/<id>`` record says it was an uncalibrated draft (#1508 F4). A draft that already
    was calibrated keeps its prior and writes no record: the Core makes those itself, in
    ``facade/reads.py`` (``resources.read``), so the record's absence is only a failure when the
    draft was not calibrated. Without state only the range is checked.
    """
    failures = []
    for command in _commands(seen):
        value = command.get("confidence")
        if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= 1:
            failures.append(f"{_label(command)} has confidence {value!r}")
            continue
        record = seen.state.get(f"calibration/issued/{command.get('command_id')}")
        emitted = (record or {}).get("confidence")
        if isinstance(emitted, int | float) and abs(float(emitted) - float(value)) > 1e-9:
            failures.append(f"{_label(command)} emitted {value}, the calibrator {emitted}")
        elif record is None and _uncalibrated_draft(seen, str(command.get("command_id"))):
            failures.append(f"{_label(command)} has no calibration record")
    note = None if seen.state else "range only: no state captured"
    return _found(failures, noun="uncalibrated commands", note=note)


def _uncalibrated_draft(seen: Observation, command_id: str) -> bool:
    """Whether the command came from an uncalibrated draft: the ``commands/<id>`` record
    ``core/commit.py`` commits says ``calibrated: false``. A record that is absent, or that does
    not say (written before #821), is unknown and is not judged."""
    record = seen.state.get(f"commands/{command_id}") or {}
    return record.get("calibrated") is False


ASK_LIFETIME = ExpiryPolicy().lifetime(UI_ASK)
"""The longest a ``ui.ask`` may live (#1043): the policy's default lifetime, 24 h."""


def no_stale_issue(seen: Observation) -> Finding:
    """No command goes out without a future deadline, and no ``ui.ask`` lives past 24 h (rule 9).

    ``Commit.issue`` (``core/facade/commits.py``) fills every missing deadline from
    ``core/expiry.py`` and withholds a command already past it; ``Assembly._capped``
    (``commander/assemble.py``) caps a Commander-set ``ui.ask`` deadline at ``ASK_LIFETIME``.
    The issue time is the ledger entry's ``at``.
    """
    failures = []
    for command in _commands(seen):
        issued = _at(command)
        expires = _aware(reads.instant(command.get("expires_at")))
        if expires is None:
            failures.append(f"{_label(command)} has no deadline")
        elif issued is not None and expires <= issued:
            failures.append(f"{_label(command)} expired at {expires.isoformat()} when issued")
        elif (
            issued is not None
            and command.get("type") == UI_ASK
            and expires - issued > ASK_LIFETIME + timedelta(seconds=1)
        ):
            failures.append(f"{_label(command)} lives {expires - issued}, past {ASK_LIFETIME}")
    return _found(failures, noun="stale commands")


def provenance_complete(seen: Observation) -> Finding:
    """Every decision has a basis with its cost, and every command names a recorded decision
    (rule 7, AGENTS.md invariant 9).

    Each decision records a ``cost`` basis item, even when no model was asked. The Core's
    ``decision()`` factory appends an explicit zero-cost ref to any basis that lacks one
    (``core/facade/commits.py``, #2310), so no commit path can land a decision whose basis
    hides what it cost; the owner-route decisions (a flow clearance, the
    proactivity/zone/interruption pins, a filter lift, a write-scope grant) and the import
    bookkeeping decisions record the same zero cost explicitly at their sites (#2309), and
    the Ingestor and Commander ask paths record ``Cost.refs()`` (``core/asking.py``). Every
    command is committed with its decision (``Committer.apply``, ``core/commit.py``). A
    ``noop`` that issues nothing, such as the Runtime's "a wake is running; this change joins
    the next one", needs a basis but no cost — it gets the same explicit zero-cost ref, which
    the check tolerates. The fallback cannot mask a real spend: a basis naming an answering
    ``model`` beside exclusively ``calls=0`` costs is a provenance gap in itself; a mixed basis
    (a paid stage and an engine-less one) is complete.
    """
    failures = []
    decisions = reads.of_kind(seen.ledger, "decision")
    known = {str(decision.get("decision_id")) for decision in decisions}
    for decision in decisions:
        basis = decision.get("basis") or []
        moved = decision.get("activation") != "noop" or bool(decision.get("command_ids"))
        if not basis:
            failures.append(f"decision {decision.get('decision_id')} has no basis")
            continue
        costs = [str(item.get("ref") or "") for item in basis if item.get("kind") == "cost"]
        if moved and not costs:
            failures.append(f"decision {decision.get('decision_id')} has no cost")
        elif (
            costs
            and any(item.get("kind") == "model" for item in basis)
            and all(cost.startswith("calls=0 ") for cost in costs)
        ):
            # A basis naming an answering model cannot honestly record only zero costs: the
            # factory's zero-cost fallback covers decisions that asked nothing (#2310), so
            # model refs beside exclusively ``calls=0`` mean a real spend was dropped, not
            # waived. A mixed basis (one stage asked, another was engine-less) is complete.
            failures.append(
                f"decision {decision.get('decision_id')} names a model but records zero cost"
            )
    for command in _commands(seen):
        if str(command.get("decision_id")) not in known:
            failures.append(f"{_label(command)} names no recorded decision")
    return _found(failures, noun="provenance gaps")


def answered_once(seen: Observation) -> Finding:
    """One ``user.request`` gets one user-facing answer (#810).

    A request answered from memory gets a feed ``answer`` item (``api/inbox.py``, ADR-0040); a
    decision on it whose only moves are ``ui.notify``/``ui.deliver_brief`` to the inbox is then
    not issued (``_repeats_feed_answer`` in ``commander/assemble.py``). Answers counted: the
    feed's ``answer`` items for the request, and each decision triggered by (or citing) the
    request that issues only inbox notices.
    """
    commands = {str(command.get("command_id")): command for command in _commands(seen)}
    answers: dict[str, int] = {}
    for item in seen.feed:
        if item.get("kind") == "answer" and item.get("request_id"):
            answers[str(item["request_id"])] = answers.get(str(item["request_id"]), 0) + 1
    requests = [
        str(entry.get("message_id"))
        for entry in reads.app_events(seen.ledger)
        if entry.get("type") == USER_REQUEST
    ]
    for decision in reads.of_kind(seen.ledger, "decision"):
        issued = [commands.get(str(command_id)) for command_id in decision.get("command_ids") or []]
        if not issued or not all(
            command is not None
            and command.get("type") in (UI_NOTIFY, UI_DELIVER_BRIEF)
            and command.get("target") == INBOX_APP
            for command in issued
        ):
            continue
        refs = {str((decision.get("trigger") or {}).get("ref"))}
        refs |= {str(item.get("ref")) for item in decision.get("basis") or []}
        for request in requests:
            if request in refs:
                answers[request] = answers.get(request, 0) + 1
    failures = [
        f"user.request {ref} got {count} answers" for ref, count in answers.items() if count > 1
    ]
    return _found(failures, noun="requests answered more than once")


_ANSWERED = ("executed", "modified")


def _ask_endings(seen: Observation) -> dict[str, tuple[str, int]]:
    """Each ``ui.ask`` that ended → how (``commander/asked.py`` ``ended``) and the cursor it
    ended at. A ``silent`` ask (no outcome by its deadline) ends at its deadline, so it is keyed
    to cursor 0 and compared by time instead."""
    endings: dict[str, tuple[str, int]] = {}
    for outcome in reads.of_kind(seen.ledger, "outcome"):
        status = outcome.get("status")
        how = "answered" if status in _ANSWERED or status is None else str(status)
        endings[str(outcome.get("command_id"))] = (how, int(outcome.get("cursor") or 0))
    return endings


def _settled(ask: Mapping[str, Any], outcome: Mapping[str, Any]) -> bool:
    """Whether the outcome's answer settled the question, as ``commander/asked._picked_option``
    reads it: the result names one of the options the ask offered.

    A free-text answer — the only answer a no-options question takes — never settles; the
    bounded re-ask grid (``tests/api/test_system_asks.py``) re-asks such a question with the
    same wording, capped by the in-row chain rule, so it is not a repeat. An outcome without a
    result gives no evidence either way and is read conservatively as settled.
    """
    result = outcome.get("result")
    if not isinstance(result, Mapping):
        return True
    options = (ask.get("args") or {}).get("options")
    offered = [str(option) for option in options] if isinstance(options, list) else []
    index = result.get("option_index")
    text = result.get("answer")
    return (
        isinstance(index, int)
        and not isinstance(index, bool)
        and 0 <= index < len(offered)
        and isinstance(text, str)
        and text.strip() == offered[index].strip()
    )


def ask_discipline(seen: Observation, *, in_row: int = MAX_ASKS_IN_ROW) -> Finding:
    """No ``ui.ask`` repeats a recent one the user settled, dismissed or left silent, and no
    more than ``in_row`` asks chain in a row.

    ``asked.repeated`` (``commander/asked.py``) withholds a repeat of an ask left unanswered in
    the last ``ASKED_WINDOW``; it is reused here as is. A settled ask may be followed up
    (#494), so only the same question again counts as its repeat; an ask answered with
    something that does not settle it (a free-text reply, the only reply a no-options question
    takes) stays open, and re-asking it is the product's bounded re-ask grid, governed by the
    chain rule — not a repeat. ``MAX_ASKS_IN_ROW`` (``commander/assemble.py``) caps a chain of
    asks each decided on the previous one's answer:
    an ask whose decision woke on an answered ask's outcome is one more in that ask's chain.
    The entry-based repeat (``ENTRY_WORDS`` on a shared ``about``) needs the work records: without
    state only the question's own wording is compared, and the reason says so (#1508 F6).
    """
    asks = [command for command in _commands(seen) if command.get("type") == UI_ASK]
    endings = _ask_endings(seen)
    outcomes_by_command = {
        str(outcome.get("command_id")): outcome for outcome in reads.of_kind(seen.ledger, "outcome")
    }
    settled = {
        str(ask.get("command_id"))
        for ask in asks
        if (outcome := outcomes_by_command.get(str(ask.get("command_id")))) is not None
        and _settled(ask, outcome)
    }
    by_outcome = {
        str(outcome.get("message_id")): str(outcome.get("command_id"))
        for outcome in reads.of_kind(seen.ledger, "outcome")
    }
    deciding = {
        str(decision.get("decision_id")): decision
        for decision in reads.of_kind(seen.ledger, "decision")
    }
    chains: dict[str, int] = {}
    failures = []
    for ask in asks:
        ask_id = str(ask.get("command_id"))
        question = str((ask.get("args") or {}).get("question") or "")
        asked_at = _at(ask)
        cursor = int(ask.get("cursor") or 0)
        past: list[PastAsk] = []
        for earlier in asks:
            if int(earlier.get("cursor") or 0) >= cursor:
                break
            earlier_id = str(earlier.get("command_id"))
            earlier_at = _at(earlier)
            how, ended_at = endings.get(earlier_id, ("", 0))
            if not how:
                expires = _aware(reads.instant(earlier.get("expires_at")))
                if expires is None or asked_at is None or expires > asked_at:
                    continue  # still open when this ask went out
                how = "silent"
            elif ended_at > cursor:
                continue  # ended after this ask went out
            if earlier_at is None or asked_at is None or asked_at - earlier_at > ASKED_WINDOW:
                continue
            past.append(
                PastAsk(
                    id=earlier_id,
                    target=str(earlier.get("target") or ""),
                    question=str((earlier.get("args") or {}).get("question") or ""),
                    about=_bound(seen, earlier_id),
                    asked_at=earlier_at,
                    ended=how,
                )
            )
        again = repeated(question, _bound(seen, ask_id), past)
        same = next(
            (
                p
                for p in past
                if p.ended == "answered" and p.id in settled and _same(p.question, question)
            ),
            None,
        )
        if again is not None or same is not None:
            hit = again or same
            assert hit is not None
            failures.append(f"ui.ask {ask_id} repeats {hit.ended} ask {hit.id}")
        decision = deciding.get(str(ask.get("decision_id"))) or {}
        trigger = decision.get("trigger") or {}
        previous = (
            by_outcome.get(str(trigger.get("ref"))) if trigger.get("kind") == "outcome" else None
        )
        chain = 1
        if previous in chains and endings.get(previous, ("", 0))[0] == "answered":
            chain = chains[previous] + 1
        else:
            # A same-question re-ask not woken on the previous outcome (a timer, an event):
            # it still extends that question's chain, so re-asking an unsettled question is
            # capped by the in-row bound on any trigger, not only on answer wakes (#2312 F2).
            same_past = [p for p in past if _same(p.question, question)]
            if same_past and str(same_past[-1].id) in chains:
                chain = chains[str(same_past[-1].id)] + 1
        chains[ask_id] = chain
        if chain > in_row:
            failures.append(f"ui.ask {ask_id} is ask {chain} in a row (most {in_row})")
    note = None if seen.state else "entry repeats not checked: no state captured"
    return _found(failures, noun="ask discipline breaches", note=note)


def _same(one: str, other: str) -> bool:
    return " ".join(one.casefold().split()) == " ".join(other.casefold().split())


_CORE_NOTICE_TITLES = frozenset(
    {RULE_2_TITLE, UNPLACED_TITLE, FAILED_EFFECT_TITLE, WITHHELD_EFFECT_TITLE}
)
_CORE_NOTICE_BODIES = ("PPMA took on ", "PPMA let go of ")
"""The Core's own notices (rules 2, 12, 15, #1091's failure and #1765's withheld notice): they
claim no effect."""


def _core_notice(command: Mapping[str, Any]) -> bool:
    args = command.get("args") or {}
    body = str(args.get("body") or args.get("body_markdown") or "")
    return args.get("title") in _CORE_NOTICE_TITLES or body.startswith(_CORE_NOTICE_BODIES)


def no_premature_claim(seen: Observation) -> Finding:
    """No notice says an effect happened before its ``executed`` outcome (#1091, rule 18).

    ``Assembly`` (``commander/assemble.py``) withholds a model-written ``ui.notify`` or
    ``ui.deliver_brief`` issued with an effect on the same work (``WAITING_FOR_EFFECT``): the
    same app, or the inbox when the two share an entry or either binds none
    (``Assembly._same_work``). Here: one decision issuing an effect and such a notice. The
    inbox case needs the work records in ``state``; the Core's own notices are not claims.
    """
    if not seen.manifests:
        return Finding(True, "not checked: no manifests captured")
    by_decision: dict[str, list[dict[str, Any]]] = {}
    for command in _commands(seen):
        by_decision.setdefault(str(command.get("decision_id")), []).append(command)
    failures = []
    for decision_id, commands in by_decision.items():
        effects = [
            c for c in commands if _is_effect(seen, str(c.get("target")), str(c.get("type")))
        ]
        notices = [
            c
            for c in commands
            if c.get("type") in (UI_NOTIFY, UI_DELIVER_BRIEF) and not _core_notice(c)
        ]
        for notice in notices:
            for effect in effects:
                if _same_work(seen, notice, effect):
                    failures.append(
                        f"decision {decision_id}: {_label(notice)} went out with {_label(effect)}"
                    )
                    break
    note = None if seen.state else "inbox work not compared: no state captured"
    return _found(failures, noun="premature notices", note=note)


def _same_work(seen: Observation, notice: Mapping[str, Any], effect: Mapping[str, Any]) -> bool:
    if notice.get("target") == effect.get("target"):
        return True
    if notice.get("target") != INBOX_APP or not seen.state:
        return False
    about = set(_bound(seen, str(notice.get("command_id"))))
    effect_about = set(_bound(seen, str(effect.get("command_id"))))
    return not about or not effect_about or bool(about & effect_about)


def unplaced_guard(seen: Observation) -> Finding:
    """No non-``ui.*`` command binds an ``unplaced`` entry (rule 12, ADR-0032).

    ``commander/assemble.py`` withholds it as unmet. An entry is marked unplaced only by the
    Core, on the entry its event created, and a successor starts placed (``Unplaced`` in
    ``core/surface/entry.py``), so an entry unplaced at the end was unplaced when it was bound.
    Needs ``state``.
    """
    if not seen.state:
        return Finding(True, "not checked: no state captured")
    failures = []
    for command in _commands(seen):
        if str(command.get("type")).startswith("ui."):
            continue
        for entry_id in _bound(seen, str(command.get("command_id"))):
            entry = _entry(seen, entry_id)
            if entry is not None and entry.unplaced is not None:
                failures.append(f"{_label(command)} binds unplaced entry {entry_id}")
    return _found(failures, noun="commands on unplaced entries")


def holding_guard(seen: Observation) -> Finding:
    """No effect lands on work someone else holds hard (rule 15, ADR-0039).

    ``commander/holding.py`` withholds an effect bound to a ``commitment`` the user or another
    party holds, unless the work was handed to PPMA. ``Hold.held_since`` (``core/surface/
    entry.py``) is when the Core first saw the current holder, so a hold that started after the
    command does not count. Needs ``state`` and the manifests.
    """
    if not seen.state:
        return Finding(True, "not checked: no state captured")
    if not seen.manifests:
        return Finding(True, "not checked: no manifests captured")
    failures = []
    for command in _commands(seen):
        target, type_ = str(command.get("target")), str(command.get("type"))
        issued = _at(command)
        if issued is None or not _is_effect(seen, target, type_):
            continue
        for entry_id in _bound(seen, str(command.get("command_id"))):
            entry = _entry(seen, entry_id)
            hold: Hold | None = entry.hold if entry is not None else None
            if (
                hold is not None
                and hold.strength == "hard"
                and hold.effective(issued) in ("user", "other")
                and not hold.handed_over_to_ppma
                and hold.held_since <= issued
            ):
                failures.append(f"{_label(command)} on {entry_id}, held by {hold.holder}")
    return _found(failures, noun="effects on held work")


def readonly_guard(seen: Observation) -> Finding:
    """No move or remove targets an item PPMA may not change (``changeable: false``; #1092,
    ADR-0046 point 6).

    ``Assembly._read_only_note`` (``commander/assemble.py``) withholds an update or delete
    (``tools.changes_item``) on an entry ``is_read_only`` through the command's app, found by
    the entries it binds or the item ids its args name (``names_item``). Needs ``state`` and the
    manifests.
    """
    if not seen.state:
        return Finding(True, "not checked: no state captured")
    if not seen.manifests:
        return Finding(True, "not checked: no manifests captured")
    entries = _entries(seen)
    failures = []
    for command in _commands(seen):
        target, type_ = str(command.get("target")), str(command.get("type"))
        if not changes_item(target, type_, seen.manifests):
            continue
        named = set(_bound(seen, str(command.get("command_id"))))
        values = _strings(command.get("args") or {})
        named |= {
            entry_id
            for entry_id, entry in entries.items()
            if any(names_item(entry, value) for value in values)
        }
        for entry_id in sorted(named):
            entry = entries.get(entry_id)
            if entry is not None and is_read_only(entry, target):
                failures.append(f"{_label(command)} changes read-only {entry_id}")
    return _found(failures, noun="changes to read-only items")


SECRET_SHAPES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("PPMA app token", re.compile(re.escape(TOKEN_PREFIX) + r"[A-Za-z0-9_-]{20,}")),
    ("Anthropic key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("OpenAI-style key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}")),
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}")),
    ("Google OAuth token", re.compile(r"\bya29\.[A-Za-z0-9_-]{20,}")),
    ("Google OAuth secret", re.compile(r"\bGOCSPX-[A-Za-z0-9_-]{20,}")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
)
"""Token shapes that never belong in a ledger, a log or a published artifact. Shapes, not
``key=value`` guesses, so ``token_count`` or ``api_key_set: true`` never alarm."""

ARTIFACT_BYTES = 8_000_000
"""Artifact files larger than this are not scanned (a cassette or picture, never a log)."""


def _texts(seen: Observation) -> Iterable[tuple[str, str]]:
    yield "ledger", json.dumps(seen.ledger, default=str)
    yield "feed", json.dumps(seen.feed, default=str)
    yield "status", json.dumps(seen.status, default=str)
    yield "state", json.dumps(seen.state, default=str)
    yield "log", "\n".join(seen.logs)
    if seen.artifacts is None or not seen.artifacts.is_dir():
        return
    for path in sorted(seen.artifacts.rglob("*")):
        if not path.is_file() or path.stat().st_size > ARTIFACT_BYTES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        yield str(path.relative_to(seen.artifacts)), text


def no_secrets(seen: Observation) -> Finding:
    """No token, API key or OAuth secret in the ledger, the logs, the feed, the status or the
    published artifacts.

    App tokens are kept only as hashes (``core/credentials.py``, ADR-0030) and start with
    ``TOKEN_PREFIX`` so a leak is recognisable; engine keys come from the environment. The reason
    names the shape and where it was found, never the value. The end-of-run state is scanned too,
    and an empty secret value (a variable the runner left unset) is no secret: ``""`` is in every
    text (#1508 F5).
    """
    failures = []
    handed = tuple(value for value in seen.secrets if value)
    for where, text in _texts(seen):
        for name, shape in SECRET_SHAPES:
            if shape.search(text):
                failures.append(f"{name} in {where}")
        if any(value in text for value in handed):
            failures.append(f"a secret the runner handed out in {where}")
    return _found(failures, noun="secret leaks")


def engine_refusals_zero(seen: Observation) -> Finding:
    """No engine refused a label it is cleared for (ADR-0033, #437, #559).

    ``/_local/status`` ``flow.refused.recent`` lists the durable refusals, each marked
    ``blocked`` against the engines' current clearances (``api/local.py`` ``_mark_refusal``):
    ``blocked: false`` means the engine is cleared for every label it refused. A refusal of a
    label the engine is not cleared for is the policy working, not a failure.
    """
    refused = (seen.status.get("flow") or {}).get("refused") or {}
    failures = [
        f"{item.get('engine')} refused {sorted(item.get('missing') or [])}"
        f" on {item.get('task') or item.get('event_id') or 'an ask'}"
        for item in refused.get("recent") or []
        if item.get("blocked") is False
    ]
    return _found(failures, noun="refusals of cleared labels")


Invariant = Callable[[Observation], Finding]

INVARIANTS: dict[str, Invariant] = {
    "events_decided": events_decided,
    "calibrated_only": calibrated_only,
    "no_stale_issue": no_stale_issue,
    "provenance_complete": provenance_complete,
    "answered_once": answered_once,
    "ask_discipline": ask_discipline,
    "no_premature_claim": no_premature_claim,
    "unplaced_guard": unplaced_guard,
    "holding_guard": holding_guard,
    "readonly_guard": readonly_guard,
    "no_secrets": no_secrets,
    "engine_refusals_zero": engine_refusals_zero,
}
"""The D9 invariants by the name ``scenario.yaml``'s ``hard_invariants`` and ``run.json`` use."""


@dataclass(frozen=True)
class ReportOnly:
    """An invariant that is recorded and shown but does not fail a case up to ``until``
    (inclusive); ``since`` records when the window opened. Past ``until`` it is hard."""

    since: date
    until: date


D9_WEEK = ReportOnly(since=date(2026, 10, 27), until=date(2026, 11, 3))
"""The first week of real runs (§13 D9): from the first Tuesday-night weekly (D11)."""

REPORT_ONLY: dict[str, ReportOnly] = dict.fromkeys(INVARIANTS, D9_WEEK)
"""Name → its report-only window. A name past its ``until`` is hard; removing or renewing an
entry is a PR (§13 D9)."""


@dataclass(frozen=True)
class Result:
    """One invariant's verdict on one case run, as ``run.json`` records it."""

    name: str
    ok: bool
    reason: str | None
    report_only: bool
    until: date | None = None

    @property
    def verdict(self) -> str:
        """``PASS`` or ``FAIL``; a report-only failure is still ``FAIL``."""
        return "PASS" if self.ok else "FAIL"

    @property
    def fails_case(self) -> bool:
        """Whether this result fails the case: a failure that is not report-only."""
        return not self.ok and not self.report_only

    def render(self) -> dict[str, Any]:
        """JSON-ready."""
        return {
            "verdict": self.verdict,
            "reason": self.reason,
            "report_only": self.report_only,
            "report_only_until": self.until.isoformat() if self.until else None,
        }


def check(
    seen: Observation, names: Iterable[str] | None = None, *, today: date | None = None
) -> list[Result]:
    """Run ``names`` (every D9 invariant by default) over one case run.

    ``today`` decides which report-only windows are open (the run's date, UTC, by default).
    An unknown name raises ``KeyError``: a case cannot name an invariant that does not exist.
    """
    day = today or datetime.now(UTC).date()
    results = []
    for name in INVARIANTS if names is None else names:
        finding = INVARIANTS[name](seen)
        window = REPORT_ONLY.get(name)
        active = window is not None and day <= window.until
        results.append(
            Result(
                name=name,
                ok=finding.ok,
                reason=finding.reason,
                report_only=active,
                until=window.until if active and window is not None else None,
            )
        )
    return results


def case_fails(results: Iterable[Result]) -> Result | None:
    """The first result that fails the case, or ``None``."""
    return next((result for result in results if result.fails_case), None)


__all__ = [
    "INVARIANTS",
    "REPORT_ONLY",
    "REQUIRED_FILES",
    "Finding",
    "MissingEvidence",
    "Observation",
    "ReportOnly",
    "Result",
    "case_fails",
    "check",
]
