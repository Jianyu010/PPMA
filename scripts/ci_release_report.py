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
from pathlib import Path
from typing import Any

from scripts import ci_release
from scripts import ci_release_matrix as matrix
from scripts.ci_gate import GitHub

SCHEMA = "ppma-release-matrix-evidence-v1"
MAX_REASON = 400
RUN_ID = re.compile(r"[1-9][0-9]{0,19}")
SHA = re.compile(r"[0-9a-f]{40}")


def _clean(value: Any, *, limit: int = MAX_REASON) -> str:
    """One bounded line: a reason reaches an artifact people other than the author read."""
    return " ".join(str(value).split())[:limit]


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
) -> dict[str, Any]:
    """Bind one verdict to the run and candidate that produced it; never authorizes."""
    return {
        "schema": SCHEMA,
        "report_only": True,
        "release_allowed": False,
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
