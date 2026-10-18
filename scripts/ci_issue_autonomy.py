"""Read-only, fail-closed daily issue eligibility queue (LABELING.md, #689).

This script NEVER labels, claims, fixes, opens PRs, or merges anything. A future coding
worker must fetch a fresh issue and call assess again immediately before claiming.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ALLOWED_TYPES = frozenset({"type/bug", "type/perf"})
ALLOWED_SIZES = frozenset({"size/s", "size/m"})
ALLOWED_SOURCES = frozenset(
    {
        "source/incidental",
        "source/planned",
        "source/review",
        "source/ci",
        "source/user",
        "source/nightly",
        "source/weekly",
        "source/biweekly",
        "source/routine",
    }
)
ALLOWED_AREAS = frozenset(
    {
        "area/api",
        "area/runtime",
        "area/missions",
        "area/hyper-agent",
        "area/connectors",
        "area/desktop",
    }
)
ALLOWED_PRIORITIES = ("priority/high", "priority/medium", "priority/low")
DENIED_AREAS = frozenset({"area/core", "area/contracts", "area/bridge", "area/storage"})
REQUIRED_SECTIONS = ("scope", "acceptance criteria", "test plan")
MAX_PAGES = 5  # at most 500 opted-in issues per morning; excess require manual review


@dataclass(frozen=True)
class Decision:
    """Stable decision with machine-readable reasons; no model or issue text grants permission."""

    eligible: bool
    reasons: tuple[str, ...]


def _labels(issue: dict[str, Any]) -> list[str]:
    labels = issue.get("labels")
    if not isinstance(labels, list):
        return []
    names: list[str] = []
    for item in labels:
        value = item.get("name") if isinstance(item, dict) else item
        if isinstance(value, str):
            names.append(value)
    return names


def _sections(body: str) -> dict[str, str]:
    """Parse only level-2 Markdown headings; headings without substantive text fail closed."""
    pieces = re.split(r"(?im)^##\s+([^\n]+)\s*$", body)
    return {pieces[i].strip().lower(): pieces[i + 1].strip() for i in range(1, len(pieces), 2)}


def assess(issue: dict[str, Any]) -> Decision:
    """Decide conservatively, independent of any prompt or model's own eligibility claim."""
    labels = _labels(issue)
    names = set(labels)
    reasons: list[str] = []

    def reject(code: str) -> None:
        reasons.append(code)

    if issue.get("state") != "open" or "pull_request" in issue:
        reject("not-open-issue")
    if "agent/ok" not in names:
        reject("missing-maintainer-opt-in")
    if "agent/human-only" in names:
        reject("human-only-veto")
    if any(name.startswith("status/") for name in names):
        reject("lifecycle-hold")
    if "blocker" in names:
        reject("release-blocker")
    if issue.get("assignees") or issue.get("assignee"):
        reject("already-assigned")

    for axis in ("type", "source", "priority", "size"):
        selected = [n for n in labels if n.startswith(f"{axis}/")]
        if not selected:
            reject(f"missing-{axis}")
        elif len(selected) != len(set(selected)):
            reject(f"duplicate-{axis}")
    sources = {n for n in names if n.startswith("source/")}
    if sources and not sources <= ALLOWED_SOURCES:
        reject("source-out-of-policy")
    types = {n for n in names if n.startswith("type/")}
    if types and not types <= ALLOWED_TYPES:
        reject("type-out-of-policy")
    sizes = {n for n in names if n.startswith("size/")}
    if len(sizes) != 1 or not sizes <= ALLOWED_SIZES:
        reject("size-out-of-policy")
    priorities = {n for n in names if n.startswith("priority/")}
    if len(priorities) != 1 or not priorities <= set(ALLOWED_PRIORITIES):
        reject("priority-out-of-policy")
    areas = {n for n in names if n.startswith("area/")}
    if len(areas) != 1:
        reject("area-must-be-specific")
    if areas & DENIED_AREAS:
        reject("sensitive-area")
    if areas and not areas <= (ALLOWED_AREAS | DENIED_AREAS):
        reject("area-out-of-policy")
    if any(n.startswith("agent/") and n not in {"agent/ok", "agent/human-only"} for n in names):
        reject("unknown-agent-policy")

    body = issue.get("body")
    headings = _sections(body if isinstance(body, str) else "")
    if any(len(headings.get(section, "")) < 12 for section in REQUIRED_SECTIONS):
        reject("missing-scope-acceptance-or-test-plan")
    if "type/bug" in types and (
        len(headings.get("reproduction", "")) < 12
        or len(headings.get("expected behavior", "")) < 12
    ):
        reject("missing-reproduction-or-expected-behavior")
    if "type/perf" in types:
        baseline = headings.get("baseline", "")
        target = headings.get("target", "")
        metric = (
            r"\b\d+(?:\.\d+)?\s*"
            r"(?:(?:ns|us|ms|s|sec|secs|seconds?|milliseconds?|microseconds?|"
            r"nanoseconds?|mins?|minutes?|hrs?|hours?|req/s|requests/s|"
            r"kb|mb|gb|kib|mib|gib|bytes?|b|tokens/s|ops/s)\b|%)"
        )
        if not re.search(metric, baseline, re.I) or not re.search(metric, target, re.I):
            reject("missing-measured-baseline-or-target")
    return Decision(not reasons, tuple(reasons))


