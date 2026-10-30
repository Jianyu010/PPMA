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
from tests.soak.fingerprint import comparison as fingerprint_comparison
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
    fingerprint: str | None = None,
    verified_only: bool = False,
) -> Path | None:
    """The newest ``soak-*.json`` report in ``out`` (other than ``before``), or ``None``.

    With ``agent``, only a report whose run had that agent and ``agent_model`` counts; a report
    that cannot be read is skipped then. With ``fingerprint``, only a report of the same model
    counts too (#2097): a night under a new fingerprint starts a new baseline instead of
    comparing with a different model, and the old reports stay as history. With ``verified_only``,
    only a night whose probes named the model counts: that is the night a drift is measured
    against, so one ``NO_DATA`` or unverified night cannot hide a swap behind it.
    """
    reports = sorted(
        path
        for path in out.glob(f"{PREFIX}*.json")
        if not path.name.endswith(".cassette.json") and path != before
    )
    if agent is None and fingerprint is None and not verified_only:
        return reports[-1] if reports else None
    for path in reversed(reports):
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, AttributeError):
            continue
        if not isinstance(loaded, dict):
            continue
        run = loaded.get("run") or {}
        if agent is not None and (
            run.get("agent") != agent or run.get("agent_model") != agent_model
        ):
            continue
        recorded = loaded.get("fingerprint")
        recorded = recorded if isinstance(recorded, dict) else {}
        if fingerprint is not None and recorded.get("model_fingerprint") != fingerprint:
            continue
        if verified_only and recorded.get("state") != "verified":
            continue
        return path
    return None


def report_fingerprint(path: Path | None) -> Any:
    """The ``fingerprint`` object a report recorded, or ``None`` for an old report without one."""
    if path is None:
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return loaded.get("fingerprint") if isinstance(loaded, dict) else None


def build_report(
    *,
    run: dict[str, Any],
    checks: list[Check],
    metrics: dict[str, Any],
    previous: Path | None,
    fingerprint: dict[str, Any] | None = None,
    drift_against: Any = None,
) -> dict[str, Any]:
    """The report dict; ``previous`` is read for its ``metrics`` when given.

    A previous report that is missing or not valid JSON is treated as no previous night (and
    named in ``previous_error``), so it never costs the night its own report.

    With ``fingerprint``, the night records which model answered and the metrics are compared
    only with a previous night of the same fingerprint (#2097): a different or unverified model
    is ``NO_BASELINE`` with its reason, and its breaches are dropped rather than reported against
    the wrong model. ``drift_against`` is the last night under this name whatever its
    fingerprint — the baseline is filtered by fingerprint, so only that one still remembers the
    model the name used to answer with, and only it can name a drift.
    """
    before: dict[str, Any] | None = None
    previous_fingerprint: Any = None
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
            if isinstance(loaded, dict):
                previous_fingerprint = loaded.get("fingerprint")
    comparison = compare(before, metrics)
    drift = None
    if fingerprint is not None:
        verdict = fingerprint_comparison(previous_fingerprint, fingerprint)
        transition = fingerprint_comparison(drift_against, fingerprint)
        if transition["state"] == "DRIFT":
            # The name now answers with another model: nothing this night measures is comparable
            # with what the name measured before, even if an old baseline of this fingerprint
            # still exists further back.
            verdict = transition
            drift = transition["event"]
        comparison = {**comparison, "state": verdict["state"], "reason": verdict["reason"]}
        if verdict["state"] != "COMPARED":
            comparison = {**comparison, "metrics": {}, "breaches": []}
    return {
        "format": FORMAT,
        "run": run,
        "passed": all(check.ok for check in checks),
        "checks": [check.render() for check in checks],
        "metrics": metrics,
        "previous": str(previous) if before is not None else None,
        "previous_error": previous_error,
        "comparison": comparison,
        "fingerprint": fingerprint,
        "model_drift": drift,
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
    fingerprint = report.get("fingerprint")
    if isinstance(fingerprint, dict):
        lines.append(
            f"  model fingerprint {fingerprint.get('model_fingerprint') or 'none'} "
            f"({fingerprint.get('state')})"
        )
    comparison = report["comparison"]
    if report.get("previous_error"):
        lines.append(f"  previous report unreadable, not compared: {report['previous_error']}")
    elif comparison.get("state") in ("NO_BASELINE", "DRIFT"):
        lines.append(f"  not compared: {comparison.get('reason')}")
    elif report["previous"] is None:
        lines.append("  no previous report to compare with")
    else:
        breaches = comparison["breaches"]
        lines.append(f"  vs {report['previous']}: breaches {breaches or 'none'}")
    return "\n".join(lines)
