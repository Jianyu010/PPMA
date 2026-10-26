"""One-command authenticated cross-run metric comparison (#1287).

Fetch exact main Nightly Actions artifacts from the GitHub API, not a runner's
local $HOME or an untrusted downloaded JSON file. All comparisons are advisory.
This command never invokes a model, creates a release, or changes a CI gate.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from scripts.ci_regression_actions import collect
from scripts.ci_regression_metrics import (
    MetricsError,
    _atomic_report,
    _load_history,
    compare,
    markdown_summary,
)

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_MAX_SOURCE_RUNS = 64


def authenticated_report(
    gh: Any,
    download: Callable[[int], bytes],
    *,
    candidate_run_id: int,
    candidate_sha: str,
    prior_run_ids: list[int],
    case_id: str,
) -> dict[str, Any]:
    """Build a fresh, provenance-verified history; never trust cached local records."""
    if (
        type(candidate_run_id) is not int
        or candidate_run_id <= 0
        or not isinstance(candidate_sha, str)
        or not _SHA.fullmatch(candidate_sha)
        or not isinstance(case_id, str)
        or not case_id
        or len(prior_run_ids) > _MAX_SOURCE_RUNS
        or any(type(run_id) is not int or run_id <= 0 for run_id in prior_run_ids)
    ):
        raise MetricsError("invalid authenticated comparison request")
    # Duplicate input IDs must not manufacture additional baseline observations.
    previous = list(dict.fromkeys(prior_run_ids))
    if candidate_run_id in previous:
        raise MetricsError("candidate cannot also be a historical source")

    with tempfile.TemporaryDirectory(prefix="ppma-auth-metrics-") as directory:
        history = Path(directory) / "verified-history"
        sources: list[dict[str, Any]] = []
        for run_id in [*previous, candidate_run_id]:
            if run_id == candidate_run_id:
                sha = candidate_sha
            else:
                # Only the authenticated API supplies historical SHAs. collect()
                # independently rechecks run, workflow, branch, ancestry and ZIP.
                run = gh.call("GET", f"/actions/runs/{run_id}")
                raw_sha = run.get("head_sha") if isinstance(run, Mapping) else None
                if (
                    not isinstance(run, Mapping)
                    or run.get("id") != run_id
                    or not isinstance(raw_sha, str)
                    or not _SHA.fullmatch(raw_sha)
                ):
                    raise MetricsError("invalid authenticated historical run metadata")
                sha = raw_sha
            receipt = collect(
                gh,
                download,
                run_id=run_id,
                expected_sha=sha,
                history=history,
            )
            sources.append(
                {
                    "actions_run_id": receipt["actions_run_id"],
                    "attempt": receipt["attempt"],
                    "sha": receipt["sha"],
                    "artifact_sha256": receipt["artifact_sha256"],
                    "record_count": receipt["eligible"],
                }
            )

        candidate_receipt = sources[-1]
        candidate_identity = f"actions-{candidate_run_id}-{candidate_receipt['attempt']}"
        selected = [
            record
            for record in _load_history(history)
            if record["run_id"] == candidate_identity
            and record["sha"] == candidate_sha
            and record["key"]["case_id"] == case_id
        ]
        if len(selected) != 1:
            raise MetricsError("authenticated candidate has no unique eligible case")
        report = compare(history, selected[0])
        report["evidence"] = {
            "state": "AUTHENTICATED_ACTIONS",
            "sources": sources,
            "source_count": len(sources),
            "retention": "Actions artifacts may expire; absent evidence is BLOCKED",
        }
        return report


def main(argv: list[str] | None = None) -> int:
    """Print a redacted advisory report or BLOCKED without partial output."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-run-id", type=int, required=True)
    parser.add_argument("--candidate-sha", required=True)
    parser.add_argument("--prior-run-id", type=int, action="append", default=[])
    parser.add_argument("--case", required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--markdown-out", type=Path)
    args = parser.parse_args(argv)
    try:
        repo = (os.environ.get("GITHUB_REPOSITORY") or "").strip()
        token = (os.environ.get("GITHUB_TOKEN") or "").strip()
        if not repo or not token:
            raise MetricsError("GITHUB_REPOSITORY and GITHUB_TOKEN are required")
        from scripts.ci_cadence_audit import download_artifact
        from scripts.ci_gate import GitHub

        report = authenticated_report(
            GitHub(repo, token),
            lambda artifact_id: download_artifact(repo, token, artifact_id),
            candidate_run_id=args.candidate_run_id,
            candidate_sha=args.candidate_sha,
            prior_run_ids=args.prior_run_id,
            case_id=args.case,
        )
        if args.out:
            _atomic_report(args.out, report)
        if args.markdown_out:
            args.markdown_out.parent.mkdir(parents=True, exist_ok=True)
            args.markdown_out.write_text(markdown_summary(report), encoding="utf-8")
    except MetricsError as exc:
        parser.exit(2, f"BLOCKED: {exc}\n")
    except Exception:
        # Never include tokens, API response bodies or private runner paths.
        parser.exit(2, "BLOCKED: authenticated comparison evidence unavailable\n")
    print(json.dumps(report, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