def candidates(issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate results and order by urgency, then small size, then issue number."""
    picked: dict[int, dict[str, Any]] = {}
    for issue in issues:
        number = issue.get("number")
        if type(number) is int and number > 0 and assess(issue).eligible:
            picked[number] = issue

    def key(issue: dict[str, Any]) -> tuple[int, int, int]:
        labels = set(_labels(issue))
        p = next((i for i, n in enumerate(ALLOWED_PRIORITIES) if n in labels), 9)
        s = 0 if "size/s" in labels else 1
        return p, s, issue["number"]

    return sorted(picked.values(), key=key)


def fetch_opted_in(repo: str, token: str, *, pages: int = MAX_PAGES) -> list[dict[str, Any]]:
    """Read opted-in issues only; the token needs issues:read and makes no writes."""
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise ValueError("expected an owner/repo, not an arbitrary API URL")
    if not token:
        raise ValueError("GITHUB_TOKEN is required for remote issue listing")
    issues: list[dict[str, Any]] = []
    for page in range(1, pages + 1):
        url = (
            f"https://api.github.com/repos/{repo}/issues?state=open&labels="
            f"{urllib.parse.quote('agent/ok', safe='')}&per_page=100&page={page}"
        )
        request = urllib.request.Request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            data = json.load(response)
        if not isinstance(data, list):
            raise ValueError("expected a list of issues from GitHub")
        issues.extend(item for item in data if isinstance(item, dict))
        if len(data) < 100:
            break
    return issues


def render_markdown(issues: list[dict[str, Any]], repo: str, max_results: int) -> str:
    """A safe Actions job summary. Issue bodies are never reproduced or executed."""
    selected = candidates(issues)[:max_results]
    rows = [
        "## Daily AI issue candidates (read-only)",
        "",
        "Candidates **are not claimed or implemented**. A separate, maintainer-configured "
        "worker must revalidate the issue before acting; "
        "existing CI and PR review remain required.",
        "",
    ]
    if not selected:
        return "\n".join([*rows, "No eligible issues today.\n"])
    rows.extend(["| Issue | Title | Priority | Size |", "|---|---|---|---|"])
    for issue in selected:
        num = issue["number"]
        title = str(issue.get("title") or "")[:140]
        title = re.sub(r"https?://\\S+|www\\.\\S+", "", title)
        title = html.escape(" ".join(title.split()).replace("@", "(at)"), quote=True)
        title = re.sub(r"[\[\]!*()]", " ", title)
        title = title.replace("|", "&#124;").replace(chr(96), "&#96;")
        labels = set(_labels(issue))
        priority = next(n for n in ALLOWED_PRIORITIES if n in labels)
        size = "size/s" if "size/s" in labels else "size/m"
        rows.append(
            f"| [#{num}](https://github.com/{repo}/issues/{num}) | {title} | {priority} | {size} |"
        )
    rows.append("")
    return "\n".join(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--issue-file", type=Path, help="local fixture: JSON list or single issue")
    parser.add_argument("--format", choices=("json", "markdown"), default="markdown")
    parser.add_argument("--max-results", type=int, default=10)
    args = parser.parse_args(argv)
    if not 1 <= args.max_results <= 100:
        parser.error("--max-results must be between 1 and 100")
    try:
        if args.issue_file:
            raw = json.loads(args.issue_file.read_text(encoding="utf-8"))
            raw_issues = raw if isinstance(raw, list) else [raw]
            if not all(isinstance(item, dict) for item in raw_issues):
                raise ValueError("fixture should contain issue objects")
            issues = raw_issues
        else:
            issues = fetch_opted_in(args.repo, os.environ.get("GITHUB_TOKEN", ""))
        selected = candidates(issues)[: args.max_results]
        if args.format == "json":
            compact = [
                {"number": item["number"], "title": item.get("title", "")} for item in selected
            ]
            print(json.dumps(compact))
        else:
            if not re.fullmatch(r"[\w.-]+/[\w.-]+", args.repo):
                raise ValueError("--repo owner/repo is required for Markdown links")
            print(render_markdown(issues, args.repo, args.max_results))
    except (OSError, ValueError, urllib.error.URLError) as exc:
        print(f"issue-queue: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
