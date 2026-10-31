"""Core rule 15 (ADR-0039 point 5): PPMA does not do work someone else holds.

A command, dispatch or plan effect step is bound to the ``commitment`` entries it names in
``about`` or ``premises`` and to every held work whose URI appears in its args, goal or context.
Each bound entry that carries a holder record is checked against the point 5 table:

====================  ===========================================================================
``ppma``              allowed
``user``, ``hard``    withheld, the holder named; after a hand-over, allowed through a claim
``user``, ``soft``    withheld until the user answers rule 15's ``ui.ask``; after a hand-over (a
                      yes included), allowed through a claim
``other``, ``hard``   withheld, the holder named; a hand-over does not change it
``other``, ``soft``   as ``none``
``none``/``unknown``  allowed through a claim when the app's ``take_open`` allows it (teammate,
                      the default) or after a hand-over; otherwise withheld
====================  ===========================================================================

"Through a claim" (point 6): when the app declares a ``holding: claim`` tool, the Core issues
it and holds the effect as unmet until its outcome, which wakes the Commander (the #252
mechanism); a pending or lost claim keeps it held. An app with no claim tool gets an internal
claim: the Core commits PPMA as the holder and tells the user it took the work. A claim whose
outcome the app could not report (``failed``) is not lost: it keeps its effect held, but only
until ``CLAIM_RETRY`` has passed, so a failing app is tried again rather than hammered or
believed (#2109).

A won claim no work uses is dropped work (point 6, #792): on the wake its outcome caused, when
the decision binds no command (a ``ui.*`` or a query included, but not a claim or release),
dispatch or plan (whatever its steps) to the claimed work, issued or withheld, and no
other open work or active plan hangs on it, the Core releases it. The effect the claim was for
was held by this rule and is not kept anywhere to start by itself: the decision on the outcome
wake is what PPMA does with the work, and silence there means none.

Claim and release commands, ``ui.*`` and queries (``effect: none``, ``resources.read``) are
never checked. A hold is a ``holder_hold`` basis ref, never a Core notice. Work PPMA set itself
that binds no held commitment is not touched: it runs exactly as before this rule.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from ppma.core.commander.tools import holding_tool, holding_tool_of, is_query
from ppma.core.decisions import BasisRef
from ppma.core.records import INBOX_APP, OWNER_SPACE
from ppma.core.surface.entry import Entry, Hold
from ppma.core.surface.holding import INTERNAL_PREFIX
from ppma_contracts.manifest import AppManifest, ToolHolding

TAKE_OPEN_PREFIX = "holding/take_open/"
"""Per space, ``holding/take_open/<app>``: the owner's pinned ``take_open`` (point 7)."""

TAKE_OPEN_DEFAULT = True
"""Teammate: PPMA may claim work nobody holds (point 7)."""

HOLD_REF = "holder_hold"
RULE_15_RATIONALE = "core rule 15: PPMA claims work before it acts on it"
CLAIM_RETRY = timedelta(minutes=15)
"""How long a claim the app never confirmed keeps its work held before PPMA tries again: long
enough that a failing app is not hammered on every wake, short enough that a transient failure
does not park the work (#2109)."""
RELEASE_RATIONALE = "core rule 15: PPMA lets go of work it no longer does"
ASK_OPTIONS = ("Yes, PPMA takes it", "No, leave it to me")
"""Rule 15's ask lists yes first (``ingestor.holding.YES_OPTION``)."""
CLAIM_CONFIDENCE = 0.5
"""A dispatch's or plan's claim: the uncalibrated default; the app's threshold decides."""
ENDED = frozenset({"failed", "stopped", "budget_exceeded", "cancelled"})
"""How a dispatch ends that releases the work it held: every mission outcome but ``completed``
(``DispatchOutcome``), and a cancelled run."""

type ChangeKind = Literal["claim", "internal", "release", "ask"]


