"""Merge-time PR applicability review after twenty merges or linked Issue changes (#924).

This module is read-only. A current AI relevance review of the head, or a human maintainer's
`pr/still-relevant` label after reviewing the current PR against main and linked Issues, is an
attestation. It is deliberately checked a second time immediately before merging.
"""

from __future__ import annotations

import os
import re
import urllib.error
from typing import Any, Protocol

ATTEST = "pr/still-relevant"
MERGE_THRESHOLD = 20
AI_AUTHOR = "github-actions[bot]"
REVIEW_WORKFLOW = "opencode-review.yml"
REVIEW_MARKER = re.compile(r"<!--\s*opencode-review:sha=([0-9a-f]{40})\s*-->")
RELEVANCE = re.compile(
    r"<!--\s*opencode-review:relevance=(current|stale|unknown)"
    r" since=(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)\s*-->"
)
# Said by every problem an AI re-check can clear: the sweep asks for it, nobody adds a label.
RECHECK = "the OpenCode review re-checks it automatically"
STALE_VERDICT = "the OpenCode relevance re-check judged this PR stale"
MERGE_PROBLEM = re.compile(r"\d+\+ PRs merged since the last relevance review")
ISSUE_PROBLEM = re.compile(
    r"linked Issue #\d+ (?:changed|requirements edited) since the last relevance review"
)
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
# A task-list box: its state is the only part of the line a tick changes (#1671).
CHECKBOX = re.compile(r"(?m)^([ \t]*(?:[-*+]|\d+[.)])[ \t]+)\[(?: |x|X)\]")
MAX_EDITS = 100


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


def _relevance_reason(body: str) -> str:
    """The stale reason on the reviewer's Relevance line, trimmed to 200 characters."""
    for line in body.splitlines():
        if "may be stale:" in line:
            reason = line.split("may be stale:", 1)[1].strip().removesuffix("**").strip()
            return reason[:200]
    return ""


def _ai_attestation(
    gh: Reader, pull: dict[str, Any], runs: list[dict[str, Any]] | None = None
) -> tuple[str, str, str, str] | None:
    """``(verdict, run start, reason, submitted_at)`` of the newest decided AI verdict.

    The run start is the checkpoint a `current` verdict stands for; the submission is when the
    verdict existed, which a maintainer label must postdate to override a `stale` one.

    The review must be posted by the review bot for this head, carry the relevance marker, and
    have come from a successful ``pull_request_target`` run of main's review workflow while that
    run was going. Missing evidence is no attestation, never a pass. ``runs`` are the head's
    review runs when the caller already read them.
    """
    sha = str((pull.get("head") or {}).get("sha") or "")
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        return None
    try:
        reviews = gh.pages(f"/pulls/{int(pull['number'])}/reviews")
        if runs is None:
            runs = gh.pages(
                f"/actions/workflows/{REVIEW_WORKFLOW}/runs?event=pull_request_target&head_sha={sha}",
                key="workflow_runs",
                limit=3,
            )
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError, TypeError):
        return None
    candidates: list[tuple[str, str, str, str]] = []
    for review in reviews:
        if not isinstance(review, dict) or (review.get("user") or {}).get("login") != AI_AUTHOR:
            continue
        body = str(review.get("body") or "")
        found = RELEVANCE.findall(body)
        if sha not in REVIEW_MARKER.findall(body) or not found:
            continue
        verdict = found[-1][0]
        if verdict == "unknown":
            continue  # no judgement: it neither attests nor hides an earlier `stale`
        at = str(review.get("submitted_at") or "")
        started = [
            str(run.get("run_started_at") or "")
            for run in runs
            if run.get("event") == "pull_request_target"
            and run.get("head_sha") == sha
            and run.get("conclusion") == "success"
            and str(run.get("run_started_at") or "") <= at <= str(run.get("updated_at") or "")
        ]
        if started:
            # The verdict covers what the reviewer read, which was after its run started: the
            # run's start, not the review's submission, is the checkpoint it can stand for. Of
            # overlapping runs the earliest start is the safe one: a later one may not have
            # posted it (#1423).
            candidates.append((verdict, min(started), _relevance_reason(body), at))
    return max(candidates, key=lambda c: c[3]) if candidates else None


