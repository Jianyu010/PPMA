"""PPMA claims an issue, or lets it go (ADR-0039 point 6): the connector's only public writes.

``claim_issue`` with the user's token adds a comment carrying a hidden marker
(``<!-- ppma-claim command=<id> -->``) and the ``status/claimed`` label; with PPMA's own account
(an acting token, #126) it assigns that account. Then it reads the issue again and the earliest
claim wins: a marker comment, an assignment, or a ``status/claimed`` label added before PPMA's.
PPMA's claim, if it lost, is undone (its comment deleted, its assignment removed) and the command
is refused, naming who was first. ``release_claim`` removes only PPMA's own claim.
"""

import re
from collections.abc import Awaitable
from typing import Any
from urllib.parse import quote

from ppma_code.github import GitHub, GitHubError, labels
from ppma_code.holders import CLAIMED, Claim

MARKER = "<!-- ppma-claim command={command} -->"
_MARKER = re.compile(r"<!--\s*ppma-claim command=(\S+)\s*-->")
MAX_PAGES = 5
"""Pages (100 each) of comments and of issue events read to settle a race."""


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
        if CLAIMED in labels(hit):
            raise Refused(f"{repo}#{number} is claimed already ({CLAIMED}).")
        base = f"/repos/{repo}/issues/{number}"
        if self.acting is not None:
            await self.acting.call(
                "POST", f"{base}/assignees", json={"assignees": [self.acting_login]}
            )
            mine = Claim(command, "assign")
        else:
            body = f"PPMA is working on this issue.\n\n{MARKER.format(command=command)}"
            comment = await self.github.call("POST", f"{base}/comments", json={"body": body})
            mine = Claim(command, "label", int(comment["id"]))
            await self.github.call("POST", f"{base}/labels", json={"labels": [CLAIMED]})
        lost = await self._lost(repo, number, mine)
        if lost is not None:
            await self._undo(repo, number, mine)
            raise Refused(lost)
        return mine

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
                await _gone_ok(
                    self.github.call(
                        "DELETE", f"/repos/{repo}/issues/{number}/labels/{quote(CLAIMED, '')}"
                    )
                )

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
        events = await self._pages(f"/repos/{repo}/issues/{number}/events")
        comments = await self._pages(f"/repos/{repo}/issues/{number}/comments")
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
        labelled = ""
        for event in events:
            when = str(event.get("created_at", ""))
            if event.get("event") == "assigned":
                assigned[str((event.get("assignee") or {}).get("login", ""))] = when
            elif (
                event.get("event") == "labeled"
                and (event.get("label") or {}).get("name") == CLAIMED
            ):
                labelled = when
        for who in assignees:
            if mine.via == "assign" and who == self.acting_login:
                ours = assigned.get(who, "")
            else:
                claims.append((assigned.get(who, ""), who))
        if mine.via == "assign" and self.acting_login not in assignees:
            return f"GitHub did not assign PPMA's account to {repo}#{number} (no access?)."
        if not ours:
            return f"PPMA's claim on {repo}#{number} is not on the issue."
        if CLAIMED in labels(hit) and labelled and (mine.via == "assign" or labelled < ours):
            claims.append((labelled, f"someone ({CLAIMED})"))
        earlier = sorted(c for c in claims if c[0] <= ours)
        return f"{earlier[0][1]} claimed {repo}#{number} first." if earlier else None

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

    async def _pages(self, path: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for page in range(1, MAX_PAGES + 1):
            batch = await self.github.call("GET", path, params={"per_page": 100, "page": page})
            out += batch
            if len(batch) < 100:
                break
        return out


async def _gone_ok(call: Awaitable[Any]) -> None:
    """Run a delete; what is already gone (404, 410) is done."""
    try:
        await call
    except GitHubError as exc:
        if exc.status not in (404, 410):
            raise
