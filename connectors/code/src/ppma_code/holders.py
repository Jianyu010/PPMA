"""Who holds a GitHub issue or pull request, as one ``app.holder`` payload (ADR-0039; pure).

The mapping, first match wins (the ADR's example table):

- closed or merged: ``closed: true``;
- assigned to the user: ``user``, ``hard``; to someone else: ``other``, ``hard``, ``who``;
- PPMA's own account assigned (an issue or a pull request): ``ppma``, ``hard``, with the claim
  command as ``causation_id`` when PPMA's claim assigned it;
- a pull request with no assignee: its author holds it (``user``, ``other`` or ``ppma``);
- an open pull request that closes the issue: its author, as above;
- PPMA's own claim with the user's token (``status/claimed``): ``user``, ``hard``, with the
  claim command as ``causation_id``;
- ``status/claimed``: ``user``, ``hard``;
- a local branch or worktree named for it, or a comment of the user, in the last 24 h:
  ``user``, ``soft``, ``until`` 24 h after it;
- else ``none``.

``agent/ok`` sets ``offered`` on any row. A hard hold PPMA's claim did not make (the user or
someone else assigned) is reported without ``causation_id``, so the Core never reads it as PPMA's.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from ppma_code.changes import Change
from ppma_code.github import Item

CLAIMED = "status/claimed"
"""The claim label of LABELING.md: someone is working on this issue."""
OFFERED = "agent/ok"
"""The label by which the user hands an issue to agents (LABELING.md)."""
SOFT = timedelta(hours=24)
"""How long a branch move or a comment of the user counts as their working on it."""


@dataclass(frozen=True)
class Claim:
    """PPMA's claim on an issue: the claim command, how it was made, its marker comment."""

    command: str
    via: str
    """``label`` (the user's token: ``status/claimed`` and a marker comment) or ``assign``."""
    comment: int | None = None


def work(item: Item) -> str:
    """The work's URI (``code://github/owner/name/issues/7``; ``…/pulls/7`` for a PR)."""
    kind = "issues" if item.kind == "issue" else "pulls"
    return f"code://github/{item.repo}/{kind}/{item.number}"


def named_for(name: str, number: int) -> bool:
    """A branch or worktree is named for an issue when its last ``/`` part starts with the
    number (``fix/734-x``, ``claude/734-x``, ``734``, ``issue-734``, ``gh-734``, ``#734``)."""
    last = name.rsplit("/", 1)[-1]
    return re.match(rf"(?:issue-?|gh-?|#)?0*{number}(?:[-_]|$)", last, re.IGNORECASE) is not None


def last_activity(item: Item, activity: dict[str, dict[str, str]]) -> str:
    """When a local branch or worktree named for ``item`` last moved (ISO; ``""``: never).
    ``activity`` is repository → branch or worktree name → last move; a repository is named by
    its GitHub ``owner/name`` or, without a GitHub remote, by its folder."""
    names = {item.repo.lower(), item.repo.rsplit("/", 1)[-1].lower()}
    return max(
        [
            "",
            *(
                at
                for repo, moves in activity.items()
                if repo.lower() in names
                for name, at in moves.items()
                if named_for(name, item.number)
            ),
        ]
    )


def holder(
    item: Item,
    *,
    login: str,
    acting: str | None,
    claim: Claim | None,
    activity: str,
    now: datetime,
) -> tuple[dict[str, Any], str | None]:
    """The ``app.holder`` payload of ``item`` now, and the claim command that caused it."""
    base: dict[str, Any] = {"work": work(item), "title": item.title, "offered": False}
    if item.state != "open":
        return {**base, "holder": "none", "closed": True}, None
    base["offered"] = OFFERED in item.labels
    assignees = item.assignees or ()
    others = [a for a in assignees if a not in (login, acting)]
    if login in assignees:
        return {**base, "holder": "user"}, None
    if others:
        return {**base, "holder": "other", "who": ", ".join(others)}, None
    if acting is not None and acting in assignees:  # PPMA's own account, on a PR too
        cause = claim.command if claim is not None and claim.via == "assign" else None
        return {**base, "holder": "ppma"}, cause
    if item.kind == "pr":
        return _person(base, item.author, login, acting), None
    closers = sorted({author for _, author in item.closing})
    if closers:
        if login in closers:
            return {**base, "holder": "user"}, None
        theirs = [a for a in closers if a != acting]
        if theirs:
            return {**base, "holder": "other", "who": ", ".join(theirs)}, None
        return {**base, "holder": "ppma"}, None  # only PPMA's own pull requests close it
    if claim is not None and claim.via == "label" and CLAIMED in item.labels:
        return {**base, "holder": "user"}, claim.command  # the Core reads it as PPMA's
    if CLAIMED in item.labels:
        return {**base, "holder": "user"}, None
    last = max(activity, item.mine_at)
    if last:
        until = _parse(last) + SOFT
        if until > now:
            return {**base, "holder": "user", "strength": "soft", "until": until.isoformat()}, None
    return {**base, "holder": "none"}, None


def report(
    items: Mapping[str, Item],
    previous: Mapping[str, dict[str, Any]],
    *,
    login: str,
    acting: str | None,
    claims: Mapping[str, Claim],
    activity: dict[str, dict[str, str]],
    now: datetime,
) -> tuple[list[Change], dict[str, dict[str, Any]]]:
    """The ``app.holder`` changes since ``previous`` (item key → payload last reported), and
    the payloads to remember.

    Every open item gets one when its payload differs from the last report (the first report
    included); an item reported before and now closed gets ``closed: true`` once; an item first
    seen closed gets none, and one no longer watched is forgotten.
    """
    out: list[Change] = []
    held: dict[str, dict[str, Any]] = {}
    for key, item in items.items():
        if item.state != "open" and key not in previous:
            continue
        payload, cause = holder(
            item,
            login=login,
            acting=acting,
            claim=claims.get(key),
            activity=last_activity(item, activity),
            now=now,
        )
        held[key] = payload
        if previous.get(key) != payload:
            out.append(Change("app.holder", payload, now, causation_id=cause))
    return out, held


def track(
    previous: dict[str, dict[str, str]],
    local: list[Change],
    names: Mapping[str, str | None],
    now: datetime,
) -> dict[str, dict[str, str]]:
    """``previous`` activity with this poll's reflog changes, keeping only the last ``SOFT``.
    ``names`` maps a reflog's folder name to its GitHub ``owner/name`` (``None``: no remote)."""
    activity = {repo: dict(moves) for repo, moves in previous.items()}
    for change in local:
        folder = str(change.payload["repo"])
        at = change.occurred_at.isoformat()
        moves = activity.setdefault(names.get(folder) or folder, {})
        for name in (change.payload.get("branch"), change.payload.get("worktree")):
            if isinstance(name, str) and name != "main" and at > moves.get(name, ""):
                moves[name] = at
    recent = (now - SOFT).isoformat()
    kept = {r: {n: at for n, at in m.items() if at >= recent} for r, m in activity.items()}
    return {repo: moves for repo, moves in kept.items() if moves}


def _person(base: dict[str, Any], who: str, login: str, acting: str | None) -> dict[str, Any]:
    if who == login:
        return {**base, "holder": "user"}
    if who == acting:
        return {**base, "holder": "ppma"}
    return {**base, "holder": "other", "who": who}


def _parse(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))
