"""Build the strict ``run.json`` envelope from trusted per-scenario reports (#1287).

The #1287 publisher (``scripts/ci_regression_publish.py``) accepts only a
complete, three-repeat green ``run.json``; nothing in the repository wrote that
envelope. The scenario runner writes a different report
(``scenario-execution.json``) and the trusted vote layer
(``tests/scenarios/report.py::render_scenario``) renders one report per
scenario. This module joins those reports into the publisher's envelope,
projecting only allowlisted fields and refusing every failed, partial or
unmeasured input.

No model or network call and no GitHub write. Nothing here proves that a
genuine runner executed or that a provider reported the tokens: the values are
whatever the trusted reports contain, and an absent token count stays absent
instead of becoming a zero.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from scripts.ci_regression_measurement import (
    join_task_measurements,
    validate_measurement_payload,
    write_measurement,
)
from scripts.ci_regression_metrics import (
    FORMAT,
    HASH_RE,
    METRICS,
    SECRET_RE,
    MetricsError,
    _identifier,
    _metric,
    _nonempty,
    _read_json,
    _timestamp,
    extract,
)
from scripts.ci_regression_publish import MAX_PUBLISH_RECORDS

SHA_RE = re.compile(r"[0-9a-f]{40}\Z")
SCENARIO_ID_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
PUBLISHABLE_TIERS = ("weekly", "biweekly")
ENVIRONMENT_FIELDS = ("id", "os_version", "architecture", "runner_class")
CASE_STATUSES = ("active", "probation", "quarantined", "retired")
CASE_VERDICTS = ("PASS", "FAIL", "BLOCKED", "STALE")
REQUIRED_ATTEMPT_METRICS = ("model_calls", "input_tokens", "output_tokens", "wall_seconds")
PLANNED_REPEATS = 3


def _run_identity(actions_run_id: Any, attempt: Any) -> str:
    if (
        type(actions_run_id) is not int
        or actions_run_id <= 0
        or type(attempt) is not int
        or attempt <= 0
    ):
        raise MetricsError("invalid trusted Actions run identity")
    return f"actions-{actions_run_id}-{attempt}"


def _environment(value: Any) -> dict[str, str]:
    if not isinstance(value, Mapping) or set(value) != set(ENVIRONMENT_FIELDS):
        raise MetricsError("environment fingerprint needs exactly " + ", ".join(ENVIRONMENT_FIELDS))
    return {
        field: _identifier(value[field], f"environment.{field}") for field in ENVIRONMENT_FIELDS
    }


def _pin_identity(pin: Any, sha: str) -> dict[str, str]:
    """Validate one ``EvidencePin`` and return its run-level identity fields."""
    if not isinstance(pin, Mapping):
        raise MetricsError("scenario report row has no evidence pin")
    if pin.get("sha") != sha:
        raise MetricsError("stale scenario report SHA: evidence belongs to another commit")
    identity = {
        field: _identifier(pin.get(field), field)
        for field in ("platform", "backend", "agent", "model")
    }
    # The judge is part of the baseline key: mixed judge identities in one run
    # would silently compare two different rubrics.
    if (pin.get("judge_model") is None) != (pin.get("rubric_version") is None):
        raise MetricsError("scenario report row has a partial judge pin")
    for field in ("judge_model", "rubric_version"):
        marked = pin.get(field)
        if marked is not None:
            identity[field] = _identifier(marked, field)
    return identity


def _validated_attempts(row: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Refuse unaccounted retries even in cases excluded from the baseline."""
    # Absence is not evidence of zero physical calls, especially for a
    # non-active case that is excluded from the published baseline.
    if "attempts" not in row:
        raise MetricsError("missing attempt evidence in scenario report")
    attempts = row["attempts"]
    if not isinstance(attempts, list):
        raise MetricsError("invalid attempt evidence in scenario report")
    if any(not isinstance(attempt, Mapping) for attempt in attempts):
        raise MetricsError("invalid attempt row in scenario report")
    if any(
        type(attempt.get("retry")) is not int or attempt["retry"] not in (0, 1)
        for attempt in attempts
    ):
        raise MetricsError("invalid retry marker in scenario report")
    # Every physical attempt costs usage, including attempts of cases that
    # are not eligible for the baseline. Never silently drop a retry: the
    # green envelope refuses it, and --measurement-out accounts it in the
    # #2052 ledger so the cost stays visible.
    if any(attempt["retry"] == 1 for attempt in attempts):
        raise MetricsError(
            "physical retry stays out of the green envelope; account it via --measurement-out"
        )
    return attempts


