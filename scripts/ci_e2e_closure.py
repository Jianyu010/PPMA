"""Read-only inventory of evidence still needed before an Issue may close (#988).

Issue and pull-request text is untrusted input.  It may select a known test route, but it
can never create evidence.  A PASS is accepted only from a structured receipt bound to the
Issue, its latest merged source SHA, the current acceptance fingerprint and every required
route.  Ordinary green checks, Markdown checkboxes and prose never count as PASS.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Any

from scripts.ci_api import Api, ApiError

PER_PAGE = 100
MAX_PAGES = 20
MAX_ISSUES = 500
MAX_PULLS = 2000
MAX_CHECK_SHAS = 250
SCHEMA = "ppma-e2e-acceptance-v1"
SHA = re.compile(r"[0-9a-f]{40}")
REPO = re.compile(r"[\w.-]+/[\w.-]+")
ASSERTION = re.compile(r"[A-Za-z0-9_.:/-]{1,120}")
PR_LINK = re.compile(
    r"\b(?P<kind>close[sd]?|fix(?:e[sd])?|resolve[sd]?|part of|refs?)\s+"
    r"(?:(?P<repo>[\w.-]+/[\w.-]+))?#(?P<number>\d+)",
    re.IGNORECASE,
)
CHECKBOX = re.compile(r"(?im)^\s*[-*]\s+\[(?P<done>[ xX-])\]\s+(?P<text>[^\n]*)$")
TRACKER_CHILD = re.compile(r"^\s*#(?P<number>\d+)\b")
HEADING = re.compile(r"(?m)^(?P<marks>#{1,6})\s+(?P<title>[^\n]+)$")


class State(StrEnum):
    IMPLEMENTATION_REMAINING = "IMPLEMENTATION_REMAINING"
    E2E_NOT_RUN = "E2E_NOT_RUN"
    E2E_DISABLED = "E2E_DISABLED"
    E2E_SKIPPED = "E2E_SKIPPED"
    E2E_FAILED = "E2E_FAILED"
    BLOCKED = "BLOCKED"
    STALE = "STALE"
    VERIFIED_PASSED = "VERIFIED_PASSED"


@dataclass(frozen=True)
class PullLink:
    number: int
    relation: str
    state: str
    merged: bool
    sha: str
    head_sha: str


@dataclass(frozen=True)
class Result:
    number: int
    title: str
    state: State
    routes: tuple[str, ...]
    linked_pulls: tuple[PullLink, ...]
    reasons: tuple[str, ...]
    fingerprint: str


ROUTES: dict[str, tuple[str, ...]] = {
    "offline": (),
    "live": (r"\blive\b", r"real[- ]model", r"model gateway"),
    "soak": (r"\bsoak\b",),
    "windows-native": (r"\bwindows\b", r"native windows", r"desktop executable"),
    "gui": (r"\bgui\b", r"electron", r"desktop ui"),
    "health-live-smoke": (r"health[- ]suite", r"live-smoke"),
}
ROUTE_COMMANDS = {
    "offline": "make check",
    "live": "make live",
    "soak": "make soak",
    "windows-native": "explicit native Windows scenario",
    "gui": "explicit GUI scenario",
    "health-live-smoke": "ppma-health-suite make live-smoke",
}
ROUTE_WORKFLOWS = {
    "offline": ("ci",),
    "live": ("nightly",),
    "soak": ("nightly",),
    "windows-native": ("windows",),
    "gui": ("windows", "gui"),
    "health-live-smoke": ("health",),
}
ROUTE_CHECKS = {
    "offline": ("check",),
    "live": ("live",),
    "soak": ("soak",),
    "windows-native": ("windows",),
    "gui": ("gui",),
    "health-live-smoke": ("live-smoke", "live smoke"),
}


def _stable(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _rows(value: Any, name: str) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise ValueError(f"{name} must be a list of objects")
    return value


def _dedupe(rows: list[dict[str, Any]], key: str) -> tuple[dict[int, dict[str, Any]], set[int]]:
    found: dict[int, dict[str, Any]] = {}
    raced: set[int] = set()
    for row in rows:
        value = row.get(key)
        if type(value) is not int or value <= 0:
            raise ValueError(f"row has an invalid {key}")
        if value in found and _stable(found[value]) != _stable(row):
            raced.add(value)
        else:
            found[value] = row
    return found, raced


def _markdown_prose(body: str) -> str:
    """Drop quoted/code examples before treating prose as a PR relationship."""
    body = re.sub(r"(?s)<!--.*?-->", "", body)
    body = re.sub(r"(?ms)^\s*```.*?^\s*```[^\n]*$", "", body)
    body = re.sub(r"`[^`\n]*`", "", body)
    return "\n".join(line for line in body.splitlines() if not line.lstrip().startswith(">"))


def pr_links(body: str, repo: str) -> dict[int, str]:
    """Explicit same-repository links only; closing beats partial for duplicate mentions."""
    links: dict[int, str] = {}
    for match in PR_LINK.finditer(_markdown_prose(body)):
        target = match.group("repo")
        if target and target.casefold() != repo.casefold():
            continue
        kind = match.group("kind").casefold()
        relation = "partial" if kind in {"part of", "ref", "refs"} else "closing"
        number = int(match.group("number"))
        if relation == "closing" or number not in links:
            links[number] = relation
    return links


def routes_for(body: str) -> tuple[str, ...]:
    lowered = body.casefold()
    selected = ["offline"]
    for route, patterns in ROUTES.items():
        if route != "offline" and any(re.search(pattern, lowered) for pattern in patterns):
            selected.append(route)
    return tuple(selected)


def fingerprint(issue: dict[str, Any], links: tuple[PullLink, ...], routes: tuple[str, ...]) -> str:
    material = {
        "schema": SCHEMA,
        "issue": issue.get("number"),
        "acceptance": str(issue.get("body") or ""),
        "sources": [(link.number, link.sha) for link in links if link.merged],
        "routes": routes,
    }
    return hashlib.sha256(_stable(material).encode()).hexdigest()


def _named_sections(body: str, prefixes: tuple[str, ...]) -> str:
    matches = list(HEADING.finditer(body))
    sections: list[str] = []
    for index, match in enumerate(matches):
        title = match.group("title").strip().casefold()
        if not any(title.startswith(prefix) for prefix in prefixes):
            continue
        level = len(match.group("marks"))
        end = len(body)
        for later in matches[index + 1 :]:
            if len(later.group("marks")) <= level:
                end = later.start()
                break
        sections.append(body[match.end() : end])
    return "\n".join(sections)


def _acceptance_text(body: str) -> str:
    """Return explicit acceptance sections; unrelated template checklists are not gates."""
    return _named_sections(body, ("acceptance", "验收"))


def tracker_children(body: str) -> set[int]:
    """Recognize only a checkbox whose text begins with an Issue reference."""
    children: set[int] = set()
    tracker_text = _named_sections(body, ("acceptance", "验收", "tracker", "parent tracker"))
    for box in CHECKBOX.finditer(tracker_text):
        match = TRACKER_CHILD.match(box.group("text"))
        if match:
            children.add(int(match.group("number")))
    return children


def _merged_at(pull: dict[str, Any]) -> datetime | None:
    if str(pull.get("state") or "").casefold() != "closed":
        return None
    value = pull.get("merged_at")
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _workflow_disabled(route: str, workflows: list[dict[str, Any]]) -> bool:
    needles = ROUTE_WORKFLOWS[route]
    matching = [
        row
        for row in workflows
        if PurePosixPath(str(row.get("path") or "")).stem.casefold() in needles
    ]
    return bool(matching) and all(str(row.get("state") or "") != "active" for row in matching)


def _lane_result(route: str, checks: list[dict[str, Any]]) -> str:
    needles = ROUTE_CHECKS[route]
    matching = [
        str(row.get("conclusion") or "").casefold()
        for row in checks
        if any(
            re.search(
                rf"(?:^|[^a-z0-9]){re.escape(needle)}(?:$|[^a-z0-9])",
                str(row.get("name") or "").casefold(),
            )
            for needle in needles
        )
    ]
    if any(value in {"failure", "timed_out", "action_required"} for value in matching):
        return "FAIL"
    if matching and all(value in {"skipped", "cancelled", "neutral"} for value in matching):
        return "SKIP"
    return "UNKNOWN"  # even a generic green lane is not Issue acceptance evidence


def _receipt_problem(
    receipt: dict[str, Any], *, number: int, route: str, sha: str, wanted: str, repo: str
) -> str:
    if receipt.get("trusted") is not True:
        return "untrusted"
    if receipt.get("issue") != number or receipt.get("route") != route:
        return "wrong target"
    if receipt.get("sha") != sha or receipt.get("fingerprint") != wanted:
        return "stale"
    url = str(receipt.get("workflow_url") or "")
    if not url.startswith(f"https://github.com/{repo}/actions/runs/"):
        return "unverifiable workflow"
    runner = receipt.get("runner")
    assertions = receipt.get("assertions")
    if not isinstance(runner, str) or not runner.strip() or len(runner) > 120:
        return "missing runner"
    if not isinstance(assertions, list):
        return "missing assertions"
    if not all(isinstance(item, str) and ASSERTION.fullmatch(item) for item in assertions):
        return "malformed assertions"
    result = receipt.get("result")
    if not isinstance(result, str) or result not in {
        "PASS",
        "FAIL",
        "BLOCKED",
        "NOT_RUN",
        "SKIPPED",
        "STALE",
    }:
        return "malformed result"
    if result == "PASS" and not assertions:
        return "missing assertions"
    return ""


def _safe_title(value: Any) -> str:
    title = re.sub(r"https?://\S+|www\.\S+", "", str(value or ""))
    title = " ".join(title.split())[:140].replace("@", "(at)")
    title = re.sub(r"[\[\]!*()]", " ", title)
    return html.escape(title, quote=True).replace("|", "&#124;").replace("`", "&#96;")


def analyze(
    snapshot: dict[str, Any], *, verified_evidence: list[dict[str, Any]] | None = None
) -> list[Result]:
    repo = str(snapshot.get("repository") or "")
    if not REPO.fullmatch(repo):
        raise ValueError("snapshot.repository must be owner/repo")
    issue_rows = _rows(snapshot.get("issues"), "issues")
    pull_rows = _rows(snapshot.get("pulls"), "pulls")
    workflows = _rows(snapshot.get("workflows", []), "workflows")
    # Stage A has no receipt producer. Callers cannot promote snapshot prose or a file to
    # trusted evidence; Stage B will pass only receipts independently verified via Actions.
    receipts = _rows(verified_evidence or [], "verified_evidence")
    issues, issue_races = _dedupe(issue_rows, "number")
    pulls, pull_races = _dedupe(pull_rows, "number")
    checks_raw = snapshot.get("checks", {})
    if not isinstance(checks_raw, dict):
        raise ValueError("checks must be an object keyed by SHA")
    checks: dict[str, list[dict[str, Any]]] = {
        str(key): _rows(value, f"checks[{key}]") for key, value in checks_raw.items()
    }

    relations: dict[int, list[tuple[dict[str, Any], str]]] = {}
    for pull in pulls.values():
        for issue_number, relation in pr_links(str(pull.get("body") or ""), repo).items():
            relations.setdefault(issue_number, []).append((pull, relation))

    results: list[Result] = []
    for number in sorted(issues):
        issue = issues[number]
        if issue.get("pull_request") or str(issue.get("state") or "").casefold() != "open":
            continue
        body = str(issue.get("body") or "")
        routes = routes_for(body)
        reasons: list[str] = []
        links: list[PullLink] = []
        malformed = number in issue_races
        for pull, relation in sorted(relations.get(number, []), key=lambda row: row[0]["number"]):
            pull_number = pull.get("number")
            state = str(pull.get("state") or "").casefold()
            merged_at = _merged_at(pull)
            is_merged = merged_at is not None
            head = pull.get("head")
            head_sha = head.get("sha") if isinstance(head, dict) else None
            raw_sha = pull.get("merge_commit_sha") if is_merged else head_sha
            sha = str(raw_sha or "")
            if (
                type(pull_number) is not int
                or state not in {"open", "closed"}
                or not SHA.fullmatch(sha)
                or not isinstance(head_sha, str)
                or not SHA.fullmatch(head_sha)
            ):
                malformed |= relation == "closing"
                continue
            if pull_number in pull_races:
                malformed |= relation == "closing"
            links.append(PullLink(pull_number, relation, state, is_merged, sha, head_sha))
        linked = tuple(links)
        wanted = fingerprint(issue, linked, routes)
        if malformed:
            results.append(
                Result(
                    number,
                    _safe_title(issue.get("title")),
                    State.BLOCKED,
                    routes,
                    linked,
                    ("GitHub data changed during pagination or was malformed",),
                    wanted,
                )
            )
            continue

        boxes = list(CHECKBOX.finditer(_acceptance_text(body)))
        child_refs = tracker_children(body)
        missing_children = sorted(child_refs - issues.keys())
        open_children = sorted(
            child
            for child in child_refs
            if child in issues and str(issues[child].get("state") or "").casefold() == "open"
        )
        incomplete = [box.group("text")[:120] for box in boxes if box.group("done") in {" ", "-"}]
        closing = tuple(link for link in linked if link.relation == "closing")
        if not linked:
            reasons.append("no explicitly linked implementation PR")
        if linked and not any(link.merged for link in closing):
            reasons.append("only partial, open, or unmerged PRs are linked")
        if any(not link.merged for link in closing):
            reasons.append("a closing PR is still open or closed without merge")
        if incomplete:
            reasons.append(f"{len(incomplete)} unchecked Issue checklist item(s) remain")
        if open_children:
            reasons.append("open tracker children: " + ", ".join(f"#{n}" for n in open_children))
        if missing_children:
            results.append(
                Result(
                    number,
                    _safe_title(issue.get("title")),
                    State.BLOCKED,
                    routes,
                    linked,
                    (
                        "tracker child data is absent: "
                        + ", ".join(f"#{n}" for n in missing_children),
                    ),
                    wanted,
                )
            )
            continue
        if reasons:
            results.append(
                Result(
                    number,
                    _safe_title(issue.get("title")),
                    State.IMPLEMENTATION_REMAINING,
                    routes,
                    linked,
                    tuple(reasons),
                    wanted,
                )
            )
            continue

        merged_links = [link for link in closing if link.merged and link.number in pulls]
        latest = max(
            merged_links,
            key=lambda link: (str(pulls[link.number].get("merged_at") or ""), link.number),
        )
        sha = latest.sha
        per_route: dict[str, list[dict[str, Any]]] = {route: [] for route in routes}
        for receipt in receipts:
            route = receipt.get("route")
            if receipt.get("issue") == number and isinstance(route, str) and route in per_route:
                per_route[route].append(receipt)

        passed = True
        stale = failed = skipped = blocked = disabled = False
        for route in routes:
            candidates = per_route[route]
            evaluated = [
                (
                    receipt,
                    _receipt_problem(
                        receipt, number=number, route=route, sha=sha, wanted=wanted, repo=repo
                    ),
                )
                for receipt in candidates
            ]
            valid = [receipt for receipt, problem in evaluated if not problem]
            semantic = {
                _stable(
                    {
                        "result": receipt.get("result"),
                        "sha": receipt.get("sha"),
                        "fingerprint": receipt.get("fingerprint"),
                    }
                )
                for receipt in valid
            }
            if len(semantic) > 1:
                blocked = True
                reasons.append(f"{route}: conflicting duplicate evidence")
                passed = False
                continue
            selected: dict[str, Any] | None
            if valid:
                selected = min(valid, key=_stable)
                problem = ""
            elif candidates:
                selected = candidates[0]
                problems = sorted({problem for _, problem in evaluated})
                problem = "stale" if problems == ["stale"] else ", ".join(problems)
            else:
                selected = None
                problem = ""
            if selected is not None:
                if problem == "stale":
                    stale = True
                elif problem:
                    blocked = True
                result = selected.get("result")
                failed |= not problem and result == "FAIL"
                skipped |= not problem and result == "SKIPPED"
                blocked |= not problem and result == "BLOCKED"
                stale |= not problem and result == "STALE"
                if problem or result != "PASS":
                    passed = False
                    detail = (
                        "receipt explicitly says not run"
                        if result == "NOT_RUN"
                        else str(result).lower()
                    )
                    reasons.append(f"{route}: {problem or detail}")
                continue
            passed = False
            lane_checks = [*checks.get(sha, []), *checks.get(latest.head_sha, [])]
            lane = _lane_result(route, lane_checks)
            if lane == "FAIL":
                failed = True
                reasons.append(f"{route}: existing lane failed without acceptance evidence")
            elif lane == "SKIP":
                skipped = True
                reasons.append(f"{route}: existing lane was skipped or cancelled")
            elif _workflow_disabled(route, workflows):
                disabled = True
                reasons.append(f"{route}: matching workflow is disabled")
            else:
                reasons.append(
                    f"{route}: no current Issue-bound evidence; run {ROUTE_COMMANDS[route]}"
                )

        if passed:
            state = State.VERIFIED_PASSED
            reasons = ["all required routes have current, trusted, Issue-bound evidence"]
        elif blocked:
            state = State.BLOCKED
        elif stale:
            state = State.STALE
        elif failed:
            state = State.E2E_FAILED
        elif skipped:
            state = State.E2E_SKIPPED
        elif disabled:
            state = State.E2E_DISABLED
        else:
            state = State.E2E_NOT_RUN
        results.append(
            Result(
                number,
                _safe_title(issue.get("title")),
                state,
                routes,
                linked,
                tuple(reasons),
                wanted,
            )
        )
    return results


def render_markdown(results: list[Result], repo: str) -> str:
    rows = [
        "## E2E closure inventory (read-only)",
        "",
        "This report does **not** close Issues. Green CI, checked boxes and prose are not "
        "E2E proof.",
        "",
        "| Issue | State | Required routes | Why / next step |",
        "|---|---|---|---|",
    ]
    for result in results:
        reason = "; ".join(result.reasons[:4]).replace("|", "&#124;")
        rows.append(
            f"| [#{result.number}](https://github.com/{repo}/issues/{result.number}) "
            f"{result.title} | `{result.state}` | {', '.join(result.routes)} | {reason} |"
        )
    rows.extend(["", f"{len(results)} open Issue(s) inventoried. No mutation was performed.", ""])
    return "\n".join(rows)


def _page(api: Api, path: str, max_pages: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for page in range(1, max_pages + 2):
        separator = "&" if "?" in path else "?"
        value = api.json(f"{path}{separator}per_page={PER_PAGE}&page={page}")
        batch = _rows(value, path)
        if page > max_pages:
            if batch:
                raise ValueError(f"{path} exceeds the {max_pages * PER_PAGE}-row safety bound")
            return rows
        rows.extend(batch)
        if len(batch) < PER_PAGE:
            return rows
    raise AssertionError("unreachable")


def _keyed_pages(api: Api, path: str, key: str, max_pages: int) -> list[dict[str, Any]]:
    """Paginate a GitHub object whose rows live under ``key`` and fail on truncation."""
    rows: list[dict[str, Any]] = []
    total: int | None = None
    for page in range(1, max_pages + 2):
        separator = "&" if "?" in path else "?"
        value = api.json(f"{path}{separator}per_page={PER_PAGE}&page={page}")
        if not isinstance(value, dict):
            raise ValueError(f"{path} is malformed")
        batch = _rows(value.get(key, []), key)
        if page > max_pages:
            if batch:
                raise ValueError(f"{path} exceeds the {max_pages * PER_PAGE}-row safety bound")
            return rows
        raw_total = value.get("total_count")
        if type(raw_total) is int and raw_total >= 0:
            total = raw_total
        rows.extend(batch)
        if (total is not None and len(rows) >= total) or len(batch) < PER_PAGE:
            return rows
    raise AssertionError("unreachable")


def collect(api: Api, repo: str, max_pages: int = MAX_PAGES) -> dict[str, Any]:
    issues_and_prs = _page(api, "/issues?state=open&sort=created&direction=asc", max_pages)
    issues = [row for row in issues_and_prs if "pull_request" not in row]
    pulls = _page(api, "/pulls?state=all&sort=created&direction=asc", max_pages)
    if len(issues) > MAX_ISSUES or len(pulls) > MAX_PULLS:
        raise ValueError("repository exceeds the configured Issue/PR safety bound")
    known_numbers = {int(issue["number"]) for issue in issues if type(issue.get("number")) is int}
    child_numbers = {
        child
        for issue in issues
        for child in tracker_children(str(issue.get("body") or ""))
        if child not in known_numbers
    }
    if len(issues) + len(child_numbers) > MAX_ISSUES:
        raise ValueError("repository exceeds the configured Issue safety bound")
    for child in sorted(child_numbers):
        try:
            row = api.json(f"/issues/{child}")
        except ApiError as exc:
            if exc.status != 404:
                raise
            continue
        if isinstance(row, dict) and not row.get("pull_request"):
            issues.append(row)
    workflows = _keyed_pages(api, "/actions/workflows", "workflows", max_pages)
    issue_states = {
        int(issue["number"]): str(issue.get("state") or "").casefold()
        for issue in issues
        if type(issue.get("number")) is int
    }
    closing_by_issue: dict[int, list[dict[str, Any]]] = {}
    for pull in pulls:
        for issue_number, relation in pr_links(str(pull.get("body") or ""), repo).items():
            if relation == "closing":
                closing_by_issue.setdefault(issue_number, []).append(pull)
    open_numbers: set[int] = set()
    for issue in issues:
        number = issue.get("number")
        if type(number) is not int or issue_states.get(number) != "open":
            continue
        body = str(issue.get("body") or "")
        boxes = CHECKBOX.finditer(_acceptance_text(body))
        if any(box.group("done") in {" ", "-"} for box in boxes):
            continue
        children = tracker_children(body)
        if any(issue_states.get(child) != "closed" for child in children):
            continue
        closing = closing_by_issue.get(number, [])
        if not closing or any(_merged_at(pull) is None for pull in closing):
            continue
        open_numbers.add(number)
    latest: dict[int, tuple[datetime, int, dict[str, Any]]] = {}
    for pull in pulls:
        merged_at = _merged_at(pull)
        number = pull.get("number")
        if merged_at is None or type(number) is not int:
            continue
        for issue_number, relation in pr_links(str(pull.get("body") or ""), repo).items():
            if relation != "closing" or issue_number not in open_numbers:
                continue
            candidate = (merged_at, number, pull)
            if issue_number not in latest or candidate[:2] > latest[issue_number][:2]:
                latest[issue_number] = candidate
    shas: set[str] = set()
    for _, _, pull in latest.values():
        shas.add(str(pull.get("merge_commit_sha") or ""))
        head = pull.get("head")
        if isinstance(head, dict):
            shas.add(str(head.get("sha") or ""))
    valid_shas = sorted(value for value in shas if SHA.fullmatch(value))
    if len(valid_shas) > MAX_CHECK_SHAS:
        raise ValueError(f"more than {MAX_CHECK_SHAS} check SHAs are required")
    checks: dict[str, list[dict[str, Any]]] = {}
    for sha in valid_shas:
        checks[sha] = _keyed_pages(api, f"/commits/{sha}/check-runs", "check_runs", max_pages)
    return {
        "repository": repo,
        "issues": issues,
        "pulls": pulls,
        "workflows": workflows,
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--snapshot", type=Path, help="offline JSON fixture instead of GitHub")
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--markdown-out", type=Path)
    parser.add_argument("--max-pages", type=int, default=MAX_PAGES)
    args = parser.parse_args(argv)
    try:
        if not REPO.fullmatch(args.repo):
            raise ValueError("--repo must be owner/repo")
        if not 1 <= args.max_pages <= MAX_PAGES:
            raise ValueError(f"--max-pages must be between 1 and {MAX_PAGES}")
        if args.snapshot:
            raw = json.loads(args.snapshot.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("snapshot must be an object")
            snapshot = raw
        else:
            token = os.environ.get("GITHUB_TOKEN", "")
            if not token:
                raise ValueError("GITHUB_TOKEN is required for live inventory")
            snapshot = collect(
                Api(token, args.repo, os.environ.get("GITHUB_API_URL", "https://api.github.com")),
                args.repo,
                args.max_pages,
            )
        snapshot["repository"] = args.repo
        results = analyze(snapshot)
        json_text = json.dumps(
            [{**asdict(result), "state": result.state.value} for result in results],
            indent=2,
            sort_keys=True,
        )
        markdown = render_markdown(results, args.repo)
        if args.json_out:
            args.json_out.write_text(json_text + "\n", encoding="utf-8")
        if args.markdown_out:
            args.markdown_out.write_text(markdown, encoding="utf-8")
        if not args.json_out and not args.markdown_out:
            print(markdown)
    except (ApiError, KeyError, OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        print(f"e2e-closure: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
