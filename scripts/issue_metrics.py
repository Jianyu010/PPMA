"""Read-only GitHub issue snapshots and explicit per-module closure/age metrics."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import subprocess
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

REPOSITORY = "ThinkFlowLab/PPMA"


def instant(value: str) -> datetime:
    """Reject naive timestamps instead of depending on a runner's local timezone."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timezone required")
    return parsed.astimezone(UTC)


def percentile(values: list[float], fraction: float) -> float | None:
    """Nearest-rank quantile; a cohort with no closures has no closure percentile."""
    return sorted(values)[math.ceil(len(values) * fraction) - 1] if values else None


def summarize(
    snapshot: dict[str, Any], modules: list[str], overrides: dict[str, list[str]], days: int = 30
) -> dict[str, Any]:
    """Use completed closures in the window; keep open age, PRs and cancellations separate."""
    if snapshot["repository"] != REPOSITORY or days < 1:
        raise ValueError("invalid repository or cohort window")
    as_of = instant(snapshot["collected_at"])
    start = as_of - timedelta(days=days)
    buckets: dict[str, dict[str, Any]] = {
        name: {"closed_hours": [], "open_hours": [], "issues": [], "excluded_closures": 0}
        for name in [*modules, "unassigned"]
    }
    seen: set[int] = set()
    for issue in snapshot["issues"]:
        if "pull_request" in issue:
            continue
        number = issue["number"]
        if type(number) is not int or number in seen:
            raise ValueError("invalid or duplicate issue number")
        seen.add(number)
        created = instant(issue["created_at"])
        if created > as_of:
            raise ValueError("issue created after snapshot")
        labels = [x if isinstance(x, str) else x["name"] for x in issue["labels"]]
        owners = set(overrides.get(str(number), [])) | {
            label.removeprefix("module:") for label in labels if label.startswith("module:")
        }
        if owners - set(modules):
            raise ValueError("unknown module attribution")
        owners = owners or {"unassigned"}
        state = issue["state"]
        if state not in {"open", "closed"}:
            raise ValueError("invalid issue state")
        closed = instant(issue["closed_at"]) if issue.get("closed_at") else None
        if (state == "closed" and closed is None) or (
            closed is not None and not created <= closed <= as_of
        ):
            raise ValueError("invalid closure timestamp")
        for owner in owners:
            bucket = buckets[owner]
            bucket["issues"].append(number)
            if state == "open":
                bucket["open_hours"].append((as_of - created).total_seconds() / 3600)
            elif closed is not None and closed >= start:
                if issue.get("state_reason") == "completed":
                    bucket["closed_hours"].append((closed - created).total_seconds() / 3600)
                else:
                    bucket["excluded_closures"] += 1
    result: dict[str, Any] = {}
    for name, bucket in buckets.items():
        closed, opened = bucket.pop("closed_hours"), bucket.pop("open_hours")
        result[name] = {
            **bucket,
            "completed_count": len(closed),
            "open_count": len(opened),
            "cycle_p50_hours": percentile(closed, 0.5),
            "cycle_p90_hours": percentile(closed, 0.9),
            "open_age_p90_hours": percentile(opened, 0.9),
        }
    return {
        "repository": REPOSITORY,
        "as_of": as_of.isoformat(),
        "window_days": days,
        "unique_issue_count": len(seen),
        "snapshot_sha256": hashlib.sha256(
            json.dumps(snapshot, sort_keys=True).encode()
        ).hexdigest(),
        "modules": result,
        "definition": (
            "created_at to latest completed closed_at; open issues use age, not cycle time"
        ),
    }


def collect(output: Path) -> None:
    """Fetch every REST page, excluding PRs later; never mutate issues or expose tokens."""
    output.unlink(missing_ok=True)
    # Bound the entire gh process; --paginate has no silent first-page truncation.
    response = subprocess.run(
        [
            "gh",
            "api",
            "--paginate",
            "--slurp",
            f"repos/{REPOSITORY}/issues?state=all&per_page=100&sort=created&direction=asc",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=120,
    )
    if response.returncode:
        raise ValueError("GitHub issue snapshot unavailable")
    pages = json.loads(response.stdout)
    if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
        raise ValueError("invalid paginated issue response")
    snapshot = {
        "repository": REPOSITORY,
        "collected_at": datetime.now(UTC).isoformat(),
        "issues": [item for page in pages for item in page],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(snapshot, ensure_ascii=False) + "\n", encoding="utf-8")


def main() -> int:
    """Collect or summarize snapshots, leaving no stale success on failure."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["collect", "report"])
    parser.add_argument("--snapshot", type=Path, default=Path(".data/ci/issues.json"))
    parser.add_argument("--output", type=Path, default=Path(".data/ci/issue-metrics.json"))
    args = parser.parse_args()
    args.output.unlink(missing_ok=True)
    try:
        if args.command == "collect":
            collect(args.snapshot)
        else:
            config = tomllib.loads(Path("ci/quality-modules.toml").read_text(encoding="utf-8"))
            mapping = tomllib.loads(Path("ci/issue-module-map.toml").read_text(encoding="utf-8"))
            result = summarize(
                json.loads(args.snapshot.read_text(encoding="utf-8")),
                [m["id"] for m in config["modules"]],
                mapping["issues"],
            )
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        print(f"ISSUE_METRICS_FAILED: {type(exc).__name__}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
