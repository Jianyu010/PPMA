"""One-command authenticated cross-run metric comparison (#1287).

Fetch exact main-lane Actions artifacts from the GitHub API, not a runner's
local $HOME or an untrusted downloaded JSON file. All comparisons are advisory.
This command never invokes a model, creates a release, or changes a CI gate.

A durable archive restored with ``scripts.ci_regression_measurement
restore-archive`` (#2052) may seed the fresh history: its bytes are
digest-verified and reader-validated, and its records stay labeled
ARCHIVE_VERIFIED — never AUTHENTICATED — because expired Actions artifacts
cannot be re-authenticated after the fact.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any

from scripts.ci_regression_actions import _WORKFLOW, WORKFLOWS, collect
from scripts.ci_regression_metrics import (
    MetricsError,
    _envelope,
    _identity,
    _load_history,
    _read_json,
    _timestamp,
    _write_once,
    compare,
    markdown_summary,
)

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_MAX_SOURCE_RUNS = 64
_DISCOVERY_SCAN_PAGES = 1  # A bounded window of at most 100 recent lane runs.


def discover_prior_run_ids(
    gh: Any, *, candidate_run_id: int, candidate_sha: str, workflow: str = _WORKFLOW
) -> tuple[list[int], dict[str, Any]]:
    """Find earlier main-lane artifacts; collect() still authenticates every byte.

    ``workflow`` selects the trusted lane: the Nightly by default, or the Weekly
    observation lane for cross-runner retrieval (#1287). Metadata discovery is not a PASS
    and never silently treats an absent artifact as a green sample. A capped window can
    yield NO_BASELINE, not an invented five.
    """
    if (
        type(candidate_run_id) is not int
        or candidate_run_id <= 0
        or not isinstance(candidate_sha, str)
        or not _SHA.fullmatch(candidate_sha)
        or workflow not in WORKFLOWS
    ):
        raise MetricsError("invalid candidate identity for Actions discovery")
    candidate = gh.call("GET", f"/actions/runs/{candidate_run_id}")
    if (
        not isinstance(candidate, Mapping)
        or candidate.get("id") != candidate_run_id
        or candidate.get("head_sha") != candidate_sha
        or candidate.get("head_branch") != "main"
        or candidate.get("path") != workflow
        or candidate.get("event") not in ("schedule", "workflow_dispatch")
        or candidate.get("status") != "completed"
        or candidate.get("conclusion") != "success"
        or type(candidate.get("run_attempt")) is not int
        or candidate["run_attempt"] <= 0
    ):
        raise MetricsError("candidate is not a completed trusted main metric lane")
    # Validate the candidate timestamp but do not use it as the baseline cutoff:
    # Actions reruns retain their original created_at, whereas comparable
    # case samples are ordered by authenticated finished_at in compare().
    candidate_created = _timestamp(candidate.get("created_at"))
    lane = workflow.removeprefix(".github/workflows/")
    runs = gh.pages(
        f"/actions/workflows/{lane}/runs?branch=main&status=success",
        key="workflow_runs",
        limit=_DISCOVERY_SCAN_PAGES,
    )
    if not isinstance(runs, list) or len(runs) > 100 * _DISCOVERY_SCAN_PAGES:
        raise MetricsError("invalid bounded metric lane discovery listing")
    seen: set[int] = set()
    eligible: list[tuple[Any, int]] = []
    missing, expired = 0, 0
    newer_or_tied_creation = 0
    for run in runs:
        if (
            not isinstance(run, Mapping)
            or type(run.get("id")) is not int
            or run["id"] <= 0
            or run["id"] in seen
        ):
            raise MetricsError("duplicate or malformed metric lane discovery result")
        run_id = run["id"]
        seen.add(run_id)
        if run_id == candidate_run_id:
            continue
        if (
            run.get("head_branch") != "main"
            or run.get("path") != workflow
            or run.get("event") not in ("schedule", "workflow_dispatch")
            or run.get("status") != "completed"
            or run.get("conclusion") != "success"
        ):
            continue
        created = _timestamp(run.get("created_at"))
        # Do not discard runs created after (or in the same second as) the
        # candidate. A rerun can finish after those samples; compare() alone
        # determines historical eligibility from the case completion time.
        if created >= candidate_created:
            newer_or_tied_creation += 1
        attempt = run.get("run_attempt")
        if type(attempt) is not int or attempt <= 0:
            raise MetricsError("invalid metric lane attempt during discovery")
        name = f"regression-metrics-{run_id}-{attempt}"
        # Server-side exact-name filtering avoids a false 'missing' when the
        # run uploaded hundreds of unrelated artifacts before this one.
        artifacts = gh.pages(
            f"/actions/runs/{run_id}/artifacts?name={name}", key="artifacts", limit=2
        )
        if not isinstance(artifacts, list) or any(
            not isinstance(item, Mapping) or item.get("name") != name for item in artifacts
        ):
            raise MetricsError("incomplete or unfiltered metric lane artifact discovery")
        matches = artifacts
        if not matches:
            missing += 1
            continue
        if len(matches) != 1:
            raise MetricsError("ambiguous metric lane metric artifact during discovery")
        if matches[0].get("expired") is True:
            expired += 1
            continue
        if matches[0].get("expired") is not False:
            raise MetricsError("unknown metric lane metric artifact expiry state")
        eligible.append((created, run_id))
    eligible.sort(reverse=True)
    selected = [run_id for _, run_id in eligible[:_MAX_SOURCE_RUNS]]
    return selected, {
        "workflow": workflow,
        "mode": "bounded Actions metadata; verified by per-run collect",
        "scanned_runs": len(runs),
        "with_unexpired_artifact": len(eligible),
        "selected_prior_runs": len(selected),
        "missing_artifact": missing,
        "expired_artifact": expired,
        "newer_or_tied_creation": newer_or_tied_creation,
        "scan_window_limited": len(runs) == 100 * _DISCOVERY_SCAN_PAGES,
        "source_cap_limited": len(eligible) > _MAX_SOURCE_RUNS,
    }


def _seed_restored_history(restored_history: Path, history: Path) -> int:
    """Copy a digest-verified archive restore into the fresh history (#2052).

    The restore directory must carry the restore receipt that
    ``restore_history_archive`` writes: the receipt is what distinguishes a
    digest-verified archive restore from any directory that merely passes the
    record readers. ``_load_history`` re-validates every stored record
    (schema, digests, medians) before anything is copied, and the lane
    binding travels with the archive so ``collect()`` still refuses to mix
    lanes. Returns the number of restored records.
    """
    from scripts.ci_regression_measurement import (
        RESTORE_RECEIPT,
        RESTORE_RECEIPT_MODE,
    )

    receipt_path = restored_history / RESTORE_RECEIPT
    if receipt_path.is_symlink() or not receipt_path.is_file():
        raise MetricsError("restored metric history has no archive receipt")
    receipt = _read_json(receipt_path)
    manifest_digest = receipt.get("archive_manifest_sha256")
    if (
        receipt.get("format") != 1
        or not isinstance(manifest_digest, str)
        or not re.fullmatch(r"[0-9a-f]{64}\Z", manifest_digest)
        or receipt.get("mode") != RESTORE_RECEIPT_MODE
    ):
        raise MetricsError("restored metric history has an invalid archive receipt")
    restored = _load_history(restored_history)
    marker = restored_history / ".actions-workflow.json"
    if marker.is_symlink():
        raise MetricsError("unsafe restored metric history workflow marker")
    if not restored and not marker.exists():
        raise MetricsError("restored metric history is empty; refusing seed")
    for record in restored:
        destination = history / "records" / f"{_identity(record)}.json"
        _write_once(destination, _envelope(record))
    if marker.exists():
        lane = _read_json(marker)
        _write_once(history / ".actions-workflow.json", lane)
    # The archive's audited reset markers, best-verified references and
    # paired bridges travel with the records: compare() decides baseline
    # eligibility from the history's reset markers, and dropping them could
    # resurrect evidence a reset explicitly excluded.
    for name in ("resets", "references", "bridges"):
        directory = restored_history / name
        if not directory.is_dir():
            continue
        for file in sorted(directory.glob("*.json")):
            if file.is_symlink() or not file.is_file():
                raise MetricsError(f"unsafe restored metric history {name} member")
            _write_once(history / name / file.name, _read_json(file))
    return len(restored)


def authenticated_report(
    gh: Any,
    download: Callable[[int], bytes],
    *,
    candidate_run_id: int,
    candidate_sha: str,
    prior_run_ids: list[int],
    case_id: str,
    workflow: str = _WORKFLOW,
    restored_history: Path | None = None,
) -> dict[str, Any]:
    """Build a fresh, provenance-verified history; never trust cached local records.

    ``restored_history`` is an optional durable-archive restore (#2052): it
    seeds the fresh temporary history with retention-expired evidence whose
    bytes verified against the archive manifest. Restored records are labeled
    ARCHIVE_VERIFIED in the report, never AUTHENTICATED.
    """
    if (
        type(candidate_run_id) is not int
        or candidate_run_id <= 0
        or not isinstance(candidate_sha, str)
        or not _SHA.fullmatch(candidate_sha)
        or workflow not in WORKFLOWS
        or not isinstance(case_id, str)
        or not case_id
        or len(prior_run_ids) > _MAX_SOURCE_RUNS
        or any(type(run_id) is not int or run_id <= 0 for run_id in prior_run_ids)
        or (restored_history is not None and restored_history.is_symlink())
    ):
        raise MetricsError("invalid authenticated comparison request")
    # Duplicate input IDs must not manufacture additional baseline observations.
    previous = list(dict.fromkeys(prior_run_ids))
    if candidate_run_id in previous:
        raise MetricsError("candidate cannot also be a historical source")

    with tempfile.TemporaryDirectory(prefix="ppma-auth-metrics-") as directory:
        history = Path(directory) / "verified-history"
        restored_count = 0
        if restored_history is not None:
            restored_count = _seed_restored_history(restored_history, history)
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
                workflow=workflow,
            )
            sources.append(
                {
                    "workflow": workflow,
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
        # Reuse the comparator's exact five selected identities; never guess
        # provenance from input order or total artifact record counts.
        baseline_ranks = {
            (item["sha"], item["run_id"]): index
            for index, item in enumerate(report["baseline_runs"], start=1)
        }
        candidate_time = _timestamp(selected[0]["finished_at"])
        records = _load_history(history)
        for source in sources:
            source_run_id = f"actions-{source['actions_run_id']}-{source['attempt']}"
            matching = [
                item
                for item in records
                if item["run_id"] == source_run_id
                and item["sha"] == source["sha"]
                and item["key"]["case_id"] == case_id
            ]
            if len(matching) > 1:
                raise MetricsError("ambiguous authenticated case provenance")
            item = matching[0] if matching else None
            identity = (source["sha"], source_run_id)
            rank = baseline_ranks.get(identity)
            source["case_finished_at"] = item["finished_at"] if item else None
            source["case_comparable"] = bool(
                item is not None
                and item["key"] == selected[0]["key"]
                and item["repeat_count"] == 3
                and _timestamp(item["finished_at"]) < candidate_time
            )
            source["baseline_rank"] = rank
            source["role"] = (
                "CANDIDATE"
                if source["actions_run_id"] == candidate_run_id
                else "BASELINE"
                if rank is not None
                else "NOT_SELECTED"
            )
            if rank is not None and not source["case_comparable"]:
                raise MetricsError("baseline provenance disagrees with selected case")
        report["evidence"] = {
            "state": "AUTHENTICATED_ACTIONS",
            "workflow": workflow,
            "sources": sources,
            "source_count": len(sources),
            "restored_records": restored_count if restored_count else None,
            "restored_state": "ARCHIVE_VERIFIED" if restored_count else None,
            "retention": "Actions artifacts may expire; absent evidence is BLOCKED",
            "best_verified": report.get("best_verified"),
        }
        return report


def _provenance_markdown(report: dict[str, Any]) -> str:
    """Show exactly which authenticated Actions sources built the baseline."""
    lines = [
        "",
        "### Authenticated Actions provenance",
        "",
        "| Workflow | Run / attempt | SHA | ZIP SHA-256 | Case finished | Baseline rank | Role |",
        "|---|---|---|---|---|---:|---|",
    ]
    for source in report["evidence"]["sources"]:
        rank = source["baseline_rank"]
        lines.append(
            f"| `{source['workflow']}` | {source['actions_run_id']}/{source['attempt']} | "
            f"`{source['sha']}` | `{source['artifact_sha256']}` | "
            f"{source['case_finished_at'] or 'not eligible'} | "
            f"{rank if rank is not None else '—'} | {source['role']} |"
        )
    if report.get("best_verified"):
        bv = report["best_verified"]
        lines.extend(
            [
                "",
                "### Best-verified reference assurance",
                "",
                f"- State: `{bv.get('state')}`",
                f"- Eligible cohorts: `{bv.get('cohort_count')}`",
                f"- Revision: `{bv.get('revision', 1)}`",
            ]
        )
    return "\n".join(lines) + "\n"


def _write_new(path: Path, content: bytes) -> None:
    """Create one complete output file atomically, never overwriting another run."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".authenticated-metrics-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)
    finally:
        # The hard link may already have published a complete report. Cleanup
        # must not mask either that success or the original publication error.
        # Retry a transient unlink failure, then warn without printing the
        # private path or report contents. Only named outputs may be uploaded.
        for attempt in range(2):
            try:
                os.unlink(temporary)
                break
            except OSError:
                if attempt == 0:
                    time.sleep(0.05)
        else:
            # A broken/closed stderr must not turn a published report into
            # BLOCKED or replace the original os.link() failure.
            with suppress(OSError, ValueError):
                print(
                    "WARNING: private metric staging cleanup failed; "
                    "check for orphaned staging files before artifact upload",
                    file=sys.stderr,
                )


def main(argv: list[str] | None = None) -> int:
    """Print a redacted advisory report or BLOCKED without partial output."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-run-id", type=int, required=True)
    parser.add_argument("--candidate-sha", required=True)
    parser.add_argument("--prior-run-id", type=int, action="append", default=[])
    parser.add_argument("--discover-prior", action="store_true")
    parser.add_argument("--case", required=True)
    parser.add_argument("--workflow", choices=sorted(WORKFLOWS), default=_WORKFLOW)
    parser.add_argument(
        "--restored-history",
        type=Path,
        help="#2052 durable-archive restore seeding the fresh history (ARCHIVE_VERIFIED)",
    )
    parser.add_argument("--out", type=Path)
    parser.add_argument("--markdown-out", type=Path)
    args = parser.parse_args(argv)
    created: list[Path] = []
    try:
        repo = (os.environ.get("GITHUB_REPOSITORY") or "").strip()
        token = (os.environ.get("GITHUB_TOKEN") or "").strip()
        if not repo or not token:
            raise MetricsError("GITHUB_REPOSITORY and GITHUB_TOKEN are required")
        from scripts.ci_cadence_audit import download_artifact
        from scripts.ci_gate import GitHub

        if args.discover_prior and args.prior_run_id:
            raise MetricsError("choose --discover-prior or explicit --prior-run-id")
        gh = GitHub(repo, token)
        discovered = None
        prior_run_ids = args.prior_run_id
        if args.discover_prior:
            prior_run_ids, discovered = discover_prior_run_ids(
                gh,
                candidate_run_id=args.candidate_run_id,
                candidate_sha=args.candidate_sha,
                workflow=args.workflow,
            )
        report = authenticated_report(
            gh,
            lambda artifact_id: download_artifact(repo, token, artifact_id),
            candidate_run_id=args.candidate_run_id,
            candidate_sha=args.candidate_sha,
            prior_run_ids=prior_run_ids,
            case_id=args.case,
            workflow=args.workflow,
            restored_history=args.restored_history,
        )
        if discovered is not None:
            report["evidence"]["discovery"] = discovered
        # Render and validate both outputs before publishing either one.
        rendered = json.dumps(report, sort_keys=True, allow_nan=False) + "\n"
        markdown = (
            markdown_summary(report) + _provenance_markdown(report) if args.markdown_out else None
        )
        targets = [path for path in (args.out, args.markdown_out) if path is not None]
        if len(set(targets)) != len(targets) or any(
            path.exists() or path.is_symlink() for path in targets
        ):
            raise MetricsError("authenticated report destinations must be new and distinct")
        # JSON is the primary ready artifact: commit it last. Roll back the
        # markdown on any subsequent failure, including broken stdout.
        if args.markdown_out and markdown is not None:
            _write_new(args.markdown_out, markdown.encode("utf-8"))
            created.append(args.markdown_out)
        if args.out:
            _write_new(args.out, rendered.encode("utf-8"))
            created.append(args.out)
    except Exception as exc:
        # Only failures during rendering/publication can invalidate the files.
        # Console echo is best effort and must not delete committed evidence.
        for path in reversed(created):
            with suppress(OSError):
                path.unlink()
        if isinstance(exc, MetricsError):
            parser.exit(2, f"BLOCKED: {exc}\n")
        # Never include tokens, API response bodies or private runner paths.
        parser.exit(2, "BLOCKED: authenticated comparison evidence unavailable\n")
    try:
        # A redirected stdout is buffered. Force any broken-pipe error to
        # surface before interpreter shutdown, inside the BLOCKED boundary.
        print(rendered, end="", flush=True)
    except (OSError, UnicodeError, ValueError):
        # A closed pipe is not a reason to erase authenticated, fsynced reports.
        # Preserve the nonzero CLI result for callers that require stdout.
        parser.exit(2, "BLOCKED: report stdout unavailable; committed files retained\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
