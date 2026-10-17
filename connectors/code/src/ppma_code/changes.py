"""Turn two views of a GitHub item into the events PPMA hears (pure).

The search returns only items updated since the last poll, so each poll compares those items
with how the connector last saw them; items not returned stay as they were.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ppma_code.github import Item
from ppma_code.manifest import APP


@dataclass(frozen=True)
class Change:
    """One event to report."""

    type: str
    payload: dict[str, Any]
    occurred_at: datetime


def payload(item: Item, login: str, **extra: Any) -> dict[str, Any]:
    """The common payload of a GitHub event (manifest ``ITEM``)."""
    body: dict[str, Any] = {
        "repo": item.repo,
        "number": item.number,
        "kind": item.kind,
        "title": item.title,
        "url": item.url,
        "state": item.state,
        "author": item.author,
        "mine": item.author == login,
    }
    if item.kind == "pr":
        body.update({"draft": item.draft, "head": item.head, "checks": item.checks})
    return {**body, **extra}


def compare(
    before: Item | None, after: Item, login: str, now: datetime, *, new_since: str | None = None
) -> list[Change]:
    """What changed from ``before`` (``None``: never seen) to ``after``.

    An item seen for the first time is ``*_opened`` only when it is open and was created at or
    after ``new_since`` (ISO time; ``None`` for history); otherwise ``*_updated``.
    """
    kind = after.kind
    out: list[Change] = []

    def add(verb: str, **extra: Any) -> None:
        out.append(Change(f"{APP}.{verb}", payload(after, login, **extra), now))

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
    seen = {review[0] for review in before.reviews}
    for review_id, reviewer, state in after.reviews:
        if review_id not in seen and reviewer != login:
            add("review_submitted", reviewer=reviewer, review=state)
    if after.checks != before.checks or (after.head != before.head and after.checks):
        if after.checks == "failing":
            add("checks_failed", failing=list(after.failing))
        elif after.checks == "passing":
            add("checks_passed")
    if after.comments > before.comments:
        add("commented", new_comments=after.comments - before.comments)
    return out
