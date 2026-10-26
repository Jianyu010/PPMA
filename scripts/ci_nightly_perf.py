"""Nightly real-model regression watchdog (stdlib only; never runs in PR CI).

Reads a SHA-bound synthetic soak report and up to three earlier *passing* reports from
the same agent, model and request budget. It deliberately compares normalized cost
proxies, not raw total tokens; USD cannot be inferred without trusted price data.
Missing baselines are reported as INCOMPLETE, never silently called healthy.

The caller invokes this only after a completed live-model soak, with issues:write.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import statistics
import sys
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote

TITLE = "Nightly model performance regression"
LABELS = ["source/nightly", "type/ci", "priority/high"]
METRICS = {
    # Relative increase plus an absolute noise floor; keep the baselines model-specific.
    "model_latency_p95_s": (0.50, 5.0),
    "tokens_per_ask": (0.35, 500.0),
    "failed_ask_rate": (0.02, 0.02),
}
HISTORY = 3
MAX_AGE_DAYS = 30
MAX_REPORT_SIZE = 2 * 1024 * 1024
REPORT = re.compile(r"soak-\d{8}T\d{12}Z\.json\Z")


def _number(value: object) -> float | None:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(value)
        or value < 0
    ):
        return None
    return float(value)


def _read(path: Path) -> dict[str, Any] | None:
    try:
        if path.stat().st_size > MAX_REPORT_SIZE:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    return data if isinstance(data, dict) else None


def _when(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return result.astimezone(UTC) if result.tzinfo else None


def _admitted(report: dict[str, Any]) -> bool:
    run, m = report.get("run"), report.get("metrics")
    return (
        report.get("passed") is True
        and isinstance(run, dict)
        and run.get("inference") == "record"
        and isinstance(run.get("agent"), str)
        and run["agent"].lower() not in {"fake", "replay", "fixture"}
        and isinstance(run.get("agent_model"), str)
        and run["agent_model"].lower() not in {"fake", "replay", "fixture"}
        and isinstance(m, dict)
        and (_number(m.get("asks")) or 0) > 0
        and (_number(m.get("model_calls")) or 0) > 0
    )


def _identity(report: dict[str, Any]) -> tuple[object, ...]:
    run = report["run"]
    return (
        run.get("agent"),
        run.get("agent_model"),
        run.get("max_calls"),
        run.get("agent_timeout"),
    )


def _metric(metrics: dict[str, Any], name: str) -> float | None:
    """Derive normalized values from historical format-1 reports when possible."""
    value = _number(metrics.get(name))
    if value is not None:
        return value
    asks = _number(metrics.get("asks"))
    if name == "tokens_per_ask" and asks and asks > 0:
        tokens_in = _number(metrics.get("input_tokens"))
        tokens_out = _number(metrics.get("output_tokens"))
        if tokens_in is not None and tokens_out is not None:
            return (tokens_in + tokens_out) / asks
    if name == "failed_ask_rate":
        # A format-1 report's ``failed_asks`` is its permanent failures, the same terminal
        # quantity the night's own rate counts (``retries`` are recovered asks; #1553 review F3),
        # so the fallback is the same ratio the later report writes itself.
        failures = _number(metrics.get("failed_asks"))
        if failures is not None and asks is not None and asks + failures > 0:
            return failures / (asks + failures)
    return None


def previous_reports(
    current: dict[str, Any], directory: Path, current_path: Path
) -> list[dict[str, Any]]:
    """Latest unique nights, excluding failures, future runs, reruns and other models."""
    start = _when(current["run"].get("started_at"))
    if start is None:
        raise ValueError("current report has no valid started_at")
    found: list[tuple[datetime, dict[str, Any]]] = []
    for path in directory.glob("soak-*.json"):
        if path == current_path or not REPORT.fullmatch(path.name):
            continue
        other = _read(path)
        if other is None or not _admitted(other) or _identity(other) != _identity(current):
            continue
        timestamp = _when(other["run"].get("started_at"))
        if (
            timestamp is None
            or timestamp.date() == start.date()
            or not start - timedelta(days=MAX_AGE_DAYS) <= timestamp < start
        ):
            continue
        found.append((timestamp, other))
    found.sort(key=lambda pair: pair[0], reverse=True)
    result: list[dict[str, Any]] = []
    seen_dates: set[str] = set()
    for stamp, item in found:
        # Repeat attempts on one UTC night must not overweight the baseline.
        date = stamp.date().isoformat()
        if date not in seen_dates:
            result.append(item)
            seen_dates.add(date)
        if len(result) == HISTORY:
            break
    return result


def assess(current: dict[str, Any], history: list[dict[str, Any]]) -> dict[str, Any]:
    """Return only SAFE metric aggregates, no responses, prompts or model credentials."""
    if not _admitted(current):
        raise ValueError("current soak is not a passing real-model recording")
    result: dict[str, Any] = {
        "status": "INCOMPLETE",
        "history_nights": len(history),
        "scope": {
            "agent": current["run"]["agent"],
            "model": current["run"]["agent_model"],
            "max_calls": current["run"]["max_calls"],
            "agent_timeout": current["run"].get("agent_timeout"),
        },
        "metrics": {},
        "breaches": [],
    }
    for name, (relative, absolute) in METRICS.items():
        now = _metric(current["metrics"], name)
        baselines = [
            value for past in history if (value := _metric(past["metrics"], name)) is not None
        ]
        if now is None or len(baselines) < HISTORY:
            result["metrics"][name] = {"status": "INCOMPLETE", "samples": len(baselines)}
            continue
        median = statistics.median(baselines)
        limit = max(median * (1.0 + relative), median + absolute)
        # Two conditions also prevent tiny near-zero baselines yielding noise alerts.
        breached = now > limit
        result["metrics"][name] = {
            "baseline_median": round(median, 4),
            "current": round(now, 4),
            "limit": round(limit, 4),
            "breached": breached,
            "samples": len(baselines),
        }
        if breached:
            result["breaches"].append(name)
    if result["breaches"]:
        result["status"] = "REGRESSION"
    elif all(row.get("status") != "INCOMPLETE" for row in result["metrics"].values()):
        result["status"] = "STABLE"
    return result


class GitHub:
    def __init__(self, repo: str, token: str) -> None:
        self.repo, self.token = repo, token

    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        base = os.environ.get("GITHUB_API_URL", "https://api.github.com")
        request = urllib.request.Request(
            f"{base}/repos/{self.repo}{path}",
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            data = response.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            raise ValueError("GitHub API reply too large")
        return json.loads(data) if data else None


class IssueAPI(Protocol):
    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any: ...


def alert_title(result: dict[str, Any]) -> str:
    """Scope alerts so replacing a model cannot erase another model's regression."""
    scope = result["scope"]
    digest = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()[:12]
    model = str(scope["model"]).replace("\n", " ")[:48]
    return f"{TITLE} ({model}, {digest})"


