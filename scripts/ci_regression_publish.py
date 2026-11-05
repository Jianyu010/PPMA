"""Stage allowlisted metric artifacts from a completed scenario run (#1287).

No model/network calls or GitHub writes. The trusted Nightly caller must pin
--expected-sha, --actions-run-id and --attempt from its own workflow context.
A staged directory is NOT evidence of a genuine run or authenticated upload.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from scripts.ci_regression_measurement import validate_measurement_payload
from scripts.ci_regression_metrics import (
    HASH_RE,
    MetricsError,
    _envelope,
    _identity,
    _read_json,
    _write_once,
    extract,
)

MAX_PUBLISH_RECORDS = 256


def stage_records(
    run_file: Path,
    output_dir: Path,
    *,
    expected_sha: str,
    actions_run_id: int,
    attempt: int,
    measurement_file: Path | None = None,
) -> dict[str, Any]:
    """Prepare only strict three-repeat green records, refusing partial uploads.

    An optional #2052 measurement ledger travels in the same artifact so the
    next runner can account retries and failures the green envelope refuses;
    it is re-validated here and staged create-only alongside the records.
    """
    if (
        type(actions_run_id) is not int
        or actions_run_id <= 0
        or type(attempt) is not int
        or attempt <= 0
    ):
        raise MetricsError("invalid trusted Actions run identity")
    expected_run_id = f"actions-{actions_run_id}-{attempt}"
    measurement: dict[str, Any] | None = None
    if measurement_file is not None:
        candidate = _read_json(measurement_file)
        if candidate.get("run_id") != expected_run_id or candidate.get("sha") != expected_sha:
            raise MetricsError("measurement ledger does not match this Actions run/attempt")
        measurement = validate_measurement_payload(candidate)
    run = _read_json(run_file)
    if run.get("run_id") != expected_run_id:
        raise MetricsError("run.json does not match trusted Actions run/attempt")
    if run.get("verdict") != "PASS":
        raise MetricsError("non-green scenario run is not publishable evidence")
    # Do not publish a passing subset when a forged/incomplete run claims
    # overall PASS but contains a failed scenario or an active failed case.
    # extract() deliberately skips such rows for offline history analysis.
    scenarios = run.get("scenarios")
    if not isinstance(scenarios, list) or not scenarios:
        raise MetricsError("missing complete green scenario evidence")
    for scenario in scenarios:
        if not isinstance(scenario, dict) or scenario.get("verdict") != "PASS":
            raise MetricsError("non-green scenario in completed run")
        cases = scenario.get("cases")
        if not isinstance(cases, list) or not cases:
            raise MetricsError("missing or empty scenario case evidence")
        for case in cases:
            if not isinstance(case, dict):
                raise MetricsError("invalid scenario case evidence")
            status = case.get("status")
            if status not in ("active", "probation", "quarantined", "retired"):
                raise MetricsError("unknown case status in completed run")
            if status == "active" and case.get("verdict") != "PASS":
                raise MetricsError("non-green active case in completed run")
            attempts = case.get("attempts")
            if status != "active":
                # extract() excludes non-active cases from the baseline. A
                # physical attempt there still consumes tokens and money. An
                # absent attempts field cannot prove zero physical spend: the
                # records stay strict and #2052's measurement ledger accounts
                # the spend instead of this green subset.
                if not isinstance(attempts, list) or attempts:
                    raise MetricsError(
                        "non-active physical attempts stay out of the published records"
                    )
            elif isinstance(attempts, list) and any(
                not isinstance(row, dict)
                or ("retry" in row and (type(row["retry"]) is not int or row["retry"] != 0))
                for row in attempts
            ):
                # The three statistical repeats are not the complete physical
                # cost if any row is a retry. The producer already refuses
                # these; protect direct publisher callers as well. The retry's
                # usage is accounted in #2052's measurement ledger, not here.
                raise MetricsError("physical retry stays out of the published records")
        if not any(case.get("status") == "active" for case in cases):
            raise MetricsError("green scenario has no active case metrics")
    records = extract(run, expected_sha)
    if not records or len(records) > MAX_PUBLISH_RECORDS:
        raise MetricsError("missing or excessive eligible metrics for publication")
    if any(record["repeat_count"] != 3 for record in records):
        raise MetricsError("metric publisher requires exactly three green repeats per case")

    # Stage privately, then reserve the output directory with an atomic mkdir.
    # os.rename(temporary, target) could replace a concurrently created empty
    # target on POSIX; never overwrite a destination, even in that race.
    # The workflow must upload only on successful READY_FOR_UPLOAD.
    if output_dir.is_symlink() or output_dir.exists():
        raise MetricsError("metric output must be a new directory under a real parent")
    try:
        parent = output_dir.parent.resolve(strict=True)
        if not parent.is_dir():
            raise MetricsError("metric output parent is not a directory")
        target = parent / output_dir.name
        if target.is_symlink() or target.exists():
            raise MetricsError("metric output already exists")
        temporary = Path(tempfile.mkdtemp(prefix=".regression-stage-", dir=parent))
    except OSError as exc:
        raise MetricsError("metric output directory unavailable") from exc
    target_created = False
    try:
        record_dir = temporary / "records"
        record_dir.mkdir(mode=0o700)
        for record in records:
            identity = _identity(record)
            # Identity is SHA-256 today; keep the on-disk contract fail-closed
            # if a later refactor changes the identity generator.
            if not re.fullmatch(HASH_RE, identity):
                raise MetricsError("unsafe metric record identity")
            _write_once(record_dir / f"{identity}.json", _envelope(record))
        # Exclusive directory creation is the no-clobber publication
        # reservation on Linux, macOS and Windows alike. A crash may leave a
        # quarantined output; only a successful CLI exit authorizes upload.
        target.mkdir(mode=0o700)
        target_created = True
        incomplete = target / ".publish-incomplete"
        incomplete.touch(exist_ok=False)
        os.rename(record_dir, target / "records")
        if measurement is not None:
            serialized = json.dumps(measurement, indent=2, sort_keys=True, allow_nan=False) + "\n"
            staged_measurement = temporary / "measurement.json"
            staged_measurement.write_text(serialized, encoding="utf-8")
            os.chmod(staged_measurement, 0o644)
            os.link(staged_measurement, target / "measurement.json")
            staged_measurement.unlink()
        temporary.rmdir()
        incomplete.unlink()
    except BaseException as exc:
        for leftover in (target if target_created else None, temporary):
            if leftover is None or not leftover.exists():
                continue
            try:
                shutil.rmtree(leftover)
            except OSError as cleanup_error:
                exc.add_note(
                    f"metric staging cleanup failed at {leftover} "
                    f"({type(cleanup_error).__name__}); inspect before retrying"
                )
        if isinstance(exc, OSError):
            # Never include a private source/destination filename in CI logs.
            # errno and strerror are enough to distinguish ENOSPC from EACCES.
            reason = type(exc).__name__
            if exc.errno is not None:
                reason += f" errno={exc.errno}"
                if exc.strerror:
                    reason += f" ({exc.strerror[:120]})"
            raise MetricsError(
                f"metric publication staging failed; do not upload ({reason})"
            ) from exc
        raise
    return {
        "state": "READY_FOR_UPLOAD",
        "artifact_name": f"regression-metrics-{actions_run_id}-{attempt}",
        "sha": expected_sha,
        "actions_run_id": actions_run_id,
        "attempt": attempt,
        "record_count": len(records),
        "measurement_staged": measurement is not None,
        "mode": "advisory",
    }


def main(argv: list[str] | None = None) -> int:
    """Stage records without ever uploading raw run.json or a prompt."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--expected-sha", required=True)
    parser.add_argument("--actions-run-id", type=int, required=True)
    parser.add_argument("--attempt", type=int, required=True)
    parser.add_argument(
        "--measurement",
        type=Path,
        help="optional #2052 measurement ledger to stage alongside the records",
    )
    args = parser.parse_args(argv)
    try:
        result = stage_records(
            args.run,
            args.out,
            expected_sha=args.expected_sha,
            actions_run_id=args.actions_run_id,
            attempt=args.attempt,
            measurement_file=args.measurement,
        )
    except (MetricsError, TypeError, KeyError, ValueError, OSError, AttributeError) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        # Exception notes are not included in str(exc). Preserve diagnostics
        # from a failed cleanup even when the primary OSError is wrapped.
        notes = list(getattr(exc, "__notes__", ()))
        cause = exc.__cause__
        if cause is not None:
            notes.extend(getattr(cause, "__notes__", ()))
        for note in notes:
            print(f"BLOCKED cleanup: {note}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
