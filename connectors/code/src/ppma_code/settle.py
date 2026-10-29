"""Settle a work item's changes into one report (#1147): one intake per round of activity, not per
push, check run and bot review.

PPMA reads every event with model passes, and a pull request in an agent-driven repository moves
in rounds: a push, its checks, a bot review and its line comments arrive minutes apart, often
superseded minutes later. So the connector holds each item's changes (a GitHub issue or pull
request by its URL, a local worktree by its log) until the item has been quiet for ``QUIET``, or
for ``MAX_HOLD`` since the first held change, and then reports them as one event:

- a repeat a later change supersedes is dropped: an older ``*_updated``, an older check result (or
  one on a head the item has since moved past), an
  older review by the same reviewer (a comment-review by a comment-review, an approval or change
  request by an approval, change request or dismissal), an older branch switch;
- the new comments become one ``commented``;
- the most telling change (``RANK``) is the report's type, with the item's newest view, and
  the rest go in its ``also`` list, oldest first: at most ``MAX_ALSO``, the newest kept, with
  how many older ones were left out as ``also_omitted``, by type in ``also_omitted_types``
  (#1160, #1234); a change that is itself a settled report adds the omissions it already
  recorded (its own ``also`` items are not re-expanded).

What a user acts on goes out at once, with whatever the item had held: an item opened, merged,
closed or reopened, an assignment, a review request (``URGENT``). A single change is reported
unchanged. Pure: the app saves the held changes with the sensor state (``dump``/``load``).
"""

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from ppma_code.changes import Change
from ppma_code.manifest import APP

QUIET = timedelta(minutes=15)
"""How long an item must be still before its held changes are reported."""
MAX_HOLD = timedelta(minutes=60)
"""The longest a change is held, however busy its item stays."""
MAX_ALSO = 20
"""The most folded changes one report lists in ``also``, the newest kept."""
MAX_COMMENTS = 20
"""The most comments one ``commented`` carries, the newest kept (as ``changes`` reads them)."""

URGENT = frozenset(
    f"{APP}.{verb}"
    for verb in (
        "pr_opened",
        "pr_merged",
        "pr_closed",
        "pr_reopened",
        "issue_opened",
        "issue_closed",
        "issue_reopened",
        "assignees_changed",
        "review_requested",
    )
)
"""Changes reported at once, with whatever their item held."""

RANK = tuple(
    f"{APP}.{verb}"
    for verb in (
        "pr_merged",
        "pr_closed",
        "issue_closed",
        "pr_reopened",
        "issue_reopened",
        "pr_opened",
        "issue_opened",
        "checks_failed",
        "review_requested",
        "assignees_changed",
        "review_submitted",
        "commented",
        "checks_passed",
        "pr_updated",
        "issue_updated",
        "merged",
        "rebased",
        "pulled",
        "commit_made",
        "branch_switched",
    )
)
"""Which change names a report, most telling first; an unknown type ranks last."""

COMMON = frozenset(
    {
        "id",
        "repo",
        "number",
        "kind",
        "title",
        "url",
        "state",
        "author",
        "mine",
        "labels",
        "assignees",
        "assigned_to_me",
        "draft",
        "head",
        "checks",
        "worktree",
    }
)
"""The item's own view in a payload (manifest ``ITEM``/``LOCAL``); the rest is the change's."""

REPORT_KEYS = frozenset({"also", "also_omitted", "also_omitted_types"})
"""A settled report's bookkeeping, never a change's own fields: not copied into a parent
report's ``also`` item, and recomputed on a re-fold, the omissions it recorded carried
forward (#1234)."""

_STATES = URGENT - {f"{APP}.assignees_changed", f"{APP}.review_requested"}
"""Changes that carry the item's new state (opened, merged, closed, reopened)."""


def key_of(change: Change) -> str:
    """The item a change belongs to: a GitHub item's URL, or a local worktree."""
    payload = change.payload
    url = payload.get("url")
    if isinstance(url, str) and url:
        return url
    return f"local:{payload.get('repo')}:{payload.get('worktree')}"


@dataclass
class Held:
    """One item's held changes, and when (by the connector's clock) they arrived."""

    changes: list[Change]
    first_at: datetime
    last_at: datetime


