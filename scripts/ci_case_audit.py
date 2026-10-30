"""Audit that every bug fixed this week produced a regression case (#2104).

The standard (§11.3) expects a bug fix to add or widen a scenario case; the PR gate only checks
the declaration at merge time and is report-only. This weekly, read-only audit reads the merged
record instead: every `type/bug` issue from `source/user` or `source/nightly` that closed in the
window, the merged PR that fixed it, its `Use cases:` declaration, and the scenario tree diff.

Each bug is classified `added`, `updated`, `waiver`, `missing` or `not-yet-merged`; docs-only
fixes, dependency bumps and reverts are recorded as explicit exclusions. A `missing` entry older
than 14 days files one `source/weekly` issue with `status/needs-info`. The report is published as
one idempotent comment per week on the pinned reservoir index (#1370), which this script never
closes and reopens if it is found closed.

An API failure is `BLOCKED`, never an empty report: the caller must not read a failed fetch as
"no bugs this week". This audit never labels, merges, closes or blocks anything else.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import urllib.error
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from scripts.ci_autolabel import GitHub
from scripts.ci_hygiene import (
    CLOSING_REF,
    USE_CASES_LINE,
    declared_fixture,
    reason_is_meaningful,
    use_case_declaration,
)

MARKER = "<!-- ppma-case-audit: "
MISSING_MARKER = "<!-- ppma-case-audit-missing: "
WINDOW = re.compile(r"Window: `([^`]+)` → `([^`]+)`")
INDEX_ISSUE = 1370
ESCALATION_LABEL = "source/weekly"
NEEDS_INFO = "status/needs-info"
ESCALATE_AFTER = timedelta(days=14)
MAINTAINERS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
CASE_PATH = re.compile(r"^tests/scenarios/([^/]+)/cases/([^/]+)/case\.yaml$")
FIXTURE_PATH = re.compile(r"^tests/scenarios/([^/]+)/cases/([^/]+)/fixtures/(.+)$")
REFERENCES = re.compile(r"#(\d+)\b")
ROOT_DOCS = frozenset({"README.md", "CHANGELOG.md", "ARCHITECTURE.md", "AGENTS.md", "CLAUDE.md"})
DEPENDENCY = frozenset({"uv.lock", "pyproject.toml", "package-lock.json"})
CLASSIFICATIONS = ("added", "updated", "waiver", "missing", "not-yet-merged", "excluded")


class Api(Protocol):
    """The one REST call this audit needs, so a test can stand in without a socket."""

    repo: str

    def call(self, method: str, path: str, body: Any = None) -> Any:
        """One REST call; returns parsed JSON (None for an empty body)."""


def parse_time(value: str) -> datetime:
    """GitHub's ISO timestamps, with or without the trailing ``Z``."""
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def declaration(body: str) -> tuple[str, str] | None:
    """The gate's own parse of the single ``Use cases:`` line, as ``(kind, detail)``.

    The audit must agree with the merge gate about what a declaration says, so it delegates to
    ``ci_hygiene`` rather than keeping a second, drifting grammar.
    """
    kind, problem = use_case_declaration(body)
    match = USE_CASES_LINE.search(body or "")
    if kind is None or problem is not None or match is None:
        return None
    value = match.group(1).strip()
    waiver = re.fullmatch(r"not needed\s*,\s*because\s+(.+)", value, re.IGNORECASE)
    if kind == "not needed":
        return ("not needed", waiver.group(1).strip() if waiver else "")
    cases = re.fullmatch(r"(?:added|updated)\s+(.+)", value, re.IGNORECASE)
    return kind, cases.group(1).strip() if cases else ""


def waiver_reason(detail: str) -> str | None:
    """The reason after ``because``; the gate's own placeholder rules decide if it counts."""
    reason = detail.strip(" ,:;")
    return reason if reason_is_meaningful(reason) else None


def _names(issue: dict[str, Any]) -> set[str]:
    labels = issue.get("labels")
    if not isinstance(labels, list):
        return set()
    return {str(item.get("name")) for item in labels if isinstance(item, dict)}


