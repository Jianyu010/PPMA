"""Nightly scenario selection by impact, with a protected core and a shadow sample (#2095).

The nightly cannot run every applicable live case inside its call budget. This module chooses
which cases spend it, as a pure function of the candidate SHA, the last green SHA, the
``tests/scenarios/impact.yaml`` digest and the tier:

- every case marked ``anchor: true``, every case whose scenario has a nightly floor and every
  deterministic (``fake``-only) case is always selected;
- cases whose scenario the impact map ties to a changed path are added;
- the rest is sampled deterministically from the candidate SHA.

A shadow sample of the live cases the selector left out still runs, but never counts toward the
run's verdict; a shadow failure becomes ``selection missed <case>``. Weekly and biweekly ignore
selection and run every applicable case. A missing, unreadable or stale mapping, and any changed
path the mapping does not know, selects everything (fail open) rather than nothing.

Run standalone to inspect a night's selection, or let ``tests.scenarios.runner`` use it:

    python scripts/ci_scenario_select.py --candidate-sha <sha> --last-green-sha <sha> \\
        --changed-paths-file changed.txt --max-calls 300 --out selection.json
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import sys
import urllib.request
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, Protocol

from tests.scenarios.schema import (
    TIERS,
    Case,
    ImpactMap,
    Scenario,
    ValidationProblem,
    backend_applies,
    fake_only,
    load_impact,
    load_reservoir,
)

SAMPLING_FRACTION = 0.25
"""Share of the applicable cases left after the protected core to sample by SHA."""
SHADOW_FRACTION = 0.10
"""Share of the unselected live cases that runs as a non-counting shadow sample."""
FINDING_LABEL = "source/nightly"
FINDING_TITLE = "Selection missed ("
FINDING_MARKER = "<!-- ppma-selection-missed: "
API = os.environ.get("GITHUB_API_URL", "https://api.github.com")

Row = tuple[Scenario, Case, str]


def applicable_rows(
    entries: Iterable[tuple[Scenario, list[tuple[Case, str]]]],
    *,
    tier: str,
    platform: str,
    backend: str,
    gui: bool = False,
) -> list[Row]:
    """The §8.2 selection before impact: retired/quarantined and non-matching rows dropped."""
    rows: list[Row] = []
    for scenario, cases in entries:
        if scenario.status != "active":
            continue
        for case, digest in cases:
            if case.status in ("retired", "quarantined"):
                continue
            if TIERS.index(case.tier) > TIERS.index(tier):
                continue
            if platform not in case.platforms:
                continue
            if not backend_applies(case.backends, backend):
                continue
            # A `ui: web` case needs the opt-in GUI group's browser; a lane without it
            # never selects the case, exactly as the runner has always done (#1293 F7).
            if not gui and case.setup.get("ui") == "web":
                continue
            rows.append((scenario, case, digest))
    return rows


def _identity(scenario: Scenario, case: Case) -> str:
    return f"{scenario.id}/{case.id}"


def _coin(candidate_sha: str, salt: str, identity: str) -> float:
    """A stable [0, 1) draw per (SHA, purpose, case), so a run is reproducible from its JSON."""
    digest = hashlib.sha256(f"{candidate_sha}\0{salt}\0{identity}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


def _matched(
    mapping: ImpactMap, changed_paths: Sequence[str]
) -> tuple[set[str], set[str], list[str]]:
    """Scenario IDs and case IDs the changed paths name, plus paths the map does not know."""
    scenarios: set[str] = set()
    cases: set[str] = set()
    unknown: list[str] = []
    for path in changed_paths:
        hit = False
        for entry in mapping.entries:
            if any(fnmatch.fnmatchcase(path, pattern) for pattern in entry.paths):
                hit = True
                scenarios.update(entry.scenarios)
                cases.update(entry.cases)
        if not hit:
            unknown.append(path)
    return scenarios, cases, sorted(set(unknown))


def _reserved(case: Case, repeats: int, retry: int) -> int:
    """Model calls one role reserves; a deterministic case spends none."""
    return 0 if fake_only(case) else case.budget.calls * (repeats + retry)


def _executable(case: Case) -> bool:
    """A case the runner can really execute.

    The runner refuses the whole selected set for a documented or entrypoint-less case (#2095),
    so selection never samples or shadows one: such a pick could only abort the night.
    """
    return case.implementation != "documented" and bool(case.entrypoint)


def select(
    rows: Sequence[Row],
    *,
    tier: str,
    platform: str,
    backend: str,
    candidate_sha: str,
    max_calls: int,
    last_green_sha: str | None = None,
    changed_paths: Sequence[str] = (),
    mapping: ImpactMap | None = None,
    mapping_digest: str | None = None,
    sample_fraction: float = SAMPLING_FRACTION,
    shadow_fraction: float = SHADOW_FRACTION,
    problems: Sequence[str] = (),
) -> dict[str, Any]:
    """Choose the selected and shadow cases; never raise for bad inputs (fail open)."""
    if not 0 <= sample_fraction <= 1 or not 0 <= shadow_fraction <= 1:
        raise ValueError("sample fractions must be between 0 and 1")
    record: dict[str, Any] = {
        "schema_version": 1,
        "mode": "all",
        "tier": tier,
        "inputs": {
            "candidate_sha": candidate_sha,
            "last_green_sha": last_green_sha,
            "changed_paths": sorted(set(changed_paths)),
            "mapping_digest": mapping_digest,
            "sample_fraction": sample_fraction,
            "shadow_fraction": shadow_fraction,
            "max_calls": max_calls,
        },
        "mandatory": {"anchors": [], "floor": [], "deterministic": [], "impact": []},
        "selected": [],
        "shadow": [],
        "omitted": [],
        "shadow_findings": [],
        "problems": sorted(set(problems)),
        "state": "OK",
        "reason": None,
    }
    by_identity = {
        _identity(scenario, case): (scenario, case, digest) for scenario, case, digest in rows
    }
    every = sorted(by_identity)
    if not rows:
        record["state"], record["reason"] = "BLOCKED", "no applicable cases"
        return record
    if tier != "nightly":
        # Weekly and biweekly ignore selection: every applicable case runs (§8.2).
        record["selected"] = every
        record["reason"] = f"{tier} runs every applicable case"
        return _with_budget(
            record,
            by_identity,
            platform=platform,
            backend=backend,
            repeats=1,
            retry=0,
            max_calls=max_calls,
        )

    matched_scenarios: set[str] = set()
    matched_cases: set[str] = set()
    unknown: list[str] = []
    if mapping is not None and not record["problems"]:
        matched_scenarios, matched_cases, unknown = _matched(mapping, changed_paths)
    anchors: list[str] = []
    floor: list[str] = []
    deterministic: list[str] = []
    impact: list[str] = []
    for scenario, case, _ in rows:
        identity = _identity(scenario, case)
        if case.anchor:
            anchors.append(identity)
        if scenario.floor == "nightly":
            floor.append(identity)
        if fake_only(case):
            deterministic.append(identity)
        if scenario.id in matched_scenarios or identity in matched_cases:
            impact.append(identity)
    record["mandatory"] = {
        "anchors": sorted(anchors),
        "floor": sorted(floor),
        "deterministic": sorted(deterministic),
        "impact": sorted(impact),
    }
    if mapping is None or record["problems"] or unknown:
        # Fail open: a selection that cannot be computed must never look like a small one.
        record["mode"] = "all-fail-open"
        record["selected"] = every
        if unknown:
            shown = ", ".join(unknown[:5])
            record["reason"] = f"changed path outside the impact mapping: {shown}"
        elif record["problems"]:
            record["reason"] = record["problems"][0]
        else:
            record["reason"] = "impact mapping unavailable"
        return _with_budget(
            record,
            by_identity,
            platform=platform,
            backend=backend,
            repeats=1,
            retry=1,
            max_calls=max_calls,
        )

    protected = set(anchors) | set(floor) | set(deterministic) | set(impact)
    remaining = [identity for identity in every if identity not in protected]
    sampled = [
        identity
        for identity in remaining
        # A documented case can only abort the whole selected set, so it is never sampled.
        if _executable(by_identity[identity][1])
        and _coin(candidate_sha, "sample", identity) < sample_fraction
    ]
    selected = sorted(protected | set(sampled))
    shadow_pool = [
        identity
        for identity in remaining
        if identity not in sampled
        and not fake_only(by_identity[identity][1])
        # A shadow case is really executed, so a documented one would only report BLOCKED.
        and _executable(by_identity[identity][1])
    ]
    shadow = sorted(
        {
            identity
            for identity in shadow_pool
            if _coin(candidate_sha, "shadow", identity) < shadow_fraction
        }
    )
    shadow_set = set(shadow)
    record["mode"] = "impact"
    record["selected"] = selected
    record["shadow"] = shadow
    record["omitted"] = [
        {
            "case": identity,
            "reason": "outside the changed paths, the protected core and the sample",
        }
        for identity in remaining
        if identity not in sampled and identity not in shadow_set
    ]
    record["reason"] = (
        f"{len(selected)} selected, {len(shadow)} shadow, {len(record['omitted'])} omitted"
    )
    if not selected:
        # A valid reservoir always has anchors, a floor or deterministic cases; an empty
        # selection means the map and the tree disagree, so run everything instead.
        record["mode"] = "all-fail-open"
        record["selected"] = every
        record["shadow"] = []
        record["omitted"] = []
        record["reason"] = "impact selection was empty; falling back to every applicable case"
    return _with_budget(
        record,
        by_identity,
        platform=platform,
        backend=backend,
        repeats=1,
        retry=1,
        max_calls=max_calls,
    )


def _with_budget(
    record: dict[str, Any],
    by_identity: dict[str, tuple[Scenario, Case, str]],
    *,
    platform: str,
    backend: str,
    repeats: int,
    retry: int,
    max_calls: int,
) -> dict[str, Any]:
    """Add the per-case budget table and refuse a set that cannot fit the call cap."""
    selected = list(record["selected"])
    shadow = list(record["shadow"])
    omitted = [item["case"] for item in record["omitted"]]
    table: list[dict[str, Any]] = []
    for role, identities in (("selected", selected), ("shadow", shadow), ("omitted", omitted)):
        # A shadow row runs once without the nightly retry, so it reserves only its own calls —
        # the same total the runner puts in `reserved_call_ceiling` (#2095).
        role_retry = retry if role == "selected" else 0
        for identity in identities:
            _, case, _ = by_identity[identity]
            table.append(
                {
                    "case": identity,
                    "role": role,
                    "budget_calls": case.budget.calls,
                    "budget_minutes": case.budget.minutes,
                    "reserved_calls": _reserved(case, repeats, role_retry),
                }
            )
    selected_calls = sum(item["reserved_calls"] for item in table if item["role"] == "selected")
    shadow_calls = sum(item["reserved_calls"] for item in table if item["role"] == "shadow")
    record["budget"] = {
        "platform": platform,
        "backend": backend,
        "repeats": repeats,
        "retry_reserve": retry,
        "selected_calls": selected_calls,
        "shadow_calls": shadow_calls,
        "reserved_calls": selected_calls + shadow_calls,
        "max_calls": max_calls,
        "per_case": table,
    }
    if backend != "fake" and selected_calls + shadow_calls > max_calls:
        record["state"] = "BLOCKED"
        record["reason"] = (
            f"{len(selected)} selected and {len(shadow)} shadow cases reserve "
            f"{selected_calls + shadow_calls} calls; the cap is {max_calls}"
        )
    return record


class FindingClient(Protocol):
    """The two calls the finding step needs, so a test can stand in without a socket."""

    def call(self, method: str, path: str, body: Any = None) -> Any:
        """One REST call; returns parsed JSON (None for an empty body)."""

    def open_finding_issues(self) -> list[dict[str, Any]]:
        """Open ``source/nightly`` issues, so a repeated miss comments instead of refiling."""


class GitHub:
    """The REST calls the shadow-finding step needs (stdlib only, like the other CI scripts)."""

    def __init__(self, repo: str, token: str) -> None:
        self.repo = repo
        self.token = token

    def call(self, method: str, path: str, body: Any = None) -> Any:
        """One REST call; returns parsed JSON (None for an empty body)."""
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(f"{API}/repos/{self.repo}{path}", data, method=method)
        request.add_header("Authorization", f"Bearer {self.token}")
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
        return json.loads(raw) if raw else None

    def open_finding_issues(self) -> list[dict[str, Any]]:
        """Open ``source/nightly`` issues, so a repeated miss comments instead of refiling."""
        issues = self.call("GET", f"/issues?state=open&labels={FINDING_LABEL}&per_page=100") or []
        return [dict(issue) for issue in issues if "pull_request" not in issue]


def shadow_finding_body(case: str, *, sha: str, run_url: str) -> str:
    """The finding a shadow failure files; it names the case and never claims a regression."""
    return (
        f"{FINDING_MARKER}{case} -->\n"
        f"The nightly's impact selection left `{case}` out, and its shadow sample failed on "
        f"`{sha[:7]}`. This is a miss in the mapping or the sample, not a product verdict: the "
        f"shadow sample never counts toward the night's vote. ([run]({run_url}))\n\n"
        "Add the path that changed to `tests/scenarios/impact.yaml`, or fix the case."
    )


def file_shadow_findings(
    gh: FindingClient,
    findings: Iterable[str],
    *,
    sha: str,
    run_url: str,
) -> list[str]:
    """File one ``source/nightly`` finding per missed case; comment on an open one instead."""
    existing = {str(issue.get("title")): issue for issue in gh.open_finding_issues()}
    actions: list[str] = []
    for case in sorted(set(findings)):
        title = f"{FINDING_TITLE}{case})"
        body = shadow_finding_body(case, sha=sha, run_url=run_url)
        issue = existing.get(title)
        if issue is not None:
            gh.call("POST", f"/issues/{issue['number']}/comments", {"body": body})
            actions.append(f"commented on #{issue['number']}")
        else:
            created = gh.call(
                "POST",
                "/issues",
                {
                    "title": title,
                    "body": body,
                    "labels": [FINDING_LABEL, "type/ci", "priority/medium"],
                },
            )
            actions.append(f"opened #{created['number']}")
    return actions


def main(argv: list[str] | None = None) -> int:
    """Select one night's cases, or file an existing run's shadow findings."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("tests/scenarios"))
    parser.add_argument("--tier", choices=("nightly", "weekly", "biweekly"), default="nightly")
    parser.add_argument("--platform", default="linux")
    parser.add_argument("--backend", default="openai-compat")
    parser.add_argument("--candidate-sha", default="")
    parser.add_argument("--last-green-sha")
    parser.add_argument("--changed-path", action="append", default=[])
    parser.add_argument("--changed-paths-file", type=Path)
    parser.add_argument("--max-calls", type=int, default=300)
    parser.add_argument("--gui", action="store_true", help="allow `ui: web` cases")
    parser.add_argument("--out", type=Path, help="write the selection JSON here")
    parser.add_argument(
        "--file-shadow-report",
        type=Path,
        help="file the shadow failures of a scenario-execution.json, then exit",
    )
    parser.add_argument("--sha", default="", help="candidate SHA for a filed finding")
    parser.add_argument("--run-url", default="", help="run link for a filed finding")
    args = parser.parse_args(argv)

    if args.file_shadow_report is not None:
        report = json.loads(args.file_shadow_report.read_text(encoding="utf-8"))
        findings = report.get("shadow_findings") or []
        if not isinstance(findings, list) or not all(isinstance(item, str) for item in findings):
            print("BUG: shadow_findings must be a list of case IDs", file=sys.stderr)
            return 2
        if not findings:
            print("selection: no shadow failures to file")
            return 0
        gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
        for action in file_shadow_findings(gh, findings, sha=args.sha, run_url=args.run_url):
            print(f"selection finding: {action}")
        return 0

    root = args.root.resolve()
    try:
        entries = load_reservoir(root)
    except ValidationProblem as exc:
        print(f"selection: {exc}", file=sys.stderr)
        return 2
    mapping: ImpactMap | None = None
    digest: str | None = None
    problems: list[str] = []
    if args.tier == "nightly":
        try:
            mapping, digest = load_impact(root, entries)
        except ValidationProblem as exc:
            problems.append(str(exc))
    rows = applicable_rows(
        entries, tier=args.tier, platform=args.platform, backend=args.backend, gui=args.gui
    )
    changed = list(args.changed_path)
    if args.changed_paths_file is not None:
        changed += [
            line.strip()
            for line in args.changed_paths_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    record = select(
        rows,
        tier=args.tier,
        platform=args.platform,
        backend=args.backend,
        candidate_sha=args.candidate_sha,
        last_green_sha=args.last_green_sha,
        changed_paths=changed,
        mapping=mapping,
        mapping_digest=digest,
        max_calls=args.max_calls,
        problems=problems,
    )
    if args.out is not None:
        args.out.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"selection: {record['state']} ({record['reason']})", file=sys.stderr)
    return 0 if record["state"] == "OK" else 2


if __name__ == "__main__":
    raise SystemExit(main())
