"""Stage allowlisted metric artifacts from a completed scenario run (#1287).

No model/network calls or GitHub writes. The trusted Nightly caller must pin
--expected-sha, --actions-run-id and --attempt from its own workflow context.
A staged directory is NOT evidence of a genuine run or authenticated upload.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from scripts.ci_regression_metrics import (
    MetricsError,
    _canonical,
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
) -> dict[str, Any]:
    """Prepare only strict three-repeat green records, refusing partial uploads."""
    if (
        type(actions_run_id) is not int
        or actions_run_id <= 0
        or type(attempt) is not int
        or attempt <= 0
    ):
        raise MetricsError("invalid trusted Actions run identity")
    expected_run_id = f"actions-{actions_run_id}-{attempt}"
    run = _read_json(run_file)
    if run.get("run_id") != expected_run_id:
        raise MetricsError("run.json does not match trusted Actions run/attempt")
    if run.get("verdict") != "PASS":
        raise MetricsError("non-green scenario run is not publishable evidence")
    records = extract(run, expected_sha)
    if not records or len(records) > MAX_PUBLISH_RECORDS:
        raise MetricsError("missing or excessive eligible metrics for publication")
    if any(record["repeat_count"] != 3 for record in records):
        raise MetricsError("metric publisher requires exactly three green repeats per case")

    # A fresh create-only directory prevents overwriting earlier provenance.
    # Keep the incomplete sentinel on failure; workflows must upload only
    # when this command returns successfully.
    if (
        output_dir.is_symlink()
        or output_dir.exists()
        or output_dir.parent.is_symlink()
        or not output_dir.parent.is_dir()
    ):
        raise MetricsError("metric output must be a new directory under a real parent")
    try:
        output_dir.mkdir(mode=0o700)
        incomplete = output_dir / ".publish-incomplete"
        incomplete.touch(exist_ok=False)
        record_dir = output_dir / "records"
        record_dir.mkdir(mode=0o700)
        for record in records:
            destination = record_dir / f"{_identity(record)}.json"
            _write_once(destination, _envelope(record))
        # Never include this hidden marker in a successful upload directory.
        incomplete.unlink()
    except OSError as exc:
        raise MetricsError(
            "metric publication staging failed; inspect incomplete directory, do not upload"
        ) from exc
    return {
        "state": "READY_FOR_UPLOAD",
        "artifact_name": f"regression-metrics-{actions_run_id}-{attempt}",
        "sha": expected_sha,
        "actions_run_id": actions_run_id,
        "attempt": attempt,
        "record_count": len(records),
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
    args = parser.parse_args(argv)
    try:
        result = stage_records(
            args.run,
            args.out,
            expected_sha=args.expected_sha,
            actions_run_id=args.actions_run_id,
            attempt=args.attempt,
        )
    except (MetricsError, TypeError, KeyError, ValueError) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