def _docs_only(files: Sequence[dict[str, Any]]) -> bool:
    for item in files:
        name = str(item.get("filename") or "")
        if name.startswith("docs/") or name in ROOT_DOCS:
            continue
        return False
    return bool(files)


def _dependency_bump(files: Sequence[dict[str, Any]]) -> bool:
    names = {str(item.get("filename") or "") for item in files}
    return bool(names) and names <= DEPENDENCY and "uv.lock" in names


def _is_revert(pr: dict[str, Any]) -> bool:
    title = str(pr.get("title") or "")
    body = str(pr.get("body") or "")
    return title.startswith("Revert ") or "This reverts commit " in body


def _case_change(files: Sequence[dict[str, Any]]) -> tuple[str | None, str | None]:
    """``("added" | "updated", "scenario/case")`` from a merged PR's file list.

    Only a case's own ``case.yaml`` or one of its declared fixtures counts, as in the gate's
    ``_scenario_case_change``: a scenario.yaml, a README or an undeclared stray file under
    ``tests/scenarios/`` proves no regression case.
    """
    added: str | None = None
    updated: str | None = None
    for item in files:
        name = str(item.get("filename") or "")
        status = str(item.get("status") or "")
        if status == "removed":
            continue
        match = CASE_PATH.match(name)
        if match is not None:
            identity = f"{match.group(1)}/{match.group(2)}"
            if status == "added" and added is None:
                added = identity
            elif updated is None:
                updated = identity
            continue
        fixture = FIXTURE_PATH.match(name)
        if fixture is not None and updated is None:
            updated = f"{fixture.group(1)}/{fixture.group(2)}"
    if added is not None:
        return "added", added
    if updated is not None:
        return "updated", updated
    return None, None


def _merged_case_yaml(gh: Api, path: str, ref: str) -> str | None:
    """The ``case.yaml`` text at the merge commit, or None when the PR added no such file."""
    if not ref:
        return None
    try:
        entry = gh.call("GET", f"/contents/{path}?ref={ref}")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if not isinstance(entry, dict) or not isinstance(entry.get("content"), str):
        return None
    return base64.b64decode(entry["content"]).decode("utf-8", "replace")