def checkpoint(
    gh: Reader,
    pull: dict[str, Any],
    history: MergeHistory | None = None,
    runs: list[dict[str, Any]] | None = None,
) -> str:
    """The ``since`` the relevance judgement starts from ("" when the PR time is unreadable).

    ``runs`` are the head's review runs when the caller already read them.
    """
    created = str(pull.get("created_at") or "")
    if not created:
        return ""
    try:
        label = attestation_at(gh, pull)
    except (urllib.error.HTTPError, ValueError, KeyError, TypeError):
        label = ""
    ai = _ai_attestation(gh, pull, runs)
    current = ai[1] if ai and ai[0] == "current" else ""
    return max(created, label, current)


def _stale_problem(reason: str) -> str:
    """The failing text naming the reviewer's own stale judgement."""
    return (
        f"{STALE_VERDICT}: {reason or 'no reason given'};"
        " update the PR to fit current main and push, or close it"
    )


def is_stale_verdict(problem: str) -> bool:
    """Whether the problem is the reviewer judging the PR stale: the gate fails, not waits."""
    return problem.startswith(STALE_VERDICT)


def is_recheckable(problem: str) -> bool:
    """Whether an AI relevance re-check can clear this problem.

    Only merge volume, linked Issue changes and linked Issue requirement edits qualify; evidence,
    verification and head-change failures do not.
    """
    if is_stale_verdict(problem):  # its reason is model text and may quote either pattern
        return False
    return bool(MERGE_PROBLEM.search(problem) or ISSUE_PROBLEM.search(problem))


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