@dataclass(frozen=True)
class Folded:
    """One report and the changes it dropped as superseded or merged (for the replay, #1147)."""

    report: Change
    dropped: tuple[Change, ...] = ()
    merged: tuple[Change, ...] = ()
    """``commented`` changes merged into the report's one ``commented``, besides the last."""
    omitted: tuple[Change, ...] = ()
    """Changes the ``also`` cap left out of the report, which ``also_omitted`` counts together
    with the omissions settled changes already recorded (#1160, #1234)."""


@dataclass
class Settler:
    """Holds each item's changes until it is quiet; :meth:`due` reports the settled ones."""

    quiet: timedelta = QUIET
    max_hold: timedelta = MAX_HOLD
    held: dict[str, Held] = field(default_factory=dict)

    def add(self, changes: Iterable[Change], now: datetime) -> None:
        """Hold ``changes``, each with its item."""
        for change in changes:
            key = key_of(change)
            entry = self.held.get(key)
            if entry is None:
                self.held[key] = Held([change], now, now)
            else:
                entry.changes.append(change)
                entry.last_at = now

    def due(self, now: datetime) -> list[Folded]:
        """Fold and release every item that is quiet, held too long, or holds an urgent change;
        the reports in the order they happened."""
        out: list[Folded] = []
        for key in list(self.held):
            entry = self.held[key]
            if (
                now - entry.last_at >= self.quiet
                or now - entry.first_at >= self.max_hold
                or any(change.type in URGENT for change in entry.changes)
            ):
                out.append(fold(entry.changes))
                del self.held[key]
        return sorted(out, key=lambda folded: folded.report.occurred_at)

    def dump(self) -> dict[str, Any]:
        return {
            key: {
                "first_at": entry.first_at.isoformat(),
                "last_at": entry.last_at.isoformat(),
                "changes": [_dump_change(change) for change in entry.changes],
            }
            for key, entry in self.held.items()
        }

    def load(self, raw: dict[str, Any]) -> None:
        self.held = {
            str(key): Held(
                [_load_change(change) for change in value["changes"]],
                datetime.fromisoformat(value["first_at"]),
                datetime.fromisoformat(value["last_at"]),
            )
            for key, value in raw.items()
        }


def fold(changes: Sequence[Change]) -> Folded:
    """One report for one item's changes, oldest first; see the module docstring."""
    kept, dropped, merged = _supersede(sorted(changes, key=lambda change: change.occurred_at))
    if len(kept) == 1:
        return Folded(kept[0], tuple(dropped), tuple(merged))
    _, lead = min(enumerate(kept), key=lambda pair: (*_rank(pair[1]), -pair[0]))  # newest wins
    newest = kept[-1]
    view = {k: v for k, v in newest.payload.items() if k in COMMON and _github(newest)}
    payload = {**{k: v for k, v in lead.payload.items() if k not in view}, **view}
    rest = [change for change in kept if change is not lead]
    for key in REPORT_KEYS:
        payload.pop(key, None)  # a re-folded settled report's list and counts are redone (#1234)
    payload["also"] = [_also(change) for change in rest[-MAX_ALSO:]]
    omitted = _omitted_types(kept, rest)
    if omitted:
        payload["also_omitted"] = sum(omitted.values())
        payload["also_omitted_types"] = dict(omitted)
    report = Change(lead.type, payload, newest.occurred_at, lead.causation_id)
    return Folded(report, tuple(dropped), tuple(merged), tuple(rest[:-MAX_ALSO]))


def _omitted_types(kept: Sequence[Change], rest: Sequence[Change]) -> Counter[str]:
    """The new report's omission counts by type: the cap's own left-outs from ``rest``, plus the
    omissions every kept settled change (the lead or one of ``rest``) already recorded — its own
    ``also`` items are not re-expanded, only its counts carry forward. A settled change without
    ``also_omitted_types`` (an older report) carries its count under ``"unknown"`` (#1234)."""
    omitted: Counter[str] = Counter()
    for change in rest[:-MAX_ALSO]:
        omitted[change.type] += 1
    for change in kept:
        recorded = change.payload.get("also_omitted", 0)
        if not recorded:
            continue
        types = change.payload.get("also_omitted_types")
        if isinstance(types, dict) and types:
            for type_, count in types.items():
                omitted[str(type_)] += int(count)
        else:
            omitted["unknown"] += int(recorded)
    return omitted


