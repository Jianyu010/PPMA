"""Turn two views of a GitHub item into the events PPMA hears (pure).

The search returns only items updated since the last poll, so each poll compares those items
with how the connector last saw them; items not returned stay as they were.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ppma_code.github import Item, text
from ppma_code.manifest import APP


@dataclass(frozen=True)
class Change:
    """One event to report."""

    type: str
    payload: dict[str, Any]
    occurred_at: datetime
    causation_id: str | None = None
    """The PPMA command that caused it (a claim's ``app.holder``, ADR-0039 point 3)."""


def payload(item: Item, login: str, **extra: Any) -> dict[str, Any]:
    """The common payload of a GitHub event (manifest ``ITEM``)."""
    body: dict[str, Any] = {
        # The item's own id (ADR-0046 point 2): PPMA keeps one entry per item and updates it as
        # the item moves, instead of one entry per event (#1279).
        "id": f"{item.repo}#{item.number}",
        "repo": item.repo,
        "number": item.number,
        "kind": item.kind,
        "title": item.title,
        "url": item.url,
        "state": item.state,
        "author": item.author,
        "mine": item.author == login,
    }
    if item.labels:
        # PPMA groups events by label (an intake filter may keep `nightly-failure`, #1116).
        body["labels"] = list(item.labels)
    if item.assignees is not None:
        body["assignees"] = list(item.assignees)
        body["assigned_to_me"] = login in item.assignees
    if item.kind == "pr":
        body.update({"draft": item.draft, "head": item.head, "checks": item.checks})
    return {**body, **extra}


def compare(
    before: Item | None,
    after: Item,
    login: str,
    now: datetime,
    *,
    new_since: str | None = None,
    comments: list[dict[str, Any]] | None = None,
    read: int = 0,
    unread: bool = False,
) -> list[Change]:
    """What changed from ``before`` (``None``: never seen) to ``after``.

    An item seen for the first time is ``*_opened`` only when it is open and was created at or
    after ``new_since`` (ISO time; ``None`` for history); otherwise ``*_updated``. ``comments``
    are the newest of the ``read`` comments others wrote since ``before`` (``GitHub.comments``;
    ``None``: not read, and the growth of the comment count is reported instead). ``unread``:
    reading them failed for good, so ``commented`` goes out with ``unread`` even when the count
    did not grow (a line comment moves no count).
    """
    kind = after.kind
    out: list[Change] = []
    # GitHub's own time when the item moved; a checks refresh (``updated_at`` unchanged) is now.
    moved = before is None or before.updated_at != after.updated_at
    at = _parse(after.updated_at) if moved else None
    at = now if at is None else at

    def add(verb: str, **extra: Any) -> None:
        out.append(Change(f"{APP}.{verb}", payload(after, login, **extra), at))

    if before is None:
        new = after.state == "open" and (new_since is None or after.created_at >= new_since)
        add(f"{kind}_opened" if new else f"{kind}_updated")
        if after.requested:
            add("review_requested")
        return out
    if before.state != after.state:
        verb = {"merged": "merged", "closed": "closed", "open": "reopened"}[after.state]
        add(f"{kind}_{verb}")
    elif (before.title, before.draft, before.head) != (after.title, after.draft, after.head):
        add(f"{kind}_updated")
    if after.requested and not before.requested:
        add("review_requested")
    if before.assignees is not None and after.assignees is not None:
        added = sorted(set(after.assignees) - set(before.assignees))
        removed = sorted(set(before.assignees) - set(after.assignees))
        if added or removed:
            add("assignees_changed", added=added, removed=removed)
    # A closed PR was read from its search hit, without reviews: on a reopen, its reviews are
    # first seen, not new.
    if before.state == "open":
        seen = {review_id: state for review_id, _, state in before.reviews}
        bodies = dict(after.review_text)
        for review_id, reviewer, state in after.reviews:  # new, or changed (e.g. DISMISSED)
            if seen.get(review_id) != state and reviewer != login:
                body, truncated = text(bodies.get(review_id))
                add(
                    "review_submitted",
                    reviewer=reviewer,
                    review=state,
                    review_id=review_id,
                    body=body,
                    truncated=truncated,
                )
    if after.checks != before.checks or (after.head != before.head and after.checks):
        if after.checks == "failing":
            add("checks_failed", failing=list(after.failing))
        elif after.checks == "passing":
            add("checks_passed")
    count = after.comments - before.comments if comments is None else read
    if comments:
        add("commented", new_comments=count, comments=comments)
    elif unread:
        add("commented", new_comments=max(count, 0), unread=True)
    elif count > 0:
        add("commented", new_comments=count)
    return out


def _parse(stamp: str) -> datetime | None:
    """A GitHub timestamp (``2026-10-19T08:00:00Z``), or ``None`` if it is not one."""
    try:
        moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None
