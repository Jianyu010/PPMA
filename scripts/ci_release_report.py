"""Publish one release run's matrix verdict as report-only evidence (#1288).

The release gate itself is ``scripts.ci_release.prepare``/``publish``. This module only
evaluates the same authenticated evidence seam and writes one JSON document bound to the
frozen candidate and the Actions run that observed it. It never tags, merges, opens a PR
or changes a decision, and every document carries ``release_allowed: false``: #1283 owns
the matrix gate.

A document is always written -- including BLOCKED when the API is unavailable or no
candidate has been frozen -- so the release job can keep the verdict as evidence rather
than lose it to a failed step. The exit code is 0 for every completed report and 2 only
when ``--out`` cannot be written.

Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from scripts import ci_release
from scripts import ci_release_matrix as matrix
from scripts.ci_gate import GitHub

SCHEMA = "ppma-release-matrix-evidence-v1"
MAX_REASON = 400
RUN_ID = re.compile(r"[1-9][0-9]{0,19}")
SHA = re.compile(r"[0-9a-f]{40}")
CANDIDATE_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")


def _clean(value: Any, *, limit: int = MAX_REASON) -> str:
    """One bounded line: a reason reaches an artifact people other than the author read."""
    return " ".join(str(value).split())[:limit]


def checkpoint_obligation(
    candidate: dict[str, Any] | None,
    verdict: str,
    report: matrix.Report | None,
    *,
    candidate_known: bool = False,
    observed_on: date | None = None,
) -> dict[str, str | None]:
    """Report D11's release-week rollback obligation; never authorize a ref write.

    A Tuesday biweekly replaces Weekly, but a full biweekly PASS must eventually
    create the same week's immutable weekly-YYYY-MM-DD rollback tag (ADR-0021
    Amendment 16). The Tuesday Weekly observer deliberately skips this run.
    Only a *separate trusted post-signoff observer* may authenticate all source
    runs and create that ref. A report-only release receipt cannot do so.
    """
    if candidate is None:
        if candidate_known:
            return {"state": "NOT_DUE", "ref": None, "reason": "no frozen candidate"}
        return {
            "state": "BLOCKED",
            "ref": None,
            "reason": "frozen candidate existence could not be verified",
        }
    day, sha = candidate.get("day"), candidate.get("sha")
    frozen_ref, digest = candidate.get("ref"), candidate.get("manifest_sha256")
    if (
        not isinstance(day, str)
        or not isinstance(sha, str)
        or not SHA.fullmatch(sha)
        or frozen_ref != f"biweekly-candidate-{day}"
        or not isinstance(digest, str)
        or not CANDIDATE_DIGEST.fullmatch(digest)
    ):
        return {"state": "BLOCKED", "ref": None, "reason": "invalid frozen candidate identity"}
    try:
        cutoff = date.fromisoformat(day)
    except ValueError:
        return {"state": "BLOCKED", "ref": None, "reason": "invalid frozen candidate date"}
    if cutoff.isoformat() != day or cutoff.weekday() != 1:
        return {"state": "BLOCKED", "ref": None, "reason": "candidate cutoff is not Tuesday"}
    if observed_on is None:
        return {"state": "BLOCKED", "ref": None, "reason": "release observation date is unknown"}
    monday = observed_on - timedelta(days=observed_on.weekday())
    if cutoff != monday + timedelta(days=1) or cutoff > observed_on:
        return {
            "state": "BLOCKED",
            "ref": None,
            "reason": "candidate Tuesday is stale or later than this release week",
        }
    ref = f"weekly-{day}"
    if verdict != "PASS":
        return {
            "state": "BLOCKED",
            "ref": ref,
            "reason": "full biweekly release evidence is not PASS",
        }
    if report is None or report.candidate_sha != sha or report.verdict != "PASS":
        return {"state": "BLOCKED", "ref": ref, "reason": "same-SHA matrix PASS is missing"}
    required = [row for row in report.rows if row.required]
    if not required or any(row.status != "PASS" for row in required):
        return {
            "state": "BLOCKED",
            "ref": ref,
            "reason": "required physical/manual matrix rows not proven",
        }
    return {
        "state": "AWAITING_TRUSTED_OBSERVER",
        "ref": ref,
        "reason": "post-signoff Actions proof and create-only ref observer not yet installed",
    }


def envelope(
    *,
    repository: str,
    run_id: str,
    attempt: str,
    head_sha: str,
    candidate: dict[str, Any] | None,
    verdict: str,
    reason: str,
    report: matrix.Report | None,
    candidate_known: bool = False,
    observed_on: date | None = None,
) -> dict[str, Any]:
    """Bind one verdict to the run and candidate that produced it; never authorizes."""
    return {
        "schema": SCHEMA,
        "report_only": True,
        "release_allowed": False,
        "biweekly_weekly_checkpoint": checkpoint_obligation(
            candidate, verdict, report, candidate_known=candidate_known, observed_on=observed_on
        ),
        "observed_on_beijing": observed_on.isoformat() if observed_on is not None else None,
        "repository": _clean(repository, limit=120),
        "run": {"id": run_id, "attempt": attempt, "head_sha": head_sha},
        "candidate": candidate,
        "verdict": {"state": verdict, "reason": _clean(reason)},
        # The checked-in matrix's own report, when any authenticated document reached it.
        "matrix": report.payload() if report is not None else None,
    }


def build_report(
    rel: ci_release.Release,
    *,
    repository: str,
    run_id: str,
    attempt: str,
    head_sha: str,
) -> dict[str, Any]:
    """Evaluate the release evidence seam for the newest frozen candidate."""
    observed_on = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    if not RUN_ID.fullmatch(run_id) or not RUN_ID.fullmatch(attempt) or not SHA.fullmatch(head_sha):
        return envelope(
            repository=repository,
            run_id=run_id,
            attempt=attempt,
            head_sha=head_sha,
            candidate=None,
            verdict="BLOCKED",
            reason="the release run's own identity is not a valid Actions run and commit",
            report=None,
        )
    try:
        frozen = rel.frozen_candidate()
    except (KeyError, OSError, ValueError) as exc:
        return envelope(
            repository=repository,
            run_id=run_id,
            attempt=attempt,
            head_sha=head_sha,
            candidate=None,
            verdict="BLOCKED",
            reason=f"the frozen candidate is unreadable ({type(exc).__name__})",
            report=None,
        )
    if frozen is None:
        return envelope(
            repository=repository,
            run_id=run_id,
            attempt=attempt,
            head_sha=head_sha,
            candidate=None,
            verdict="BLOCKED",
            reason="no biweekly candidate tag has been frozen",
            report=None,
            candidate_known=True,
        )
    candidate = {
        "ref": frozen.ref,
        "sha": frozen.sha,
        "day": frozen.day.isoformat(),
        "manifest_sha256": frozen.digest,
    }
    held: list[matrix.Report] = []
    try:
        rows, signoff = ci_release.collected_evidence(frozen, report_sink=held.append)
        decision = ci_release.evidence_decision(frozen, lambda _frozen: (rows, signoff))
    except (KeyError, OSError, ValueError) as exc:
        return envelope(
            repository=repository,
            run_id=run_id,
            attempt=attempt,
            head_sha=head_sha,
            candidate=candidate,
            verdict="BLOCKED",
            reason=f"the authenticated evidence is unavailable ({type(exc).__name__})",
            report=held[0] if held else None,
            observed_on=observed_on,
        )
    return envelope(
        repository=repository,
        run_id=run_id,
        attempt=attempt,
        head_sha=head_sha,
        candidate=candidate,
        verdict=decision.state,
        reason=decision.reason,
        report=held[0] if held else None,
        observed_on=observed_on,
    )


def write(path: Path, document: dict[str, Any]) -> None:
    """Replace ``path`` atomically: a reader never sees a half-written verdict."""
    body = json.dumps(document, indent=2, sort_keys=True, allow_nan=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def main(argv: list[str] | None = None) -> int:
    """Write the report-only verdict for ``GITHUB_RUN_ID``/``GITHUB_SHA`` and exit 0."""
    parser = argparse.ArgumentParser(prog="ci_release_report", description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "")
    head_sha = os.environ.get("GITHUB_SHA", "")
    if not repository or not token:
        document = envelope(
            repository=repository,
            run_id=run_id,
            attempt=attempt,
            head_sha=head_sha,
            candidate=None,
            verdict="BLOCKED",
            reason="GITHUB_REPOSITORY or GITHUB_TOKEN is not set",
            report=None,
        )
    else:
        try:
            rel = ci_release.Release(GitHub(repository, token))
            document = build_report(
                rel, repository=repository, run_id=run_id, attempt=attempt, head_sha=head_sha
            )
        except Exception as exc:  # report-only: an unexpected failure is still BLOCKED
            document = envelope(
                repository=repository,
                run_id=run_id,
                attempt=attempt,
                head_sha=head_sha,
                candidate=None,
                verdict="BLOCKED",
                reason=f"report evaluation failed ({type(exc).__name__})",
                report=None,
            )
    try:
        write(args.out, document)
    except OSError as exc:
        print(f"BLOCKED: cannot write {args.out}: {type(exc).__name__}", file=sys.stderr)
        return 2
    print(
        json.dumps(
            {
                "state": document["verdict"]["state"],
                "reason": document["verdict"]["reason"],
                "report_only": True,
                "release_allowed": False,
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