def _declared_files(
    gh: Api, pr: dict[str, Any], files: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Drop fixture changes the merged case.yaml does not declare (#2104).

    The gate accepts a fixture only when the case's own ``case.yaml`` lists it; an arbitrary
    file under ``fixtures/`` proves nothing, so the audit applies the same test.
    """
    ref = str(pr.get("merge_commit_sha") or "")
    cache: dict[str, str | None] = {}
    kept: list[dict[str, Any]] = []
    for item in files:
        match = FIXTURE_PATH.match(str(item.get("filename") or ""))
        if match is None or str(item.get("status") or "") == "removed":
            kept.append(item)
            continue
        path = f"tests/scenarios/{match.group(1)}/cases/{match.group(2)}/case.yaml"
        if path not in cache:
            cache[path] = _merged_case_yaml(gh, path, ref)
        text = cache[path]
        if text is not None and declared_fixture(text, f"fixtures/{match.group(3)}"):
            kept.append(item)
    return kept


def _approved(reviews: Iterable[dict[str, Any]], author: str) -> str | None:
    """The maintainer whose approving review turns a declaration into a waiver."""
    for review in reviews:
        login = str((review.get("user") or {}).get("login") or "")
        if (
            str(review.get("state")) == "APPROVED"
            and login != author
            and str(review.get("author_association")) in MAINTAINERS
        ):
            return login
    return None


def classify(
    pr: dict[str, Any],
    files: Sequence[dict[str, Any]],
    reviews: Sequence[dict[str, Any]],
    *,
    issue_number: int,
) -> dict[str, Any]:
    """One bug's classification: the tree and the declaration decide, never a claim alone."""
    entry: dict[str, Any] = {
        "classification": "missing",
        "pr": pr.get("number"),
        "pr_url": pr.get("html_url"),
        "pr_title": pr.get("title"),
        "merged_at": pr.get("merged_at"),
        "declaration": None,
        "case": None,
        "waiver": None,
        "exclusion": None,
        "reason": None,
    }
    decl = declaration(str(pr.get("body") or ""))
    if decl is not None:
        entry["declaration"] = (
            f"Use cases: not needed, because {decl[1]}"
            if decl[0] == "not needed"
            else f"Use cases: {decl[0]} {decl[1]}"
        )
    if _is_revert(pr):
        entry.update(
            classification="excluded",
            exclusion="revert",
            reason="the fix reverts the change that caused the regression",
        )
        return entry
    if _docs_only(files):
        entry.update(
            classification="excluded",
            exclusion="docs-only",
            reason="only documentation changed",
        )
        return entry
    if _dependency_bump(files):
        entry.update(
            classification="excluded",
            exclusion="dependency-bump",
            reason="only dependency pins changed",
        )
        return entry
    if decl is None:
        entry["reason"] = f"PR #{issue_number} has no single `Use cases:` declaration"
        return entry
    kind, detail = decl
    if kind in ("added", "updated"):
        changed, case = _case_change(files)
        if changed is None:
            entry["reason"] = "the PR declares a case but changes no file under tests/scenarios"
            return entry
        entry.update(classification=changed, case=case)
        return entry
    reason = waiver_reason(detail)
    if reason is None:
        entry["reason"] = "the waiver has no specific `because <reason>`"
        return entry
    approver = _approved(reviews, str((pr.get("user") or {}).get("login") or ""))
    if approver is None:
        entry["reason"] = "a waiver needs a maintainer's approving review"
        return entry
    entry.update(classification="waiver", waiver={"reason": reason, "approved_by": approver})
    return entry


def _pages(gh: Api, path: str, *, limit: int = 10) -> list[dict[str, Any]]:
    """Read at most ``limit`` pages of a list endpoint; a non-list answer is a fetch failure."""
    rows: list[dict[str, Any]] = []
    separator = "&" if "?" in path else "?"
    for page in range(1, limit + 1):
        chunk = gh.call("GET", f"{path}{separator}per_page=100&page={page}") or []
        if not isinstance(chunk, list):
            raise ValueError(f"{path}: expected a list")
        rows.extend(dict(item) for item in chunk if isinstance(item, dict))
        if len(chunk) < 100:
            break
    return rows


def _closure(
    issue: dict[str, Any], events: Sequence[dict[str, Any]], *, since: datetime, until: datetime
) -> datetime | None:
    """The latest closure inside the window, from the issue or its reopened timeline."""
    times: list[datetime] = []
    closed_at = issue.get("closed_at")
    if isinstance(closed_at, str):
        times.append(parse_time(closed_at))
    for event in events:
        if event.get("event") == "closed" and isinstance(event.get("created_at"), str):
            times.append(parse_time(str(event["created_at"])))
    in_window = [moment for moment in times if since < moment <= until]
    return max(in_window) if in_window else None


def _linked_pulls(events: Sequence[dict[str, Any]]) -> list[int]:
    numbers: set[int] = set()
    for event in events:
        if event.get("event") != "cross-referenced":
            continue
        source = (event.get("source") or {}).get("issue") or {}
        if isinstance(source.get("pull_request"), dict) and isinstance(source.get("number"), int):
            numbers.add(int(source["number"]))
    return sorted(numbers)


def _fix_pr(
    gh: Api, pulls: Sequence[int], issue_number: int
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]] | None:
    """The merged PR that references the bug, with its files and reviews (closing keyword first)."""
    best: tuple[bool, str, dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]] | None = None
    for number in pulls:
        pr = gh.call("GET", f"/pulls/{number}")
        if not isinstance(pr, dict) or not pr.get("merged_at"):
            continue
        body = str(pr.get("body") or "")
        if str(issue_number) not in REFERENCES.findall(f"{body}\n{pr.get('title') or ''}"):
            continue
        closes = any(
            match.group("issue") == str(issue_number) and match.group("repo") in (None, gh.repo)
            for match in CLOSING_REF.finditer(body)
        )
        files = _pages(gh, f"/pulls/{number}/files")
        reviews = _pages(gh, f"/pulls/{number}/reviews")
        ranked = (closes, str(pr.get("merged_at")), dict(pr), files, reviews)
        if best is None or ranked[:2] > best[:2]:
            best = ranked
    if best is None:
        return None
    return best[2], best[3], best[4]