def _supersede(changes: list[Change]) -> tuple[list[Change], list[Change], list[Change]]:
    """The changes still telling something, oldest first; the ones a later change made stale;
    and the ``commented`` changes merged into the last one."""
    seen: set[object] = set()
    kept: list[Change] = []
    dropped: list[Change] = []
    states = any(change.type in _STATES for change in changes)
    head = changes[-1].payload.get("head") if changes else None
    for change in reversed(changes):
        slot = _slot(change)
        stale = slot is not None and slot in seen
        if slot == "checks" and change.payload.get("head") != head:
            stale = True  # a result on a head the item has moved past
        if change.type.endswith("_updated") and states:
            stale = True  # an opened/merged/closed report carries the newest view anyway
        if stale:
            dropped.append(change)
            continue
        if slot is not None:
            seen.add(slot)
        kept.append(change)
    kept.reverse()
    comments = [change for change in kept if change.type == f"{APP}.commented"]
    merged: list[Change] = []
    if len(comments) > 1:
        merged = comments[:-1]
        one = _merge_comments(comments)
        kept = [
            one if change is comments[-1] else change
            for change in kept
            if all(change is not c for c in comments[:-1])
        ]
    return kept, dropped, merged


def _slot(change: Change) -> object | None:
    """What a later change of the same item replaces: ``None`` when nothing does."""
    verb = change.type.split(".", 1)[1]
    if verb.endswith("_updated"):
        return "updated"
    if verb.startswith("checks_"):
        return "checks"
    if verb == "review_submitted":
        # a plain comment-review never stands in for an approval or a change request
        plain = change.payload.get("review") == "COMMENTED"
        return ("review", change.payload.get("reviewer"), plain)
    if verb == "branch_switched":
        return "branch"
    return None


def _merge_comments(comments: list[Change]) -> Change:
    last = comments[-1]
    texts = [c for change in comments for c in change.payload.get("comments", ())]
    payload = {k: v for k, v in last.payload.items() if k not in ("comments", "unread")}
    payload["new_comments"] = sum(int(change.payload.get("new_comments", 0)) for change in comments)
    if texts:
        payload["comments"] = texts[-MAX_COMMENTS:]
    if any(change.payload.get("unread") for change in comments):
        payload["unread"] = True
    return Change(last.type, payload, last.occurred_at, last.causation_id)


def _also(change: Change) -> dict[str, Any]:
    """A folded change: its type, time and own fields (the item's view is the report's); a
    settled report's ``also`` bookkeeping is not a field of the change it reports (#1234)."""
    item = COMMON if _github(change) else {"repo", "worktree"}
    own = {k: v for k, v in change.payload.items() if k not in item and k not in REPORT_KEYS}
    return {"type": change.type, "occurred_at": change.occurred_at.isoformat(), **own}


def _github(change: Change) -> bool:
    return "url" in change.payload


def _rank(change: Change) -> tuple[int, bool]:
    """How telling a change is (lower first): its type, then an approval or change request
    before a comment-review."""
    rank = RANK.index(change.type) if change.type in RANK else len(RANK)
    return rank, change.payload.get("review") == "COMMENTED"


def _dump_change(change: Change) -> dict[str, Any]:
    return {
        "type": change.type,
        "payload": change.payload,
        "occurred_at": change.occurred_at.isoformat(),
        "causation_id": change.causation_id,
    }


def _load_change(raw: dict[str, Any]) -> Change:
    payload = dict(raw["payload"])
    if payload.get("url") and "repo" in payload and "number" in payload and "id" not in payload:
        # A change this item held before #1279 names no item id (``dump`` from the previous
        # connector). Backfill it on load, so the fold still emits what ``ITEM`` requires (F3).
        payload["id"] = f"{payload['repo']}#{payload['number']}"
    return Change(
        str(raw["type"]),
        payload,
        datetime.fromisoformat(raw["occurred_at"]),
        raw.get("causation_id"),
    )
