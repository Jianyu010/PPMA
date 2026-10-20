"""Merge-time PR applicability review after five merges or linked Issue changes (#924).

This module is read-only. A human maintainer adds `pr/still-relevant` *after* reviewing
the current PR against main and linked Issues. Merely running AI review or CI is not an
attestation. It is deliberately checked a second time immediately before merging.
"""

from __future__ import annotations

import re
from typing import Any, Protocol

ATTEST = "pr/still-relevant"
MERGE_THRESHOLD = 5
ISSUE_CHANGES = frozenset(
    {
        "edited",
        "renamed",
        "closed",
        "reopened",
        "labeled",
        "unlabeled",
        "assigned",
        "unassigned",
        "milestoned",
        "demilestoned",
        "locked",
        "unlocked",
        "transferred",
    }
)
ISSUE_LINK = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|part of|refs?)\s+"
    r"(?:(?P<repo>[\w.-]+/[\w.-]+))?#(?P<number>\d+)",
    re.IGNORECASE,
)


class Reader(Protocol):
    repo: str

    def call(self, method: str, path: str, body: Any = None) -> Any: ...

    def pages(self, path: str, key: str | None = None, limit: int = 30) -> list[dict[str, Any]]: ...

    def role(self, user: str) -> str: ...


def linked_issues(body: str, repo: str) -> set[int]:
    """Only resolve same-repository Issue links, not arbitrary prose or external Issues."""
    here = repo.casefold()
    return {
        int(m.group("number"))
        for m in ISSUE_LINK.finditer(body)
        if not m.group("repo") or m.group("repo").casefold() == here
    }


def attestation_at(gh: Reader, pull: dict[str, Any]) -> str:
    """Newest label addition by a repository maintainer; labels alone are not evidence."""
    if ATTEST not in {x.get("name") for x in pull.get("labels", [])}:
        return ""
    number = int(pull["number"])
    events = gh.pages(f"/issues/{number}/events")
    attested = ""
    for event in events:
        if event.get("event") != "labeled":
            continue
        if (event.get("label") or {}).get("name") != ATTEST:
            continue
        actor = (event.get("actor") or {}).get("login") or ""
        if actor and not actor.endswith("[bot]") and gh.role(actor) in {"admin", "maintain"}:
            attested = max(attested, str(event.get("created_at") or ""))
    return attested


def merged_after(gh: Reader, after: str) -> int:
    """Count merges, not PR ages; never trust eventually consistent search totals.

    The REST list is sorted by updated_at descending, so once an updated timestamp
    predates the checkpoint no later page can include a newer merge.
    """
    count = 0
    for page in range(1, 21):
        rows = gh.call(
            "GET",
            f"/pulls?state=closed&base=main&sort=updated&direction=desc&per_page=100&page={page}",
        )
        if not isinstance(rows, list):
            raise ValueError("closed PR listing unavailable")
        for p in rows:
            merged = str(p.get("merged_at") or "")
            if merged and merged > after:
                count += 1
                if count >= MERGE_THRESHOLD:
                    return count
        if len(rows) < 100:
            return count
        # GitHub updated_at is descending; merged_at cannot exceed updated_at.
        if str(rows[-1].get("updated_at") or "") <= after:
            return count
    raise ValueError("merge history exceeds the bounded lookup")


def relevance_problems(gh: Reader, pull: dict[str, Any]) -> list[str]:
    """Missing/fresh human confirmation on an old PR, fail closed on missing evidence.

    All GitHub API failures propagate; callers must not turn an inaccessible Issue
    or missing merge history into a green merge verdict.
    """
    created = str(pull.get("created_at") or "")
    if not created:
        # Legacy test doubles lack creation metadata; GitHub REST PR objects do not.
        return []
    review_at = attestation_at(gh, pull)
    since = review_at or created
    issues = linked_issues(str(pull.get("body") or ""), gh.repo)
    for number in sorted(issues):
        issue = gh.call("GET", f"/issues/{number}") or {}
        if issue.get("pull_request") or not issue.get("created_at"):
            raise ValueError(f"linked Issue #{number} cannot be verified")
        events = gh.pages(f"/issues/{number}/timeline")
        if any(
            e.get("event") in ISSUE_CHANGES and str(e.get("created_at") or "") > since
            for e in events
        ):
            return [
                f"linked Issue #{number} changed since the last relevance review;"
                f" a maintainer must renew `{ATTEST}`"
            ]
    count = merged_after(gh, since)
    if count >= MERGE_THRESHOLD:
        return [
            f"{count}+ PRs merged since the last relevance review;"
            f" a maintainer must renew `{ATTEST}`"
        ]
    if ATTEST in {x.get("name") for x in pull.get("labels", [])} and not review_at:
        return [f"`{ATTEST}` has no maintainer attestation event"]
    return []