def collect_bugs(gh: Api, *, since: datetime, until: datetime) -> list[dict[str, Any]]:
    """Every in-scope bug with a closure in the window, newest closure first."""
    # `since` takes a date; the label's slash is encoded so the query survives the URL parser.
    stamp = since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    issues = _pages(gh, f"/issues?state=all&labels=type%2Fbug&since={stamp}")

    def order(item: dict[str, Any]) -> str:
        return str(item.get("updated_at") or "")

    bugs: list[dict[str, Any]] = []
    for issue in sorted(issues, key=order, reverse=True):
        if "pull_request" in issue or not isinstance(issue.get("number"), int):
            continue
        names = _names(issue)
        if not names & {"source/user", "source/nightly"}:
            continue
        events = _pages(gh, f"/issues/{issue['number']}/timeline")
        closed = _closure(issue, events, since=since, until=until)
        if closed is None:
            continue
        bugs.append({"issue": dict(issue), "events": events, "closed": closed})
    return bugs


def audit(
    gh: Api,
    *,
    since: datetime,
    until: datetime,
    week: str,
) -> dict[str, Any]:
    """Classify every bug closed in the window; one entry per bug, no double count."""
    entries: list[dict[str, Any]] = []
    seen: set[int] = set()
    for bug in collect_bugs(gh, since=since, until=until):
        issue = bug["issue"]
        number = int(issue["number"])
        if number in seen:
            continue
        seen.add(number)
        pulls = _linked_pulls(bug["events"])
        fix = _fix_pr(gh, pulls, number)
        base = {
            "issue": number,
            "issue_url": issue.get("html_url"),
            "title": issue.get("title"),
            "closed_at": bug["closed"].isoformat(),
        }
        if fix is None:
            base.update(
                classification="not-yet-merged",
                pr=None,
                pr_url=None,
                pr_title=None,
                merged_at=None,
                declaration=None,
                case=None,
                waiver=None,
                exclusion=None,
                reason="no merged PR referencing this bug was found"
                if pulls
                else "no linked pull request",
            )
        else:
            pr, files, reviews = fix
            base.update(classify(pr, _declared_files(gh, pr, files), reviews, issue_number=number))
        entries.append(base)
    counts = {
        name: sum(1 for item in entries if item["classification"] == name)
        for name in CLASSIFICATIONS
    }
    return {
        "schema_version": 1,
        "week": week,
        "since": since.isoformat(),
        "until": until.isoformat(),
        "state": "OK",
        "reason": None,
        "entries": entries,
        "counts": counts,
        "actions": [],
    }


def render(record: dict[str, Any]) -> str:
    """The per-week index comment: one row per bug, with links to the bug, PR and case."""
    lines = [
        f"{MARKER}{record['week']} -->",
        f"## Bug → regression case audit ({record['week']})",
        "",
        f"Window: `{record['since']}` → `{record['until']}`. Report-only; this audit never "
        "blocks a merge.",
        "",
        "| Bug | Fix PR | Classification | Case / waiver |",
        "|---|---|---|---|",
    ]
    for item in record["entries"]:
        bug = (
            f"[#{item['issue']}]({item['issue_url']})"
            if item.get("issue_url")
            else f"#{item['issue']}"
        )
        pr = (
            f"[#{item['pr']}]({item['pr_url']})"
            if item.get("pr") is not None and item.get("pr_url")
            else "—"
        )
        detail = "—"
        if item.get("case"):
            detail = f"`{item['case']}`"
        elif item.get("waiver"):
            detail = f"waiver: {item['waiver']['reason']} (by @{item['waiver']['approved_by']})"
        elif item.get("exclusion"):
            detail = f"excluded: {item['exclusion']}"
        elif item.get("reason"):
            detail = str(item["reason"])
        lines.append(f"| {bug} | {pr} | `{item['classification']}` | {detail} |")
    if not record["entries"]:
        lines.append("| — | — | — | No in-scope bug closed in this window |")
    counts = ", ".join(f"{name} {record['counts'][name]}" for name in CLASSIFICATIONS)
    lines.extend(["", f"Counts: {counts}.", ""])
    return "\n".join(lines)