def _attempts(planned: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Project the three planned attempts of an active case."""
    if not planned:
        raise MetricsError("active case has no attempt evidence")
    if any(type(attempt.get("repeat")) is not int for attempt in planned):
        raise MetricsError("invalid repeat number in scenario report")
    repeats = sorted(attempt["repeat"] for attempt in planned)
    if len(planned) != PLANNED_REPEATS or repeats != list(range(1, PLANNED_REPEATS + 1)):
        raise MetricsError("active case needs exactly three contiguous green repeats")
    projected: list[dict[str, Any]] = []
    for attempt in planned:
        if attempt.get("verdict") != "PASS":
            raise MetricsError("incomplete or non-passing repeat in a green case")
        values = attempt.get("metrics")
        if not isinstance(values, Mapping):
            raise MetricsError("missing attempt metrics in scenario report")
        metrics = {name: _metric(values.get(name), name) for name in METRICS}
        absent = [name for name in REQUIRED_ATTEMPT_METRICS if metrics[name] is None]
        if absent:
            # Never invent a zero for a metric the runner did not observe.
            raise MetricsError(
                "required attempt metric missing from the real observation: " + ", ".join(absent)
            )
        projected.append({"repeat": attempt["repeat"], "verdict": "PASS", "metrics": metrics})
    return projected


def _case_row(row: Any, base: Mapping[str, str], sha: str, revision: str | None) -> dict[str, Any]:
    """Project one rendered case row, keeping only envelope fields."""
    if not isinstance(row, Mapping):
        raise MetricsError("invalid case row in scenario report")
    case_id = _nonempty(row.get("id"), "case.id")
    if not SCENARIO_ID_RE.fullmatch(case_id) or SECRET_RE.search(case_id):
        raise MetricsError("unsafe case identity in scenario report")
    pin = row.get("evidence_pin")
    if not isinstance(pin, Mapping) or _pin_identity(pin, sha) != base:
        raise MetricsError("case evidence pin disagrees with its scenario report")
    case_hash = pin.get("case_hash")
    if not isinstance(case_hash, str) or not HASH_RE.fullmatch(case_hash):
        raise MetricsError("case_hash must be SHA-256 of executable case and fixtures")
    status = row.get("status")
    if status not in CASE_STATUSES:
        raise MetricsError("unknown case status in scenario report")
    verdict = row.get("verdict")
    if verdict not in CASE_VERDICTS:
        raise MetricsError("unknown case verdict in scenario report")
    # Validate all physical attempt markers before filtering non-active cases.
    # A quarantined/probation/retired case is not baseline-eligible, but its
    # retry costs must not disappear from an otherwise green report.
    observed_attempts = _validated_attempts(row)
    # A non-active case is omitted from the published envelope. Its physical
    # attempts are refused here and accounted in the #2052 measurement ledger
    # (--measurement-out), never silently dropped from run-wide usage.
    if status != "active" and observed_attempts:
        raise MetricsError(
            "non-active physical attempts are ledger-accounted, not envelope-eligible"
        )
    attempts: list[dict[str, Any]] = []
    if status == "active":
        if verdict != "PASS":
            raise MetricsError("non-green active case in completed run")
        attempts = _attempts(observed_attempts)
        if revision is None and any(
            attempt["metrics"]["cost_usd"] is not None for attempt in attempts
        ):
            raise MetricsError("cost_usd needs an identifiable cost_model revision")
    return {
        "case": {
            "id": case_id,
            "case_hash": case_hash,
            "status": status,
            "verdict": verdict,
            "attempts": attempts,
        },
        "identity": dict(base),
    }


def _scenario(
    scenario_id: Any, report: Any, *, sha: str, tier: str, run_id: str, revision: str | None
) -> dict[str, Any]:
    if not isinstance(report, Mapping):
        raise MetricsError("scenario report must be a JSON object")
    if not isinstance(scenario_id, str) or not SCENARIO_ID_RE.fullmatch(scenario_id):
        raise MetricsError("invalid scenario identity")
    if SECRET_RE.search(scenario_id):
        raise MetricsError("unsafe scenario identity")
    if report.get("sha") != sha:
        raise MetricsError("stale scenario report SHA: evidence belongs to another commit")
    if report.get("tier") != tier:
        raise MetricsError("scenario report was assessed on a different cadence")
    if report.get("run_id") != run_id:
        raise MetricsError("scenario report is not from the trusted Actions run/attempt")
    if report.get("verdict") != "PASS":
        raise MetricsError("non-green scenario report is not publishable evidence")
    base = _pin_identity(report.get("evidence_pin"), sha)
    rows = report.get("cases")
    if not isinstance(rows, list) or not rows:
        raise MetricsError("green scenario report has no case evidence")
    parsed = [_case_row(row, base, sha, revision) for row in rows]
    seen: set[str] = set()
    for item in parsed:
        if item["case"]["id"] in seen:
            raise MetricsError("duplicate case identity in scenario report")
        seen.add(item["case"]["id"])
    if not any(item["case"]["status"] == "active" for item in parsed):
        raise MetricsError("green scenario has no active case metrics")
    return {
        "id": scenario_id,
        "verdict": "PASS",
        # Non-active cases are validated above but never emitted: the envelope
        # contract gives every case nonempty attempts, and a probation,
        # quarantined or retired case can never enter a baseline anyway.
        "cases": [item["case"] for item in parsed if item["case"]["status"] == "active"],
        "identity": parsed[0]["identity"],
    }


def build_run(
    reports: Sequence[tuple[str, Mapping[str, Any]]],
    *,
    sha: str,
    tier: str,
    actions_run_id: int,
    attempt: int,
    started_at: Any,
    finished_at: Any,
    environment: Mapping[str, Any],
    cost_model_revision: str | None = None,
) -> tuple[dict[str, Any], int]:
    """Return the publisher's envelope and the count of publishable records.

    Every disagreement between the trusted caller, the reports and the
    publisher contract is a refusal, never a warning or a dropped row.
    """
    if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
        raise MetricsError("requires a full lowercase commit SHA")
    if tier not in PUBLISHABLE_TIERS:
        raise MetricsError(
            "only weekly/biweekly cadences plan three repeats per case; a nightly run plans one"
        )
    run_id = _run_identity(actions_run_id, attempt)
    started, finished = _timestamp(started_at), _timestamp(finished_at)
    if started > finished:
        raise MetricsError("run finishes before it starts")
    fingerprint = _environment(environment)
    revision = (
        None
        if cost_model_revision is None
        else _identifier(cost_model_revision, "cost_model.revision")
    )
    if not reports:
        raise MetricsError("no scenario reports")
    scenarios: list[dict[str, Any]] = []
    seen: set[str] = set()
    for scenario_id, report in reports:
        scenario = _scenario(
            scenario_id, report, sha=sha, tier=tier, run_id=run_id, revision=revision
        )
        if scenario["id"] in seen:
            raise MetricsError("duplicate scenario identity")
        seen.add(scenario["id"])
        scenarios.append(scenario)
    common = scenarios[0]["identity"]
    if any(scenario["identity"] != common for scenario in scenarios[1:]):
        raise MetricsError("scenario reports disagree on the run identity pin")
    run: dict[str, Any] = {
        "schema_version": FORMAT,
        "run_id": run_id,
        "sha": sha,
        "started_at": started.isoformat(),
        "finished_at": finished.isoformat(),
        "platform": common["platform"],
        "backend": common["backend"],
        "agent": common["agent"],
        "model": common["model"],
        "judge": {
            "model": common.get("judge_model"),
            "rubric_version": common.get("rubric_version"),
        },
        "environment": fingerprint,
        "cost_model": None if revision is None else {"revision": revision},
        "verdict": "PASS",
        "scenarios": [
            {"id": scenario["id"], "verdict": "PASS", "cases": scenario["cases"]}
            for scenario in scenarios
        ],
    }
    # The publisher is the authority: refuse to emit an envelope it would
    # reject even if a later edit adds a field the checks above do not know.
    records = extract(run, sha)
    if not records:
        raise MetricsError("produced run.json has no publishable records")
    if len(records) > MAX_PUBLISH_RECORDS:
        raise MetricsError(
            f"produced run.json exceeds the publisher's {MAX_PUBLISH_RECORDS}-record cap"
        )
    return run, len(records)


def write_run(run: Mapping[str, Any], out: Path) -> None:
    """Atomically publish a complete, create-only run.json on the same filesystem.

    A killed writer can leave a private sibling temporary file, but never a
    truncated final run.json. A later invocation can retry without overwriting
    another producer's final file. Hard links are required for create-only
    publication: a filesystem without them fails closed.
    """
    if out.is_symlink() or out.exists():
        raise MetricsError("run.json output must be a new file")
    staged: Path | None = None
    try:
        # A sibling temporary file guarantees the final link stays on the same
        # filesystem. NamedTemporaryFile creates it exclusively and privately.
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=out.parent,
            prefix=f".{out.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            staged = Path(stream.name)
            json.dump(run, stream, indent=2, sort_keys=True, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        # The staging inode starts 0600. Set an explicit, non-secret metric
        # artifact mode before publication so another runner UID can read it.
        # A chmod failure must not expose a final path with unusable permissions.
        os.chmod(staged, 0o644)
        # Unlike os.replace/rename, link is atomic AND refuses an existing
        # destination, including one another writer created during staging.
        # No reader can ever observe a partially serialized final file.
        os.link(staged, out)
    except (OSError, TypeError, ValueError) as exc:
        raise MetricsError(f"run.json could not be written ({type(exc).__name__})") from exc
    finally:
        if staged is not None:
            try:
                staged.unlink(missing_ok=True)
            except OSError as exc:
                # Do not mask the original write failure or turn an already
                # published, complete run.json into a false BLOCKED result.
                # The leftover private-name temp is not uploadable evidence.
                # A closed/broken warning stream must not mask the original
                # write failure or make an already published run look BLOCKED.
                with contextlib.suppress(OSError, ValueError):
                    print(
                        f"WARNING: run.json temporary cleanup failed ({type(exc).__name__})",
                        file=sys.stderr,
                    )


def main(argv: list[str] | None = None) -> int:
    """Join trusted scenario reports into the publisher's envelope."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--expected-sha", required=True)
    parser.add_argument("--tier", required=True)
    parser.add_argument("--actions-run-id", type=int, required=True)
    parser.add_argument("--attempt", type=int, required=True)
    parser.add_argument("--started-at", required=True)
    parser.add_argument("--finished-at", required=True)
    parser.add_argument("--environment-id", required=True)
    parser.add_argument("--os-version", required=True)
    parser.add_argument("--architecture", required=True)
    parser.add_argument("--runner-class", required=True)
    parser.add_argument("--cost-model-revision")
    parser.add_argument(
        "--measurement-out",
        type=Path,
        help="also join the reports into #2052's measurement ledger payload",
    )
    parser.add_argument(
        "--measurement-source",
        help="pinned measurement-source revision every ledger attempt must carry",
    )
    parser.add_argument(
        "--scenario",
        nargs=2,
        action="append",
        required=True,
        metavar=("ID", "REPORT"),
        help="scenario slug and its render_scenario JSON file; repeatable",
    )
    args = parser.parse_args(argv)
    measurement: dict[str, Any] | None = None
    envelope_error: MetricsError | None = None
    run: dict[str, Any] = {}
    records = 0
    try:
        reports = [(scenario_id, _read_json(Path(path))) for scenario_id, path in args.scenario]
        if args.measurement_out is not None:
            if not args.measurement_source:
                raise MetricsError("--measurement-out requires a pinned --measurement-source")
            measurement = join_task_measurements(
                reports,
                sha=args.expected_sha,
                tier=args.tier,
                run_id=_run_identity(args.actions_run_id, args.attempt),
                started_at=args.started_at,
                finished_at=args.finished_at,
                environment={
                    "os_version": args.os_version,
                    "architecture": args.architecture,
                    "runner_class": args.runner_class,
                },
                environment_id=args.environment_id,
                price_revision=args.cost_model_revision,
                measurement_source=args.measurement_source,
            )
            validate_measurement_payload(measurement)
        try:
            run, records = build_run(
                reports,
                sha=args.expected_sha,
                tier=args.tier,
                actions_run_id=args.actions_run_id,
                attempt=args.attempt,
                started_at=args.started_at,
                finished_at=args.finished_at,
                environment={
                    "id": args.environment_id,
                    "os_version": args.os_version,
                    "architecture": args.architecture,
                    "runner_class": args.runner_class,
                },
                cost_model_revision=args.cost_model_revision,
            )
        except MetricsError as exc:
            # The green envelope stays strict: retries and failed repeats are
            # accounted in the #2052 measurement ledger instead of silently
            # dropped, so a refusal here no longer hides their cost.
            envelope_error = exc
        if measurement is not None:
            write_measurement(args.measurement_out, measurement)
        if envelope_error is not None:
            raise envelope_error
        write_run(run, args.out)
    except (MetricsError, TypeError, KeyError, ValueError, OSError, AttributeError) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    print(
        json.dumps(
            {
                "state": "READY",
                "run_id": run["run_id"],
                "sha": run["sha"],
                "scenario_count": len(run["scenarios"]),
                "record_count": records,
                "measurement_cases": (None if measurement is None else len(measurement["cases"])),
                "mode": "advisory",
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