@dataclass(frozen=True, slots=True)
class HoldChange:
    """A change to a holder record the facade commits with the decision.

    ``command`` is the index of the proposal's command that made it (a claim, a release, an
    ask); its id exists only at commit. A withheld command makes no change.
    """

    entry_id: str
    kind: ChangeKind
    command: int | None = None


@dataclass(frozen=True, slots=True)
class Wanted:
    """A command rule 15 wants the Core to issue."""

    entry_id: str
    target: str
    type: str
    args: dict[str, Any]
    confidence: float
    rationale: str
    kind: ChangeKind


def strings(value: Any) -> Iterable[str]:
    """Every string inside ``value`` (args, resources, plan step commands)."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from strings(item)


def names(work: str, text: str) -> bool:
    """Whether ``text`` names ``work``: the URI, not followed by more of a longer one
    (``…/issues/7`` is not named by ``…/issues/70`` or ``…/issues/7/files``)."""
    return re.search(re.escape(work) + r"(?![\w/-])", text) is not None


def work_in_words(entry: Entry) -> str:
    """What the user is working on, in words the user reads (#1048).

    The app's own title for the work (``what``, its holder report's) when the entry carries
    one; never the entry's claim text, which is PPMA's internal wording and may be jargon, and
    never the work URI, which is an identifier, not words.
    """
    what = entry.claim.data.get("what")
    work = entry.hold.work if entry.hold is not None else ""
    if not isinstance(what, str) or not what.strip() or what.strip() == work:
        return ""
    return what.strip()


def ask_question(entry: Entry, where: str) -> str:
    """Rule 15's ask, phrased from what the user is working on in plain words (#1048).

    The app's own title for the work when the entry carries one; otherwise a short generic
    phrasing (the entry's claim text is PPMA's internal wording, not the user's).
    """
    what = work_in_words(entry)
    if what:
        return f"You seem to be working on {what}. Shall PPMA take it?"
    return f"You seem to be working on something in {where}. Shall PPMA take it?"


def tell_target(space: str, app: str) -> str:
    """Where the Core tells the user about work: the PPMA inbox in the owner's space."""
    return INBOX_APP if space == OWNER_SPACE else app


def can_tell(space: str, app: str, type_: str, manifests: Mapping[str, AppManifest]) -> bool:
    """Whether ``tell_target`` shows ``type_``: the inbox always; an app only if it takes it."""
    if space == OWNER_SPACE:
        return True
    manifest = manifests.get(app)
    return manifest is not None and manifest.takes_ui(type_)


@dataclass
class Rule15:
    """Rule 15 over one wake's view: checks, and the claims, asks and notices it wants."""

    space: str
    entries: Mapping[str, Entry]
    manifests: Mapping[str, AppManifest]
    take_open: Mapping[str, bool]
    now: datetime
    refs: list[BasisRef] = field(default_factory=list)
    wanted: dict[str, Wanted] = field(default_factory=dict)
    internal: list[str] = field(default_factory=list)
    used: set[str] = field(default_factory=set)
    """Held commitments this wake's answer binds a command (not a claim or release), dispatch
    or plan to, whether issued or withheld."""
    claiming: set[str] = field(default_factory=set)
    """Claims already issued in this proposal, before their command ids exist."""

    def held(self) -> dict[str, Entry]:
        return {
            entry_id: entry
            for entry_id, entry in self.entries.items()
            if entry.active and entry.hold is not None
        }

    def exempt(self, target: str, type_: str) -> bool:
        """Telling, asking, reading, claiming and releasing are never checked."""
        return (
            type_.startswith("ui.")
            or is_query(target, type_, self.manifests)
            or holding_tool(target, type_, self.manifests) is not None
        )

    def bound(self, ids: Iterable[str], texts: Iterable[Any] = ()) -> list[str]:
        """The held commitments named by id or by work URI."""
        held = self.held()
        found = [entry_id for entry_id in dict.fromkeys(ids) if entry_id in held]
        text = list(strings(list(texts)))
        for entry_id, entry in held.items():
            assert entry.hold is not None
            if entry_id not in found and any(names(entry.hold.work, item) for item in text):
                found.append(entry_id)
        return found

    def check(self, bound: Iterable[str], *, confidence: float) -> str | None:
        """Rule 15's reason to withhold an effect bound to ``bound``, or ``None`` to allow it."""
        reasons = [
            reason
            for entry_id in bound
            if (reason := self._one(entry_id, confidence=confidence)) is not None
        ]
        return "; ".join(reasons) if reasons else None

    def _hold(self, entry_id: str, reason: str) -> str:
        work = self.entries[entry_id].hold
        assert work is not None
        text = f"withheld by core rule 15: {work.work} {reason}"
        self.refs.append(BasisRef(HOLD_REF, entry_id, text))
        return text

    def _one(self, entry_id: str, *, confidence: float) -> str | None:
        entry = self.entries[entry_id]
        hold = entry.hold
        assert hold is not None
        holder = hold.effective(self.now)
        handed = hold.handover is not None
        app = entry.source_app or ""
        if holder == "ppma":
            return None
        if holder == "other" and hold.strength == "hard":
            who = f" ({hold.who})" if hold.who else ""
            return self._hold(entry_id, f"is held by someone else{who}; it is theirs to do")
        if holder == "user" and not handed:
            if hold.strength == "hard":
                return self._hold(entry_id, "is held by the user; PPMA does not do it for them")
            if not can_tell(self.space, app, "ui.ask", self.manifests):
                return self._hold(
                    entry_id, f"looks like the user is on it, and {app} cannot ask them"
                )
            if hold.asked is None and hold.asked_for != hold.held_since:
                self._want_ask(entry_id, app)
                return self._hold(
                    entry_id, "looks like the user is on it; asked whether to take it"
                )
            return self._hold(entry_id, "looks like the user is on it; waiting for their answer")
        if not handed and not self.take_open.get(app, TAKE_OPEN_DEFAULT):
            return self._hold(entry_id, "is not handed to PPMA (take_open is off for this app)")
        if entry_id in self.claiming or hold.claim_state == "pending":
            return self._hold(entry_id, f"waits for the outcome of PPMA's claim {hold.claim}")
        if hold.claim_state == "lost":
            failure = f"; reported cause: {hold.claim_failure}" if hold.claim_failure else ""
            return self._hold(
                entry_id,
                f"was not won by PPMA's claim {hold.claim}{failure}; "
                "wait for the app's report or a new owner handover before claiming again",
            )
        if self._unsettled(hold):
            return self._hold(
                entry_id,
                f"waits for the app to settle PPMA's unconfirmed claim {hold.claim}",
            )
        tool = holding_tool_of(self.manifests.get(app), ToolHolding.CLAIM)
        if tool is None:
            if entry_id not in self.internal:
                self.internal.append(entry_id)
            return None
        if entry_id not in self.wanted:
            self.wanted[entry_id] = Wanted(
                entry_id,
                app,
                tool,
                {"work": hold.work},
                confidence,
                RULE_15_RATIONALE,
                "claim",
            )
        return self._hold(entry_id, f"is claimed first ({app}.{tool}); act on the claim's outcome")

    def _unsettled(self, hold: Hold) -> bool:
        """A claim whose outcome the app never reported, still waiting out ``CLAIM_RETRY``."""
        return (
            hold.claim is not None
            and hold.claim_state is None
            and hold.claimed_at is not None
            and self.now - hold.claimed_at < CLAIM_RETRY
        )

    def _want_ask(self, entry_id: str, app: str) -> None:
        entry = self.entries[entry_id]
        manifest = self.manifests.get(app)
        where = manifest.display_name if manifest is not None else app
        self.wanted.setdefault(
            entry_id,
            Wanted(
                entry_id,
                tell_target(self.space, app),
                "ui.ask",
                {
                    "question": ask_question(entry, where),
                    "options": list(ASK_OPTIONS),
                    "allow_free_text": False,
                },
                1.0,
                "core rule 15: work the user seems to be on is asked before it is taken",
                "ask",
            ),
        )

    def releases(self, work: Iterable[Any], released: Iterable[str]) -> list[Wanted | str]:
        """Releases owed for the work PPMA held on dispatches that ended failed or cancelled.

        A ``Wanted`` release command when the app declares a release tool, else the entry id
        (the Core lets go internally). ``released`` are entries a command already releases.
        """
        owed: list[Wanted | str] = []
        done = set(released)
        for record in work:
            if record.kind != "dispatch" or not isinstance(record.answer, Mapping):
                continue
            if str(record.answer.get("outcome", "")) not in ENDED:
                continue
            for entry_id in record.about:
                if entry_id not in done and (release := self._release(entry_id)) is not None:
                    done.add(entry_id)
                    owed.append(release)
        return owed

    def dropped(
        self,
        woke: Iterable[str],
        work: Mapping[str, Any],
        plans: Iterable[Any],
        released: Iterable[str],
    ) -> list[Wanted | str]:
        """Releases owed for claims won on this wake that no work uses (point 6, #792).

        ``woke`` are the wake's refs: a claim command's work record among them is the claim's
        outcome. Its won claim is released unless this answer bound an effect to the work
        (``used``), or other open work (a running dispatch, a command awaiting its outcome) or
        an active plan hangs on it. ``released`` are entries already released on this wake.
        """
        owed: list[Wanted | str] = []
        done = set(released) | self.used
        for ref in woke:
            record = work.get(ref)
            if record is None or record.kind != "command" or not record.finished:
                continue
            if holding_tool(record.target or "", record.type or "", self.manifests) is not (
                ToolHolding.CLAIM
            ):
                continue
            for entry_id in record.about:
                entry = self.entries.get(entry_id)
                hold = entry.hold if entry is not None else None
                if entry_id in done or hold is None or hold.claim != record.id:
                    continue
                if hold.claim_state != "won" or self._in_use(entry_id, record.id, work, plans):
                    continue
                if (release := self._release(entry_id)) is not None:
                    done.add(entry_id)
                    owed.append(release)
        return owed

    def _in_use(
        self, entry_id: str, claim: str, work: Mapping[str, Any], plans: Iterable[Any]
    ) -> bool:
        """Whether open work other than the claim itself, or an active plan, hangs on it: bound
        as rule 15 binds, by ``about`` or by the work's URI in a dispatch's goal or a plan step's
        args (a command's args are not kept on its work record, and none on this work can
        predate the claim: rule 15 withheld them until it was won)."""
        for record in work.values():
            if record.id == claim or record.finished:
                continue
            if record.kind == "command" and holding_tool(
                record.target or "", record.type or "", self.manifests
            ):
                continue
            if entry_id in self.bound(record.about, (record.goal or "",)):
                return True
        return any(
            plan.active
            and entry_id
            in self.bound(
                plan.about,
                [step.command.args for step in plan.steps if step.command is not None],
            )
            for plan in plans
        )

    def _release(self, entry_id: str) -> Wanted | str | None:
        """The release of PPMA's hold on ``entry_id``: a ``Wanted`` release command when the app
        declares a release tool, else the entry id (the Core lets go internally); ``None`` when
        PPMA holds nothing there."""
        entry = self.entries.get(entry_id)
        hold = entry.hold if entry is not None and entry.active else None
        if entry is None or hold is None or hold.holder != "ppma" or hold.claim is None:
            return None
        app = entry.source_app or ""
        tool = holding_tool_of(self.manifests.get(app), ToolHolding.RELEASE)
        if tool is None or hold.claim.startswith(INTERNAL_PREFIX):
            return entry_id
        return Wanted(entry_id, app, tool, {"work": hold.work}, 1.0, RELEASE_RATIONALE, "release")

    def released_by(self, target: str, type_: str, bound: Iterable[str]) -> list[str]:
        """The held entries a release command of the Commander's own lets go of."""
        if holding_tool(target, type_, self.manifests) is not ToolHolding.RELEASE:
            return []
        return [
            entry_id
            for entry_id in bound
            if (hold := (entry := self.entries[entry_id]).hold) is not None
            and entry.source_app == target
            # only PPMA's own hold: a release never erases the user's or someone else's
            and hold.holder == "ppma"
            and hold.claim is not None
        ]

    def claimed_by(self, target: str, type_: str, bound: Iterable[str]) -> list[str]:
        """The held entries a claim command of the Commander's own takes."""
        if holding_tool(target, type_, self.manifests) is not ToolHolding.CLAIM:
            return []
        return [
            entry_id
            for entry_id in bound
            if (entry := self.entries[entry_id]).hold is not None and entry.source_app == target
        ]

    def repeat_claim(self, target: str, type_: str, bound: Iterable[str]) -> str | None:
        """Do not replace a pending or successful claim with another model proposal."""
        for entry_id in self.claimed_by(target, type_, bound):
            hold = self.entries[entry_id].hold
            assert hold is not None
            if hold.effective(self.now) == "ppma":
                return (
                    f"already held by PPMA: {hold.work}; continue the work without claiming again"
                )
            if entry_id in self.claiming or hold.claim_state == "pending":
                return f"claim already pending for {hold.work}; wait for its outcome"
            if self._unsettled(hold):
                return (
                    f"PPMA's claim on {hold.work} is unsettled; wait for the app's answer "
                    "without claiming again"
                )
            if hold.claim_state == "lost":
                # A refused outcome is not a fresh hand-over: rule 15 withholds the work and
                # this path must not let a model proposal retry the claim the user has not
                # asked for again (#2165 review F4). A hand-over clears the state here.
                return (
                    f"claim {hold.claim} was not won; wait for the app's report or a new owner "
                    "handover before claiming again"
                )
        return None


def fire_hold(
    rule: Rule15, about: Iterable[str], target: str, type_: str, args: Mapping[str, Any]
) -> str | None:
    """Rule 15 for a plan's effect step as it fires, with no model call: the reason it is held,
    or ``None``. Firing can neither claim nor ask, so a step whose work PPMA does not hold now
    (it would need a claim, an internal claim or the user's answer) is held for a decision."""
    if rule.exempt(target, type_):
        return None
    bound = rule.bound(about, (dict(args),))
    reason = rule.check(bound, confidence=CLAIM_CONFIDENCE)
    if reason is None and (rule.wanted or rule.internal):
        reason = "withheld by core rule 15: the work must be claimed first; decide again"
        rule.refs.extend(BasisRef(HOLD_REF, entry_id, reason) for entry_id in rule.internal)
    return reason


def no_release_notice(entry: Entry) -> str:
    """The Core's one notice when it let go of work whose app has no release tool."""
    work = entry.hold.work if entry.hold is not None else entry.claim.text
    return (
        f"PPMA let go of {entry.claim.text} ({work}). {entry.source_app} has no way for PPMA to "
        "remove its claim there: please remove it by hand."
    )


def taken_notice(entry: Entry) -> str:
    """The Core's notice when it took work in an app that has no claim tool."""
    return f"PPMA took on {entry.claim.text} ({entry.hold.work if entry.hold else ''})."


__all__ = [
    "HOLD_REF",
    "TAKE_OPEN_DEFAULT",
    "TAKE_OPEN_PREFIX",
    "HoldChange",
    "Rule15",
    "Wanted",
    "ask_question",
    "fire_hold",
    "no_release_notice",
    "taken_notice",
    "tell_target",
    "work_in_words",
]
