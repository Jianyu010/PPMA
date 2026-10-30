"""One issue per model drift under a configured name (#2097).

The soak records a ``model_drift`` event the night the gateway starts answering a configured
model name with different weights (``tests/soak/fingerprint.py``): the same ``SOAK_MODEL`` over a
new ``system_fingerprint``. This step turns that event into one ``source/nightly`` issue, keyed by
``(name, old -> new)`` and marked in the body, so the next night of the same drift comments
nowhere and opens nothing — the drift is filed once, not once per night.

The issue is the owner's evidence, not a gate: filing fails soft (a ``::warning::`` and a run
summary line, never a red job), and the nights keep their old reports: history is never rewritten.

Standard library only; the GitHub REST API with the workflow's ``GITHUB_TOKEN``.

    python3 scripts/ci_model_drift.py --report <soak report.json> [--report ...] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

API = os.environ.get("GITHUB_API_URL", "https://api.github.com")
LABEL = "source/nightly"
MARKER = "<!-- model-drift: "
MAX_BODY = 4000


def _flat(value: Any, limit: int = 200) -> str:
    return " ".join(str(value).split())[:limit]


def drift_key(event: Mapping[str, Any]) -> str:
    """What makes two nights' events one event: the name and the two fingerprints."""
    return f"{_flat(event.get('name'))}|{_flat(event.get('old'), 64)}|{_flat(event.get('new'), 64)}"


def events(reports: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Each distinct drift across ``reports``, by key, with every night that saw it."""
    found: dict[str, dict[str, Any]] = {}
    for report in reports:
        event = report.get("model_drift")
        if not isinstance(event, Mapping) or not event.get("old") or not event.get("new"):
            continue
        if event.get("old") == event.get("new"):
            continue
        key = drift_key(event)
        entry = found.setdefault(key, {**dict(event), "nights": []})
        night = {
            "report": _flat(report.get("_path"), 300),
            "started_at": _flat((report.get("run") or {}).get("started_at")),
            "git_head": _flat((report.get("run") or {}).get("git_head")),
        }
        if night not in entry["nights"]:
            entry["nights"].append(night)
    return found


def title(event: Mapping[str, Any]) -> str:
    """One title per name: the fingerprints are in the body, not in searchable text."""
    return f"Model drift ({_flat(event.get('name'))})"


def body(event: Mapping[str, Any]) -> str:
    """The evidence: both fingerprints, the provider's version fields and the nights that saw it."""
    lines = [
        f"{MARKER}{drift_key(event)} -->",
        "",
        f"The configured model `{_flat(event.get('name'))}` answered with a different model "
        "between two nights: the provider reports another build of the weights behind the same "
        "name (#2097). Nothing in this repository changed; the gateway, its routing, its "
        "quantization or the upstream did.",
        "",
        "| | Fingerprint | Provider version |",
        "|---|---|---|",
        f"| before | `{_flat(event.get('old'), 64)}` | {_version(event.get('from_version'))} |",
        f"| after | `{_flat(event.get('new'), 64)}` | {_version(event.get('to_version'))} |",
        "",
        "Nights that saw the drift:",
        "",
    ]
    for night in event.get("nights") or []:
        lines.append(
            f"- {night.get('started_at') or 'unknown time'} at `{night.get('git_head') or '?'}` "
            f"({night.get('report')})"
        )
    lines += [
        "",
        "The nights' metric comparisons are `NO_BASELINE` from the drift on: a night is never "
        "compared with a baseline of another fingerprint (#2097). The old reports stay as "
        "history; the new fingerprint starts a baseline of its own.",
        "",
        "Close this issue once the new model is the intended one, so a later drift under the "
        "same name is filed again.",
    ]
    return "\n".join(lines)[:MAX_BODY]


def _version(version: Any) -> str:
    if not isinstance(version, Mapping):
        return "none reported"
    return f"`{_flat(version.get('field'))}` = `{_flat(version.get('value'))}`"


def plan(
    found: Mapping[str, Mapping[str, Any]], existing: Iterable[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Which drifts need an issue: only those no open ``Model drift`` issue already marks."""
    marked = set()
    for issue in existing:
        text = f"{issue.get('title') or ''}\n{issue.get('body') or ''}"
        for key in found:
            if f"{MARKER}{key} -->" in text:
                marked.add(key)
    return [
        {"key": key, "title": title(event), "body": body(event)}
        for key, event in sorted(found.items())
        if key not in marked
    ]


class GitHub:
    """The two REST calls the drift step needs."""

    def __init__(self, repo: str, token: str) -> None:
        self.repo = repo
        self.token = token

    def call(self, method: str, path: str, body: Any = None) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(f"{API}/repos/{self.repo}{path}", data, method=method)
        request.add_header("Authorization", f"Bearer {self.token}")
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        if data is not None:
            # Without this urllib labels the body form-encoded and GitHub reads no field.
            request.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
        return json.loads(raw) if raw else None

    def open_drift_issues(self) -> list[dict[str, Any]]:
        """Open ``source/nightly`` issues, so a filed drift is never filed twice."""
        issues = self.call(
            "GET", f"/issues?state=open&labels={urllib.parse.quote(LABEL)}&per_page=100"
        )
        found = [
            issue
            for issue in issues or []
            if isinstance(issue, Mapping) and "pull_request" not in issue
        ]
        return [dict(issue) for issue in found]

    def file(self, entry: Mapping[str, Any]) -> dict[str, Any]:
        filed: dict[str, Any] = self.call(
            "POST",
            "/issues",
            {"title": entry["title"], "body": entry["body"], "labels": [LABEL, "type/ci"]},
        )
        return filed


def _load(paths: Iterable[Path]) -> list[dict[str, Any]]:
    reports = []
    for path in paths:
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"::warning::could not read {path}: {exc}")
            continue
        if isinstance(loaded, dict):
            loaded["_path"] = path.name
            reports.append(loaded)
    return reports


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, action="append", default=[])
    parser.add_argument("--report-dir", type=Path, help="every soak-*.json in this directory")
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    paths = list(args.report)
    if args.report_dir is not None:
        paths += sorted(
            path
            for path in args.report_dir.glob("soak-*.json")
            if not path.name.endswith(".cassette.json")
        )
    found = events(_load(paths))
    if not found:
        print("no model drift in the given reports")
        return 0
    summary = [
        f"- `{entry['name']}` {entry.get('old')} -> {entry.get('new')}" for entry in found.values()
    ]
    print(f"model drift: {len(found)}", *summary, sep="\n")
    if args.dry_run:
        for entry in found.values():
            print(title(entry))
        return 0
    token = os.environ.get("GITHUB_TOKEN", "")
    if not args.repo or not token:
        print("::warning::no GITHUB_REPOSITORY or GITHUB_TOKEN; the drift is not filed")
        return 0
    api = GitHub(args.repo, token)
    try:
        todo = plan(found, api.open_drift_issues())
    except Exception as exc:  # an API failure must not fail the night
        print(f"::warning::could not list open issues, nothing filed: {exc}")
        return 0
    for entry in todo:
        try:
            filed = api.file(entry)
        except Exception as exc:
            print(f"::warning::could not file {entry['title']}: {exc}")
            continue
        print(f"filed {entry['title']}: #{filed.get('number')}")
    if not todo:
        print("every drift is already filed")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
