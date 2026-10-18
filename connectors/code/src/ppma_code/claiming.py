"""PPMA claims an issue, or lets it go (ADR-0039 point 6): the connector's only public writes.

``claim_issue`` with the user's token adds a comment carrying a hidden marker
(``<!-- ppma-claim command=<id> -->``) and the ``status/claimed`` label; with PPMA's own account
(an acting token, #126) it assigns that account. Then it reads the issue again and the earliest
claim wins: a marker comment, an assignment, or a ``status/claimed`` label added before PPMA's.
PPMA's claim, if it lost, is undone (its comment deleted, its assignment removed) and the command
is refused, naming who was first. ``release_claim`` removes only PPMA's own claim.
"""

import logging
import re
from collections.abc import Awaitable
from typing import Any
from urllib.parse import quote

from ppma_code.github import GitHub, GitHubError, labels
from ppma_code.holders import CLAIMED, Claim

MARKER = "<!-- ppma-claim command={command} -->"
_MARKER = re.compile(r"<!--\s*ppma-claim command=(\S+)\s*-->")
MAX_PAGES = 5
"""The newest pages (100 each) of comments and of issue events read to settle a race; both
list oldest first, and PPMA's own claim is among the newest."""

logger = logging.getLogger(__name__)


class Refused(Exception):
    """The tool will not do this; the message says why."""