def _graphql_issue(gh: Reader, number: int, selection: str) -> dict[str, Any]:
    """The repository's Issue ``number`` read with the GraphQL ``selection``, or raise.

    Only evidence is read here. A GraphQL error, a missing Issue or a missing field is no
    evidence, never a pass.
    """
    owner, name = gh.repo.split("/", 1)
    query = (
        "query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,"
        "name:$name){issue(number:$number){" + selection + "}}}"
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
        raise ValueError("GraphQL Issue read failed")
    issue = ((data.get("data") or {}).get("repository") or {}).get("issue")
    if not isinstance(issue, dict):
        raise ValueError("GraphQL Issue evidence missing")
    return issue


def _last_edited(gh: Reader, number: int, history: MergeHistory | None) -> str:
    """GraphQL's Issue.lastEditedAt detects body edits omitted by REST timeline events."""
    if history is not None and number in history.issue_edits:
        return history.issue_edits[number]
    issue = _graphql_issue(gh, number, "lastEditedAt")
    if "lastEditedAt" not in issue:
        raise ValueError("GraphQL Issue edit evidence missing")
    edited = str(issue.get("lastEditedAt") or "")
    if history is not None:
        history.issue_edits[number] = edited
    return edited


def _edit_snapshots(gh: Reader, number: int, history: MergeHistory | None) -> list[dict[str, Any]]:
    """The Issue's last ``MAX_EDITS`` body edits, newest first; each ``diff`` is the body after it.

    GraphQL keeps the whole body after every edit, which is the only way to tell a ticked box
    from an edited requirement: REST's timeline carries no Issue body edits at all (#1671).
    """
    if history is not None and number in history.issue_bodies:
        return history.issue_bodies[number]
    selected = f"userContentEdits(first:{MAX_EDITS}){{nodes{{editedAt deletedAt diff}}}}"
    edits = _graphql_issue(gh, number, selected).get("userContentEdits")
    if not isinstance(edits, dict) or not isinstance(edits.get("nodes"), list):
        raise ValueError("GraphQL Issue edit snapshots missing")
    nodes = edits["nodes"]
    if not all(
        isinstance(n, dict) and n.get("editedAt") and isinstance(n.get("diff"), str) for n in nodes
    ):
        raise ValueError("GraphQL Issue edit snapshots malformed")
    snapshots = sorted(nodes, key=lambda n: str(n["editedAt"]), reverse=True)
    if history is not None:
        history.issue_bodies[number] = snapshots
    return snapshots


def _unticked(body: str) -> str:
    """The body with every task-list box unticked, so a tick compares equal to no tick (#1671)."""
    return CHECKBOX.sub(r"\1[ ]", body)


def _checkbox_only(
    gh: Reader, number: int, since: str, body: str, history: MergeHistory | None
) -> bool:
    """Whether every Issue body edit since ``since`` ticked a box and changed nothing else.

    A tracker Issue is edited whenever a lane ticks one of its boxes, and each such edit sent
    every PR that links it back through the relevance review (#1671). The body the review saw is
    the newest snapshot strictly before ``since`` — one edit at the checkpoint second is ambiguous
    and counts as an edit to compare, not as the baseline — and it is compared with ``body``, the
    current body as REST returned it. Every edit in between is judged against the edit before it,
    not just the two endpoints: a requirement change that a later edit reverts still changed a
    requirement. Any gap — no such snapshot, a history that does not end at ``body``, a deleted
    edit, an unreadable body — is not checkbox-only, so the caller keeps its refusal (fail closed).
    """
    snapshots = _edit_snapshots(gh, number, history)
    if not snapshots:
        return False
    current = snapshots[0]
    baseline = next((e for e in snapshots if str(e["editedAt"]) < since), None)
    if baseline is None or str(current["editedAt"]) <= since:
        return False  # nothing proves the body at ``since``; ``lastEditedAt`` alone is not enough
    for edit in snapshots:
        if str(edit["editedAt"]) <= str(baseline["editedAt"]):
            break
        # A deleted edit leaves no snapshot of the body it produced.
        if edit.get("deletedAt"):
            return False
    if baseline.get("deletedAt"):
        return False
    now = _unticked(body)
    if _unticked(str(current["diff"])) != now:
        # GraphQL's history lags REST, or an edit it does not surface changed the body: the two
        # disagree, so the snapshots prove nothing about ``body``.
        return False
    # Walk the edits oldest first, each against the body it started from. Comparing only the
    # baseline with ``body`` would let a requirement edit that was later reverted pass as a tick.
    previous = _unticked(str(baseline["diff"]))
    since_baseline = [e for e in snapshots if str(e["editedAt"]) > str(baseline["editedAt"])]
    for edit in reversed(since_baseline):
        this = _unticked(str(edit["diff"]))
        if this != previous:
            return False
        previous = this
    return True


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
        self.issue_bodies: dict[int, list[dict[str, Any]]] = {}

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


def _head_problem(gh: Reader, pull: dict[str, Any], review_at: str) -> str:
    """Whether a maintainer label still covers the current head ("" when it does)."""
    sha = str((pull.get("head") or {}).get("sha") or "")
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        return "PR head could not be verified for the relevance attestation"
    try:
        commit = gh.call("GET", f"/commits/{sha}") or {}
        committed = str(((commit.get("commit") or {}).get("committer") or {}).get("date") or "")
    except (urllib.error.HTTPError, ValueError, KeyError, TypeError) as exc:
        return f"PR head evidence unavailable: {type(exc).__name__}"
    if not committed:
        return "PR head commit time could not be verified"
    if committed > review_at:
        return f"PR head changed after the last `{ATTEST}` confirmation"
    try:
        movements = gh.pages(f"/issues/{pull['number']}/timeline")
    except (urllib.error.HTTPError, ValueError, KeyError, TypeError) as exc:
        return f"PR head history unavailable: {type(exc).__name__}"
    if any(
        e.get("event") == "head_ref_force_pushed" and str(e.get("created_at") or "") > review_at
        for e in movements
    ):
        return f"PR head was force-pushed after the last `{ATTEST}` confirmation"
    return ""


def _staleness(gh: Reader, pull: dict[str, Any], since: str, history: MergeHistory | None) -> str:
    """The linked-Issue or merge-volume problem at ``since`` ("" when neither is stale)."""
    issues = linked_issues(str(pull.get("body") or ""), gh.repo)
    queue = [(number, 0) for number in sorted(issues)]
    visited: set[int] = set()
    while queue:
        number, depth = queue.pop(0)
        if number in visited:
            continue
        if len(visited) >= MAX_NODES:
            return "linked Issue dependency graph exceeds the safe node limit"
        visited.add(number)
        try:
            issue = gh.call("GET", f"/issues/{number}") or {}
            # PR numbers share the Issue endpoint but are *not* Issue dependencies.
            if issue.get("pull_request"):
                continue
            if not issue.get("created_at"):
                return f"linked Issue #{number} cannot be verified"
            events = gh.pages(f"/issues/{number}/timeline")
        except (urllib.error.HTTPError, KeyError, ValueError, TypeError) as exc:
            return f"linked Issue #{number} cannot be verified ({type(exc).__name__})"
        if any(_material(e) and str(e.get("created_at") or "") > since for e in events):
            return f"linked Issue #{number} changed since the last relevance review; {RECHECK}"
        # GitHub's timeline does not expose every Issue body edit.  An Issue's
        # updated_at also moves on routine comments, so use lastEditedAt to avoid
        # repeatedly invalidating sibling PRs for mechanical progress reports.
        updated = str(issue.get("updated_at") or "")
        if not updated:
            return f"linked Issue #{number} update evidence is missing"
        if updated > since:
            try:
                edited = _last_edited(gh, number, history)
                # A ticked box on a tracker Issue is progress, not a changed requirement.
                ticking = edited > since and _checkbox_only(
                    gh, number, since, str(issue.get("body") or ""), history
                )
            except (urllib.error.HTTPError, KeyError, ValueError, TypeError) as exc:
                return (
                    f"linked Issue #{number} body-edit evidence unavailable ({type(exc).__name__})"
                )
            if edited > since and not ticking:
                return f"linked Issue #{number} requirements edited since the last relevance review"
        deps, foreign = _dependencies(str(issue.get("body") or ""), gh.repo)
        if foreign:
            return f"Issue #{number} has an external dependency requiring manual verification"
        if deps and depth >= MAX_DEPTH:
            return f"Issue #{number} dependency chain exceeds the safe depth limit"
        queue.extend((dep, depth + 1) for dep in sorted(deps - visited))
    try:
        count = (history or MergeHistory(gh)).count_after(since)
    except (urllib.error.HTTPError, KeyError, ValueError, TypeError) as exc:
        return f"merge history could not be verified ({type(exc).__name__})"
    if count >= MERGE_THRESHOLD:
        return f"{count}+ PRs merged since the last relevance review; {RECHECK}"
    return ""


def relevance_problems(
    gh: Reader, pull: dict[str, Any], *, history: MergeHistory | None = None
) -> list[str]:
    """Missing/fresh confirmation on an old PR, fail closed on missing evidence.

    A bad link or missing read blocks this PR, without aborting unrelated PRs. The newest AI
    relevance verdict on the head is read for every PR: one that says stale fails the PR whatever
    the merge count, unless a maintainer label newer than it overrides it.
    """
    created = str(pull.get("created_at") or "")
    if not created:
        return ["PR creation time could not be verified"]
    try:
        # A label without a maintainer's `labeled` event neither attests nor blocks (#1027).
        review_at = attestation_at(gh, pull)
    except (urllib.error.HTTPError, ValueError, KeyError, TypeError) as exc:
        return [f"relevance attestation evidence unavailable: {type(exc).__name__}"]
    ai = _ai_attestation(gh, pull)
    current = ai[1] if ai and ai[0] == "current" else ""
    # A label overrides a stale verdict only once the verdict exists: its submission, not the
    # run start, else a label added while the re-check ran would cancel the verdict it awaited.
    if ai and ai[0] == "stale" and ai[3] > max(created, review_at):
        return [_stale_problem(ai[2])]
    if review_at:
        # A label from a previous head is not a reusable authorization for new code. An AI
        # attestation is bound to the head by its own marker, so this check is for the label.
        head = _head_problem(gh, pull, review_at)
        if head and not current > review_at:
            return [head]
    problem = _staleness(gh, pull, max(created, review_at, current), history)
    return [problem] if problem else []
