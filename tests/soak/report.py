"""The soak's JSON report: checks, metrics and the comparison with the previous night (#330).

One file per night, ``<out>/soak-<UTC stamp>.json``, next to the night's cassette
(``soak-<stamp>.cassette.json``). The previous night is the newest earlier report in the same
directory from the same agent and model (a model change starts a new baseline, ADR-0021
Amendment 3 point 3) unless one is named. ``passed`` is the AND of the checks; the comparison's
breaches are reported beside it and never change it.
"""

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from tests.soak.checks import Check
from tests.soak.metrics import compare

FORMAT = 1
PREFIX = "soak-"


def git_head() -> str | None:
    """The explicitly bound test commit, or the checkout's commit when git can tell.

    API-tarball executors deliberately have no ``.git`` directory.  Their trusted workflow sets
    ``PPMA_TESTED_SHA`` to the exact workflow commit, so the report remains SHA-bound.
    """
    explicit = os.environ.get("PPMA_TESTED_SHA", "").strip().lower()
    if explicit:
        if re.fullmatch(r"[0-9a-f]{40}", explicit) is None:
            raise ValueError("PPMA_TESTED_SHA must be a full 40-character commit SHA")
        return explicit
    try:
        done = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() or None


def previous_report(
    out: Path,
    *,
    before: Path | None = None,
    agent: str | None = None,
    agent_model: str | None = None,
) -> Path | None:
    """The newest ``soak-*.json`` report in ``out`` (other than ``before``), or ``None``.

    With ``agent``, only a report whose run had that agent and ``agent_model`` counts; a report
    that cannot be read is skipped then.
    """
    reports = sorted(
        path
        for path in out.glob(f"{PREFIX}*.json")
        if not path.name.endswith(".cassette.json") and path != before
    )
    if agent is None:
        return reports[-1] if reports else None
    for path in reversed(reports):
        try:
            run = json.loads(path.read_text(encoding="utf-8")).get("run") or {}
        except (OSError, ValueError, AttributeError):
            continue
        if run.get("agent") == agent and run.get("agent_model") == agent_model:
            return path
    return None


def build_report(
    *,
    run: dict[str, Any],
    checks: list[Check],
    metrics: dict[str, Any],
    previous: Path | None,
) -> dict[str, Any]:
    """The report dict; ``previous`` is read for its ``metrics`` when given.

    A previous report that is missing or not valid JSON is treated as no previous night (and
    named in ``previous_error``), so it never costs the night its own report.
    """
    before: dict[str, Any] | None = None
    previous_error: str | None = None
    if previous is not None:
        try:
            loaded = json.loads(previous.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            previous_error = f"{previous}: {exc!r}"
        else:
            metrics_before = loaded.get("metrics") if isinstance(loaded, dict) else None
            if isinstance(metrics_before, dict):
                before = metrics_before
            else:
                previous_error = f"{previous}: no metrics object"
    return {
        "format": FORMAT,
        "run": run,
        "passed": all(check.ok for check in checks),
        "checks": [check.render() for check in checks],
        "metrics": metrics,
        "previous": str(previous) if before is not None else None,
        "previous_error": previous_error,
        "comparison": compare(before, metrics),
    }


def write_report(path: Path, report: dict[str, Any]) -> None:
    """Write ``report`` as indented, key-sorted JSON, atomically (no half-written report)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    partial.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    partial.replace(path)


def summary(report: dict[str, Any]) -> str:
    """A few lines for the terminal: verdict, failed checks, key metrics, breaches."""
    metrics = report["metrics"]
    lines = [
        f"soak: {'PASS' if report['passed'] else 'FAIL'} "
        f"(agent {report['run'].get('agent')}, model {report['run'].get('agent_model')}, "
        f"{metrics['wall_seconds']}s)",
        f"  calls={metrics['model_calls']} asks={metrics['asks']} hits={metrics['hits']} "
        f"misses={metrics['misses']} reasks={metrics['reasks']} "
        f"correction_rate={metrics['correction_rate']} retries={metrics['retries']} "
        f"failed_asks={metrics['failed_asks']} failed_decisions={metrics['failed_decisions']} "
        f"empty_decisions={metrics['empty_decisions']} asks_per_event={metrics['asks_per_event']}",
        f"  flow_holds={metrics.get('flow_holds', 0)} (ask {metrics.get('flow_holds_ask', 0)}, "
        f"deny {metrics.get('flow_holds_deny', 0)}) "
        f"engine_refusals={metrics.get('engine_refusals', 0)}",
    ]
    workers = metrics.get("workers") or {}
    if workers:
        live = workers.get("live") or {}
        routing = workers.get("routing") or {}
        cache = workers.get("mission_cache") or {}
        lines.append(
            f"  workers {'on' if workers.get('enabled') else 'off'}: live "
            + " ".join(f"{k}={live.get(k, 0)}" for k in ("idle", "running", "pending"))
            + " routing "
            + " ".join(f"{k}={routing.get(k, 0)}" for k in ("app_id", "link", "fresh", "conflict"))
            + f" mission_cache read={cache.get('read_tokens', 0)}"
            f" write={cache.get('write_tokens', 0)}"
        )
    for check in report["checks"]:
        if not check["ok"]:
            lines.append(f"  FAILED {check['group']}/{check['name']}: {check['details'][:3]}")
    comparison = report["comparison"]
    if report.get("previous_error"):
        lines.append(f"  previous report unreadable, not compared: {report['previous_error']}")
    elif report["previous"] is None:
        lines.append("  no previous report to compare with")
    else:
        breaches = comparison["breaches"]
        lines.append(f"  vs {report['previous']}: breaches {breaches or 'none'}")
    return "\n".join(lines)
