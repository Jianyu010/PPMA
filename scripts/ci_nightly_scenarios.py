"""The night's impact-selection inputs: the last green SHA and the paths changed since (#2095).

``python -m tests.scenarios run --impact`` narrows a night to the protected core, the cases its
changed paths name and a deterministic sample of the rest (§8.2). It needs two inputs the night
cannot take from git — the night fetches the tree as an API tarball, because github.com stalls on
the gate box (#892): the last green Nightly's SHA and the paths that changed between it and the
candidate.

This preparer writes both. It never fails the lane: a diff it cannot read is *less* knowledge of
what changed, and the runner's own rule for that is fail open — every applicable case of the tier,
which on a nightly-tier row is the protected core and nothing worse. The compare's ``files`` array
is one list capped at 300, so a full list is a truncated diff and is treated like a missing one: a
short list would silently narrow the night. A compare that says the candidate is not ahead of the
base (``behind``, ``diverged``) is not a description of *changed since the base* either, so it
fails open too.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

from scripts.ci_api import Api, ApiError

API_BASE = os.environ.get("GITHUB_API_URL", "https://api.github.com")

WORKFLOW = "nightly.yml"
"""The workflow whose last success is the night's base."""

FILES_CAP = 300
"""GitHub's compare endpoint caps its one ``files`` list here: a full list may be truncated."""


class Reader(Protocol):
    """The one read this module makes; a test answers it without the network."""

    def json(self, path: str) -> Any: ...


def last_green_sha(reader: Reader, *, workflow: str, candidate: str) -> str | None:
    """The head commit of the newest green run of ``workflow`` on main, never the candidate."""
    runs = reader.json(
        f"/actions/workflows/{urllib.parse.quote(workflow)}/runs"
        f"?branch=main&status=success&per_page=10"
    )
    for run in (runs or {}).get("workflow_runs") or []:
        sha = str(run.get("head_sha") or "")
        # The candidate is this night's own head; comparing it with itself describes no change.
        if sha and sha != candidate:
            return sha
    return None


ANCESTRY = frozenset({"ahead", "identical"})
"""The compare verdicts that make its file list the paths changed since ``base``. ``behind`` and
``diverged`` describe two branches, not a diff: the list is the merge-base diff, and a short one
would narrow the night by accident."""


def _compare(reader: Reader, base: str, head: str) -> tuple[str, list[str]]:
    """The compare's ancestry verdict and every file it names in its one ``files`` list."""
    both = f"{urllib.parse.quote(base, safe='')}...{urllib.parse.quote(head, safe='')}"
    compare = reader.json(f"/compare/{both}?per_page={FILES_CAP}")
    files = (compare or {}).get("files") or []
    status = str((compare or {}).get("status") or "")
    return status, [str(item.get("filename") or "") for item in files if item.get("filename")]


def changed_paths(reader: Reader, *, base: str, head: str) -> tuple[list[str], str | None]:
    """Every path the compare names, or ``([], reason)`` when the diff cannot be trusted."""
    status, paths = _compare(reader, base, head)
    if status not in ANCESTRY:
        return [], (
            f"{head[:7]} is {status or 'of unknown ancestry'} to {base[:7]}, so the compare "
            "describes no change; selecting every applicable case"
        )
    # A full list means more files exist than the endpoint reports: the list is short, and a
    # short list is the one failure mode that would silently narrow the night (fail open wins).
    if len(paths) >= FILES_CAP:
        return (
            [],
            f"the diff reaches GitHub's {FILES_CAP}-file cap; selecting every applicable case",
        )
    return sorted(set(paths)), None


def prepare(reader: Reader, *, candidate: str, workflow: str = WORKFLOW) -> dict[str, Any]:
    """The two inputs, or a fail-open receipt explaining why the night gets none."""
    result: dict[str, Any] = {
        "candidate_sha": candidate,
        "last_green_sha": None,
        "changed_paths": [],
        "state": "FAIL_OPEN",
        "reason": None,
    }
    try:
        base = last_green_sha(reader, workflow=workflow, candidate=candidate)
        if base is None:
            result["reason"] = (
                "no green Nightly before this candidate; the selection keeps its protected core"
            )
            return result
        paths, problem = changed_paths(reader, base=base, head=candidate)
        result["last_green_sha"] = base
        result["changed_paths"] = paths
        if problem is not None:
            result["reason"] = problem
            return result
    except (ApiError, ValueError, TypeError) as exc:
        # The lane keeps its protected core without a diff; a read that failed is not a red night.
        result["last_green_sha"] = None
        result["changed_paths"] = []
        result["reason"] = f"could not read the diff ({exc}); keeping the protected core"
        return result
    result["state"] = "OK"
    result["reason"] = f"{len(result['changed_paths'])} changed paths since {base}"
    return result


def summarize(report: dict[str, Any]) -> list[str]:
    """The night summary's lines for one ``scenario-execution.json`` (#2095)."""
    selection = report.get("selection") or {}
    selected = selection.get("selected") or []
    shadow = selection.get("shadow") or []
    lines = [
        # The lane names who ran this selection; the tier only says what it asked for (#2215).
        f"lane: {report.get('lane') or 'unknown'} — tier {report.get('tier') or 'unknown'}",
        f"selection: {selection.get('mode')} — {selection.get('reason')}",
        f"selected: {', '.join(selected) if selected else '(none)'}",
        f"shadow: {', '.join(shadow) if shadow else '(none)'}",
        f"reserved calls: {report.get('reserved_call_ceiling')}; "
        f"reason: {report.get('reason') or 'ran'}",
    ]
    for case in report.get("cases") or []:
        lines.append(f"  {case.get('scenario_id')}/{case.get('case_id')}: {case.get('state')}")
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    """Write the changed paths and the last green SHA for the night's impact selection."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--token", default=os.environ.get("GITHUB_TOKEN", ""))
    parser.add_argument("--candidate-sha", default=os.environ.get("GITHUB_SHA", ""))
    parser.add_argument("--workflow", default=WORKFLOW)
    parser.add_argument("--changed-paths-out", type=Path)
    parser.add_argument("--last-green-out", type=Path)
    parser.add_argument(
        "--summarize-report",
        type=Path,
        help="print the night summary for a finished scenario-execution.json, then exit",
    )
    args = parser.parse_args(argv)
    if args.summarize_report is not None:
        try:
            report = json.loads(args.summarize_report.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"nightly scenarios: report unreadable: {exc}", file=sys.stderr)
            return 1
        if not isinstance(report, dict):
            print("nightly scenarios: report is not an object", file=sys.stderr)
            return 1
        for line in summarize(report):
            print(line)
        return 0
    if args.changed_paths_out is None:
        parser.error("--changed-paths-out is required")
    if not args.repo or not args.token or not args.candidate_sha:
        print(
            "nightly scenarios: --repo, --token and --candidate-sha are required",
            file=sys.stderr,
        )
        return 2
    reader = Api(args.token, args.repo, base=API_BASE)
    result = prepare(reader, candidate=args.candidate_sha, workflow=args.workflow)
    # Both files are written empty on a fail-open, so the runner selects every applicable case
    # rather than reading a stale or half-written input from an earlier attempt.
    args.changed_paths_out.write_text(
        "".join(f"{path}\n" for path in result["changed_paths"]), encoding="utf-8"
    )
    if args.last_green_out is not None:
        args.last_green_out.write_text(f"{result['last_green_sha'] or ''}\n", encoding="utf-8")
    if result["state"] != "OK":
        print(f"::warning::impact selection inputs: {result['reason']}", file=sys.stderr)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