def publish_index(gh: Api, record: dict[str, Any], *, index_issue: int, dry_run: bool) -> list[str]:
    """One comment per week on the pinned index; the issue is reopened, never closed."""
    body = render(record)
    if dry_run:
        return [f"would publish the {record['week']} report on #{index_issue}"]
    issue = gh.call("GET", f"/issues/{index_issue}")
    if not isinstance(issue, dict):
        raise ValueError(f"index issue #{index_issue} is unreadable")
    actions: list[str] = []
    if issue.get("state") == "closed":
        gh.call("PATCH", f"/issues/{index_issue}", {"state": "open"})
        actions.append(f"reopened the pinned index #{index_issue}")
    comments = _pages(gh, f"/issues/{index_issue}/comments")
    existing = next(
        (
            item
            for item in comments
            if str(item.get("body") or "").startswith(f"{MARKER}{record['week']} -->")
        ),
        None,
    )
    if existing is None:
        gh.call("POST", f"/issues/{index_issue}/comments", {"body": body})
        actions.append(f"commented on #{index_issue}")
    else:
        gh.call("PATCH", f"/issues/comments/{existing['id']}", {"body": body})
        actions.append(f"updated the {record['week']} comment on #{index_issue}")
    return actions


def file_escalations(gh: Api, record: dict[str, Any], *, now: datetime, dry_run: bool) -> list[str]:
    """One ``source/weekly`` issue per missing case older than 14 days; never a duplicate.

    Only a fix merged inside this report's window is escalated. A stale sweep that closes old
    bugs pulls their long-merged PRs into the report, and nagging about cases those fixes never
    owed — before the rule existed — would be noise, not an audit.
    """
    since, until = parse_time(str(record["since"])), parse_time(str(record["until"]))
    stale = [
        item
        for item in record["entries"]
        if item["classification"] == "missing"
        and item.get("merged_at")
        and since <= parse_time(str(item["merged_at"])) <= until
        and now - parse_time(str(item["closed_at"])) > ESCALATE_AFTER
    ]
    if not stale:
        return []
    label = ESCALATION_LABEL.replace("/", "%2F")
    open_issues = _pages(gh, f"/issues?state=open&labels={label}")
    marker_re = re.compile(re.escape(MISSING_MARKER) + r"(\d+) -->")
    existing: dict[int, dict[str, Any]] = {}
    for open_issue in open_issues:
        found = marker_re.search(str(open_issue.get("body") or ""))
        if found is not None:
            existing[int(found.group(1))] = open_issue
    actions: list[str] = []
    for item in stale:
        marker = f"{MISSING_MARKER}{item['issue']} -->"
        issue = existing.get(int(item["issue"]))
        body = (
            f"{marker}\n"
            f"Bug #{item['issue']} was fixed by PR #{item['pr'] or '?'} more than 14 days ago "
            "and no scenario case or approved waiver records it (§11.3, #2104).\n\n"
            "Add or widen the case, or record an approved `Use cases: not needed, because ...`."
        )
        if dry_run:
            actions.append(f"would escalate #{item['issue']}")
            continue
        if issue is None:
            created = gh.call(
                "POST",
                "/issues",
                {
                    "title": f"Case audit missing ({item['issue']})",
                    "body": body,
                    "labels": [ESCALATION_LABEL, NEEDS_INFO],
                },
            )
            actions.append(f"opened #{created['number']}")
        else:
            gh.call("POST", f"/issues/{issue['number']}/comments", {"body": body})
            actions.append(f"commented on #{issue['number']}")
    return actions


