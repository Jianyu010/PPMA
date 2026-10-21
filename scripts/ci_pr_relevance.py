"""Merge-time PR applicability review after five merges or linked Issue changes (#924).

This module is read-only. A human maintainer adds `pr/still-relevant` *after* reviewing
the current PR against main and linked Issues. Merely running AI review or CI is not an
attestation. It is deliberately checked a second time immediately before merging.
"""

from __future__ import annotations

import os
import re
import urllib.error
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
DEPENDENCY = re.compile(r"(?im)^\s*(?:depends on|blocked by|parent(?: issue)?)\s*:\s*([^;\n]+)")
DEPENDENCY_REF = re.compile(r"(?:(?P<repo>[\w.-]+/[\w.-]+))?#(?P<number>\d+)")
MAX_DEPTH = 5
MAX_NODES = 32
MECHANICAL_LABEL_PREFIXES = ("status/", "source/", "agent/", "gate/", "pr/")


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


def _material(event: dict[str, Any]) -> bool:
    """Ignore mechanical Issue activity; requirement and lifecycle changes remain material."""
    kind = str(event.get("event") or "")
    if kind not in ISSUE_CHANGES:
        return False
    if kind in {"labeled", "unlabeled"}:
        name = str((event.get("label") or {}).get("name") or "")
        return bool(name) and not name.startswith(MECHANICAL_LABEL_PREFIXES)
    return True


def _dependencies(body: str, repo: str) -> tuple[set[int], bool]:
    """Only *declared* dependencies, never casual mentions or AI suggestions."""
    refs: set[int] = set()
    foreign = False
    for clause in DEPENDENCY.findall(body):
        for match in DEPENDENCY_REF.finditer(clause):
            target = match.group("repo")
            if target and target.casefold() != repo.casefold():
                foreign = True
            else:
                refs.add(int(match.group("number")))
    return refs, foreign


def _last_edited(gh: Reader, number: int, history: MergeHistory | None) -> str:
    """GraphQL's Issue.lastEditedAt detects body edits omitted by REST timeline events."""
    if history is not None and number in history.issue_edits:
        return history.issue_edits[number]
    owner, name = gh.repo.split("/", 1)
    query = (
        "query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,"
        "name:$name){issue(number:$number){lastEditedAt}}}"
    )
    data = (
        gh.call(
            "POST",
            f"{os.environ.get('GITHUB_API_URL', 'https://api.github.com')}/graphql",
            {"query": query, "variables": {"owner": owner, "name": name, "number": number}},
        )
        or {}
    )
    if data.get("errors"):
        raise ValueError("GraphQL Issue edit read failed")
    issue = ((data.get("data") or {}).get("repository") or {}).get("issue")
    if not isinstance(issue, dict) or "lastEditedAt" not in issue:
        raise ValueError("GraphQL Issue edit evidence missing")
    edited = str(issue.get("lastEditedAt") or "")
    if history is not None:
        history.issue_edits[number] = edited
    return edited


class MergeHistory:
    """A single bounded closed-PR snapshot shared by evaluations in one sweep.

    Do not use this cache for the final merge preflight: it must read fresh evidence.
    """

    def __init__(self, gh: Reader) -> None:
        self.gh = gh
        self.rows: list[dict[str, Any]] = []
        self.done = False
        self.requests = 0
        self.issue_edits: dict[int, str] = {}

    def count_after(self, after: str) -> int:
        while True:
            count = sum(bool(p.get("merged_at")) and str(p["merged_at"]) > after for p in self.rows)
            if count >= MERGE_THRESHOLD:
                return count
            if self.done or (self.rows and str(self.rows[-1].get("updated_at") or "") <= after):
                return count
            if self.requests >= 20:
                raise ValueError("merge history exceeds the bounded lookup")
            self.requests += 1
            rows = self.gh.call(
                "GET",
                f"/pulls?state=closed&base=main&sort=updated&direction=desc"
                f"&per_page=100&page={self.requests}",
            )
            if not isinstance(rows, list):
                raise TypeError("closed PR listing unavailable")
            self.rows.extend(rows)
            self.done = len(rows) < 100


def merged_after(gh: Reader, after: str) -> int:
    """Count merges, not PR ages; never trust eventually consistent search totals.

    The REST list is sorted by updated_at descending, so once an updated timestamp
    predates the checkpoint no later page can include a newer merge.
    """
    return MergeHistory(gh).count_after(after)