def _body(result: dict[str, Any], run_url: str, sha: str, marker: str) -> str:
    rows = [
        f"Automated real-model Nightly performance assessment for `{sha[:12]}`: [run]({run_url}).",
        f"Model/configuration: `{result['scope']}`.",
        f"Result: **{result['status']}**; baseline: "
        f"{result['history_nights']} prior passing, compatible nights.",
        "",
        "| Indicator | Baseline median | Current | Alert above | State |",
        "|---|---:|---:|---:|---|",
    ]
    for name, row in result["metrics"].items():
        if row.get("status") == "INCOMPLETE":
            rows.append(f"| `{name}` | — | — | — | INCOMPLETE ({row['samples']}/3) |")
        else:
            state = "REGRESSION" if row["breached"] else "OK"
            rows.append(
                f"| `{name}` | {row['baseline_median']} | {row['current']} | "
                f"{row['limit']} | {state} |"
            )
    rows += [
        "",
        "Token figures are consumption proxies, **not USD charges**. "
        "Compare only the same model/configuration. Missing evidence is not PASS.",
        "",
        marker,
    ]
    return "\n".join(rows)


def notify(gh: IssueAPI, result: dict[str, Any], run_url: str, sha: str, run_id: str) -> str:
    """One persistent issue; idempotent per run; incomplete nights never close an alert."""
    issue_path = f"/issues?state=open&labels={quote('source/nightly')}&per_page=100"
    issues = gh.call("GET", issue_path) or []
    title = alert_title(result)
    opened = next(
        (item for item in issues if item.get("title") == title and "pull_request" not in item),
        None,
    )
    if result["status"] == "INCOMPLETE":
        return "baseline incomplete; no issue state changed"
    if result["status"] == "STABLE":
        if opened is None:
            return "stable; no open alert"
        gh.call(
            "POST",
            f"/issues/{opened['number']}/comments",
            {"body": f"Recovered on [Nightly {run_id}]({run_url}); metrics have baselines."},
        )
        gh.call(
            "PATCH",
            f"/issues/{opened['number']}",
            {"state": "closed", "state_reason": "completed"},
        )
        return f"recovered; closed #{opened['number']}"
    marker = f"<!-- nightly-model-perf-run:{run_id} -->"
    body = _body(result, run_url, sha, marker)
    if opened is None:
        created = gh.call("POST", "/issues", {"title": title, "body": body, "labels": LABELS})
        return f"regression; opened #{created['number']}"
    # Avoid repeat notifications when the report job or workflow is retried.
    comments = gh.call("GET", f"/issues/{opened['number']}/comments?per_page=100") or []
    if marker in str(opened.get("body") or "") or any(
        marker in str(c.get("body") or "") for c in comments
    ):
        return f"regression; already reported #{opened['number']}"
    gh.call("POST", f"/issues/{opened['number']}/comments", {"body": body})
    return f"regression; updated #{opened['number']}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    current = _read(args.report)
    if current is None:
        raise SystemExit("invalid or missing current soak report")
    history = previous_reports(current, args.report.parent, args.report)
    result = assess(current, history)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    repo, token = os.environ.get("GITHUB_REPOSITORY", ""), os.environ.get("GITHUB_TOKEN", "")
    if not repo or not token:
        raise SystemExit("performance alerts require GITHUB_REPOSITORY and GITHUB_TOKEN")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    sha = os.environ.get("GITHUB_SHA", "")
    run_url = (
        f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{repo}/actions/runs/{run_id}"
    )
    message = notify(GitHub(repo, token), result, run_url, sha, run_id)
    print(f"model performance: {result['status']} ({message}); breaches={result['breaches']}")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
        stream.write("## Real-model performance watchdog\n\n")
        stream.write(_body(result, run_url, sha, "") + "\n\n")
        stream.write(message + "\n")
    # Advisory, never blocking: ADR-0021 Amendment 16 leaves the thresholds undecided and
    # report-only until #1287 supplies comparable real baselines and an owner approves a
    # threshold, so a regression warns and opens the issue but fails no night and withholds no
    # tag (#1553 owner policy).
    if result["status"] == "INCOMPLETE":
        print("::warning::Performance baseline incomplete; no regression PASS can be claimed")
    elif result["status"] == "REGRESSION":
        breaches = ", ".join(result["breaches"])
        print(f"::warning::model performance regression (advisory): {breaches}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