class Claimer:
    """Claims with the user's token, or with PPMA's own account when an acting one is given."""

    def __init__(
        self, github: GitHub, acting: GitHub | None = None, acting_login: str | None = None
    ) -> None:
        self.github = github
        self.acting = acting if acting_login else None
        self.acting_login = acting_login if acting else None

    async def claim(self, repo: str, number: int, command: str, held: Claim | None) -> Claim:
        """Claim ``repo#number`` for PPMA, or raise :class:`Refused`; ``held`` is PPMA's claim
        on it already, if any (claiming again is then a no-op)."""
        hit = await self._open_issue(repo, number)
        assignees = {str(a["login"]) for a in hit.get("assignees") or ()}
        login = await self.github.me()
        if held is not None and (
            (held.via == "assign" and self.acting_login in assignees)
            or (held.via == "label" and CLAIMED in labels(hit))
        ):
            return held
        if login in assignees:
            raise Refused(f"You are assigned to {repo}#{number}; PPMA leaves it to you.")
        others = sorted(assignees - {self.acting_login or ""})
        if others:
            raise Refused(f"{repo}#{number} is assigned to {', '.join(others)}.")
        if self.acting is not None and self.acting_login in assignees:
            return Claim(command, "assign")  # PPMA's account holds it already: nothing to write
        if CLAIMED in labels(hit):
            raise Refused(f"{repo}#{number} is claimed already ({CLAIMED}).")
        base = f"/repos/{repo}/issues/{number}"
        since = ""  # when PPMA's claim comment was written (the user's token)
        if self.acting is not None:
            mine = Claim(command, "assign")
            await self._written(
                repo,
                number,
                mine,
                self.acting.call(
                    "POST", f"{base}/assignees", json={"assignees": [self.acting_login]}
                ),
            )
        else:
            body = f"PPMA is working on this issue.\n\n{MARKER.format(command=command)}"
            comment = await self.github.call("POST", f"{base}/comments", json={"body": body})
            mine = Claim(command, "label", int(comment["id"]))
            since = str(comment.get("created_at") or "")
            await self._written(
                repo,
                number,
                mine,
                self.github.call("POST", f"{base}/labels", json={"labels": [CLAIMED]}),
                since,
            )
        # a claim whose race cannot be settled is undone, like one whose write failed
        lost = await self._written(repo, number, mine, self._lost(repo, number, mine), since)
        if lost is not None:
            await self._undo(repo, number, mine)
            raise Refused(lost)
        return mine

    async def _written[T](
        self, repo: str, number: int, mine: Claim, step: Awaitable[T], since: str = ""
    ) -> T:
        """Run a step after the claim's first write; when it fails, undo what was written
        before raising, so no claim of PPMA's is left on the issue with no record of it (one
        nobody holds would beat every later claim, and release could not remove it). The
        label goes too, but only when it is PPMA's: added by the user's login at or after
        PPMA's comment (``since``); a rival's, or one that cannot be told, stays."""
        try:
            return await step
        except GitHubError:
            try:
                await self._undo(repo, number, mine)
                if mine.via == "label" and since and await self._label_is_ours(repo, number, since):
                    await _gone_ok(self.github.call("DELETE", _label_path(repo, number)))
            except GitHubError as exc:  # the first failure is the one to report
                logger.warning("Could not undo a failed claim on %s#%s (%s).", repo, number, exc)
            raise

    async def release(self, repo: str, number: int, held: Claim | None) -> None:
        """Remove PPMA's own claim (what is already gone is fine); raise :class:`Refused` when
        PPMA holds none."""
        if held is None:
            raise Refused(f"PPMA holds no claim on {repo}#{number}.")
        await self._undo(repo, number, held)
        if held.via == "label":
            hit = await self.github.issue(repo, number)
            if CLAIMED in labels(hit) and not hit.get("assignees"):
                # an assignee's own claim may share the label: then it stays
                await _gone_ok(self.github.call("DELETE", _label_path(repo, number)))

    async def _open_issue(self, repo: str, number: int) -> dict[str, Any]:
        try:
            hit = await self.github.issue(repo, number)
        except GitHubError as exc:
            raise Refused(str(exc)) from exc
        if "pull_request" in hit:
            raise Refused(f"{repo}#{number} is a pull request; only issues are claimed.")
        if hit.get("state") != "open":
            raise Refused(f"{repo}#{number} is closed.")
        return hit

    async def _lost(self, repo: str, number: int, mine: Claim) -> str | None:
        """Why PPMA's claim lost, read back after its write (``None``: PPMA was first).

        A tie goes against PPMA, so two claimers of one second both back off rather than both
        go ahead.
        """
        hit = await self.github.issue(repo, number)
        assignees = {str(a["login"]) for a in hit.get("assignees") or ()}
        events = await self.github.newest(f"/repos/{repo}/issues/{number}/events", MAX_PAGES)
        comments = await self.github.newest(f"/repos/{repo}/issues/{number}/comments", MAX_PAGES)
        claims: list[tuple[str, str]] = []  # (when, who), PPMA's own excluded
        ours = ""
        for comment in comments:
            marker = _MARKER.search(str(comment.get("body") or ""))
            if marker is None:
                continue
            when = str(comment["created_at"])
            if marker[1] == mine.command:
                ours = ours or when
            else:
                author = (comment.get("user") or {}).get("login", "someone")
                claims.append((when, f"another PPMA ({author})"))
        assigned: dict[str, str] = {}
        for event in events:
            if event.get("event") == "assigned":
                who = str((event.get("assignee") or {}).get("login", ""))
                assigned[who] = str(event.get("created_at", ""))
        labelled = _current_label(events)
        for who in assignees:
            if mine.via == "assign" and who == self.acting_login:
                ours = assigned.get(who, "")
            else:
                claims.append((assigned.get(who, ""), who))
        if mine.via == "assign" and self.acting_login not in assignees:
            return f"GitHub did not assign PPMA's account to {repo}#{number} (no access?)."
        if not ours:
            return f"PPMA's claim on {repo}#{number} is not on the issue."
        login = await self.github.me()
        if labelled is not None and CLAIMED in labels(hit):
            when, actor = labelled
            # PPMA's own label (the user's token, right after its comment) is no rival; one
            # before PPMA's comment is, and so is another actor's in the same second (a tie)
            if mine.via == "assign" or when < ours or (actor != login and when <= ours):
                claims.append((when, f"{actor or 'someone'} ({CLAIMED})"))
        earlier = sorted(c for c in claims if c[0] <= ours)
        return f"{earlier[0][1]} claimed {repo}#{number} first." if earlier else None

    async def _label_is_ours(self, repo: str, number: int, since: str) -> bool:
        events = await self.github.newest(f"/repos/{repo}/issues/{number}/events", MAX_PAGES)
        current = _current_label(events)
        login = await self.github.me()
        return current is not None and current[1] == login and current[0] >= since

    async def _undo(self, repo: str, number: int, mine: Claim) -> None:
        base = f"/repos/{repo}/issues/{number}"
        if mine.via == "assign" and self.acting is not None:
            await _gone_ok(
                self.acting.call(
                    "DELETE", f"{base}/assignees", json={"assignees": [self.acting_login]}
                )
            )
        if mine.comment is not None:
            await _gone_ok(
                self.github.call("DELETE", f"/repos/{repo}/issues/comments/{mine.comment}")
            )


def _current_label(events: list[dict[str, Any]]) -> tuple[str, str] | None:
    """When and by whom the current status/claimed label was added (the last ``labeled``
    event with no ``unlabeled`` after it); one added before and removed since is no claim."""
    current: tuple[str, str] | None = None
    for event in events:
        if (
            event.get("event") in ("labeled", "unlabeled")
            and (event.get("label") or {}).get("name") == CLAIMED
        ):
            when = str(event.get("created_at", ""))
            actor = str((event.get("actor") or {}).get("login", ""))
            current = (when, actor) if event.get("event") == "labeled" else None
    return current


def _label_path(repo: str, number: int) -> str:
    return f"/repos/{repo}/issues/{number}/labels/{quote(CLAIMED, '')}"


async def _gone_ok(call: Awaitable[Any]) -> None:
    """Run a delete; what is already gone (404, 410) is done."""
    try:
        await call
    except GitHubError as exc:
        if exc.status not in (404, 410):
            raise