def relevance_problems(
    gh: Reader, pull: dict[str, Any], *, history: MergeHistory | None = None
) -> list[str]:
    """Missing/fresh human confirmation on an old PR, fail closed on missing evidence.

    A bad link or missing read blocks this PR, without aborting unrelated PRs.
    """
    created = str(pull.get("created_at") or "")
    if not created:
        return ["PR creation time could not be verified"]
    try:
        review_at = attestation_at(gh, pull)
    except (urllib.error.HTTPError, ValueError, KeyError, TypeError) as exc:
        return [f"relevance attestation evidence unavailable: {type(exc).__name__}"]
    since = review_at or created
    if ATTEST in {x.get("name") for x in pull.get("labels", [])} and not review_at:
        return [f"`{ATTEST}` has no maintainer attestation event"]
    if review_at:
        # A label from a previous head is not a reusable authorization for new code.
        sha = str((pull.get("head") or {}).get("sha") or "")
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            return ["PR head could not be verified for the relevance attestation"]
        try:
            commit = gh.call("GET", f"/commits/{sha}") or {}
            committed = str(((commit.get("commit") or {}).get("committer") or {}).get("date") or "")
        except (urllib.error.HTTPError, ValueError, KeyError, TypeError) as exc:
            return [f"PR head evidence unavailable: {type(exc).__name__}"]
        if not committed:
            return ["PR head commit time could not be verified"]
        if committed > review_at:
            return [f"PR head changed after the last `{ATTEST}` confirmation"]
        try:
            movements = gh.pages(f"/issues/{pull['number']}/timeline")
        except (urllib.error.HTTPError, ValueError, KeyError, TypeError) as exc:
            return [f"PR head history unavailable: {type(exc).__name__}"]
        if any(
            e.get("event") == "head_ref_force_pushed" and str(e.get("created_at") or "") > review_at
            for e in movements
        ):
            return [f"PR head was force-pushed after the last `{ATTEST}` confirmation"]
    issues = linked_issues(str(pull.get("body") or ""), gh.repo)
    queue = [(number, 0) for number in sorted(issues)]
    visited: set[int] = set()
    while queue:
        number, depth = queue.pop(0)
        if number in visited:
            continue
        if len(visited) >= MAX_NODES:
            return ["linked Issue dependency graph exceeds the safe node limit"]
        visited.add(number)
        try:
            issue = gh.call("GET", f"/issues/{number}") or {}
            # PR numbers share the Issue endpoint but are *not* Issue dependencies.
            if issue.get("pull_request"):
                continue
            if not issue.get("created_at"):
                return [f"linked Issue #{number} cannot be verified"]
            events = gh.pages(f"/issues/{number}/timeline")
        except (urllib.error.HTTPError, KeyError, ValueError, TypeError) as exc:
            return [f"linked Issue #{number} cannot be verified ({type(exc).__name__})"]
        if any(_material(e) and str(e.get("created_at") or "") > since for e in events):
            return [
                (
                    f"linked Issue #{number} changed since the last relevance review;"
                    f" a maintainer must renew `{ATTEST}`"
                )
            ]
        # GitHub's timeline does not expose every Issue body edit.  An Issue's
        # updated_at also moves on routine comments, so use lastEditedAt to avoid
        # repeatedly invalidating sibling PRs for mechanical progress reports.
        updated = str(issue.get("updated_at") or "")
        if not updated:
            return [f"linked Issue #{number} update evidence is missing"]
        if updated > since:
            try:
                edited = _last_edited(gh, number, history)
            except (urllib.error.HTTPError, KeyError, ValueError, TypeError) as exc:
                return [
                    f"linked Issue #{number} body-edit evidence unavailable ({type(exc).__name__})"
                ]
            if edited > since:
                return [
                    f"linked Issue #{number} requirements edited since the last relevance review"
                ]
        deps, foreign = _dependencies(str(issue.get("body") or ""), gh.repo)
        if foreign:
            return [f"Issue #{number} has an external dependency requiring manual verification"]
        if deps and depth >= MAX_DEPTH:
            return [f"Issue #{number} dependency chain exceeds the safe depth limit"]
        queue.extend((dep, depth + 1) for dep in sorted(deps - visited))
    try:
        count = (history or MergeHistory(gh)).count_after(since)
    except (urllib.error.HTTPError, KeyError, ValueError, TypeError) as exc:
        return [f"merge history could not be verified ({type(exc).__name__})"]
    if count >= MERGE_THRESHOLD:
        return [
            (
                f"{count}+ PRs merged since the last relevance review;"
                f" a maintainer must renew `{ATTEST}`"
            )
        ]
    return []