def previous_window_end(gh: Api, *, index_issue: int) -> datetime | None:
    """The newest published report's window end, so consecutive weeks neither gap nor overlap.

    Scheduled starts drift (the workflow allows a multi-hour late start), so ``now - 7 days``
    both misses fixes closed between the previous ``until`` and this run and re-audits days an
    earlier report already covered (#2104).
    """
    newest: tuple[str, datetime] | None = None
    for item in _pages(gh, f"/issues/{index_issue}/comments"):
        body = str(item.get("body") or "")
        if not body.startswith(MARKER):
            continue
        found = WINDOW.search(body)
        if found is None:
            continue
        try:
            until = parse_time(found.group(2))
        except ValueError:
            continue
        week = body[len(MARKER) :].split(" -->", 1)[0]
        if newest is None or week > newest[0]:
            newest = (week, until)
    return newest[1] if newest is not None else None


def default_since(gh: Api, *, index_issue: int, until: datetime) -> datetime:
    """Continue the audit where the last report ended; only the first run takes a full week."""
    previous = previous_window_end(gh, index_issue=index_issue)
    if previous is not None and previous < until:
        return previous
    return until - timedelta(days=7)


def run(
    gh: Api,
    *,
    since: datetime,
    until: datetime,
    week: str,
    index_issue: int = INDEX_ISSUE,
    dry_run: bool = False,
    clock: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """The whole audit: classify, then (unless dry) publish and escalate."""
    record = audit(gh, since=since, until=until, week=week)
    now = clock() if clock is not None else datetime.now(UTC)
    record["actions"] = publish_index(gh, record, index_issue=index_issue, dry_run=dry_run)
    record["actions"] += file_escalations(gh, record, now=now, dry_run=dry_run)
    return record


def main(argv: list[str] | None = None) -> int:
    """Run one week's audit; an API failure is a BLOCKED receipt, never an empty report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--token", default=os.environ.get("GITHUB_TOKEN", ""))
    parser.add_argument("--since", help="window start, ISO 8601 (default: 7 days before --until)")
    parser.add_argument("--until", help="window end, ISO 8601 (default: now)")
    parser.add_argument("--week", help="report key (default: the --until date)")
    parser.add_argument("--index-issue", type=int, default=INDEX_ISSUE)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--dry-run", action="store_true", help="report and plan, write nothing")
    args = parser.parse_args(argv)
    until = parse_time(args.until) if args.until else datetime.now(UTC)
    explicit_since = parse_time(args.since) if args.since else None
    since = explicit_since if explicit_since is not None else until - timedelta(days=7)
    week = args.week or until.date().isoformat()
    record: dict[str, Any]
    try:
        if not args.repo or not args.token:
            raise ValueError("GITHUB_REPOSITORY and GITHUB_TOKEN are required")
        gh = GitHub(args.repo, args.token)
        if explicit_since is None:
            since = default_since(gh, index_issue=args.index_issue, until=until)
        if since >= until:
            print("case audit: --since must be before --until", file=sys.stderr)
            return 2
        record = run(
            gh,
            since=since,
            until=until,
            week=week,
            index_issue=args.index_issue,
            dry_run=args.dry_run,
        )
        code = 0
    except (
        urllib.error.HTTPError,
        urllib.error.URLError,
        TimeoutError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
    ) as exc:
        # A fetch that failed is never "no bugs this week": the report says so and exits 1.
        record = {
            "schema_version": 1,
            "week": week,
            "since": since.isoformat(),
            "until": until.isoformat(),
            "state": "BLOCKED",
            "reason": f"{type(exc).__name__}: {exc}",
            "entries": [],
            "counts": {name: 0 for name in CLASSIFICATIONS},
            "actions": [],
        }
        code = 1
    payload = json.dumps(record, indent=2, sort_keys=True) + "\n"
    if args.out is not None:
        args.out.write_text(payload, encoding="utf-8")
    print(payload, end="" if args.out is not None else "\n")
    for action in record["actions"]:
        print(f"case audit: {action}", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
