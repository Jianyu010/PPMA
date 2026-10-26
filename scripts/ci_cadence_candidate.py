"""Redacted, read-only Tuesday candidate-input snapshot for #1284.

This does not freeze a release candidate. It records deterministic SHA-bound
inputs for the post-completion Actions verifier, which must still authenticate
the run, every required job and actual immutable candidate selection. No
GitHub calls, model calls or git ref mutation happen here.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SHA = re.compile(r"[0-9a-f]{40}\Z")
ANCHOR = date(2026, 10, 23)
MAX_BYTES = 64 * 1024 * 1024
MAX_FILES = 10000


def _digest_tree(root: Path, relative: str, suffixes: tuple[str, ...] = ()) -> str:
    source = root / relative
    if not source.is_dir() or source.is_symlink():
        raise ValueError("missing or unsafe versioned input tree")
    files = sorted(path for path in source.rglob("*") if path.is_file())
    files = [path for path in files if not suffixes or path.suffix in suffixes]
    if not files or len(files) > MAX_FILES:
        raise ValueError("missing or excessive pinned files")
    digest = hashlib.sha256()
    for path in files:
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("unsafe input file")
        if path.stat().st_size > MAX_BYTES:
            raise ValueError("oversized input file")
        rel = path.relative_to(root).as_posix()
        digest.update(rel.encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _digest_files(root: Path, names: tuple[str, ...]) -> str:
    digest = hashlib.sha256()
    for name in names:
        path = root / name
        if not path.is_file() or path.is_symlink() or path.stat().st_size > MAX_BYTES:
            raise ValueError("missing or unsafe pinned dependency/specification file")
        digest.update(name.encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _version_digest(*values: str) -> str:
    if not all(isinstance(value, str) and value.strip() and len(value) < 256 for value in values):
        raise ValueError("backend, model or judge immutable revision missing")
    return hashlib.sha256(
        json.dumps(values, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    ).hexdigest()


def snapshot(
    *,
    root: Path,
    sha: str,
    nightly_run_id: int,
    nightly_attempt: int,
    now: datetime,
    upstream: dict[str, str],
    agent: str,
    backend_revision: str,
    model_id: str,
    model_revision: str,
    judge_revision: str,
) -> dict[str, Any]:
    """Hash checked-in files and external immutable revisions without exposing IDs.

    A result never claims authenticated completion, an immutable freeze or
    permission to publish. The first Tuesday after 2026-10-23 is weekly-only;
    the following Tuesday is the release-cycle snapshot.
    """
    result: dict[str, Any] = {
        "schema_version": 1,
        "candidate_sha": sha if isinstance(sha, str) and SHA.fullmatch(sha) else None,
        "source_nightly_run_id": nightly_run_id if type(nightly_run_id) is int else None,
        "source_nightly_attempt": nightly_attempt if type(nightly_attempt) is int else None,
        "state": "BLOCKED",
        "reason": "unverified candidate inputs",
        "pins": {},
        "manifest_sha256": None,
        "selection": "NOT_FROZEN",
        "weekly_checkpoint": "NOT_AUTHORIZED",
        "latest_weekly_pass": "NOT_AUTHORIZED",
        "biweekly_candidate": "NOT_AUTHORIZED",
        "stable_release": "NOT_AUTHORIZED",
        "actions_provenance": "NOT_VERIFIED",
    }
    if (
        result["candidate_sha"] is None
        or type(nightly_run_id) is not int
        or nightly_run_id <= 0
        or type(nightly_attempt) is not int
        or nightly_attempt <= 0
        or now.tzinfo is None
        or now.utcoffset() != timedelta(0)
        or set(upstream) != {"audit", "weekly", "weekly_fake", "missions-weekly"}
        or any(
            value not in {"success", "failure", "skipped", "cancelled"}
            for value in upstream.values()
        )
    ):
        result["reason"] = "invalid exact-SHA, Actions identity, UTC clock or upstream statuses"
        return result
    # `now` is the authenticated Actions run creation time, not this job's\n    # completion clock: Weekly can finish after midnight Beijing.\n    local = now.astimezone(timezone(timedelta(hours=8)))
    # D11: release Fridays are anchored at 2026-10-23; the candidate is the preceding Tuesday.
    release_friday = local.date() + timedelta(days=3)
    if local.weekday() != 1 or local.hour < 22 or (release_friday - ANCHOR).days % 14 != 0:
        result["state"] = "NOT_DUE"
        result["reason"] = "not the second-Tuesday post-nightly candidate cutoff"
        return result
    if any(value != "success" for value in upstream.values()):
        result["reason"] = "one or more required Weekly automated jobs did not succeed"
        return result
    try:
        scenario_digest = _digest_tree(root, "tests/scenarios")
        pins = {
            "fixtures": _digest_tree(root, "tests/scenarios", (".yaml", ".yml", ".json")),
            "scenarios": scenario_digest,
            "dependencies": _digest_files(root, ("uv.lock", "pyproject.toml")),
            "backend": _version_digest(agent, backend_revision),
            "model": _version_digest(model_id, model_revision),
            "judge": _version_digest(judge_revision),
        }
        pins["test_spec_revision"] = _digest_files(root, ("docs/specs/regression-scenarios.md",))
    except (OSError, ValueError) as exc:
        result["reason"] = f"candidate input revision unavailable ({type(exc).__name__})"
        return result
    result["pins"] = pins
    result["manifest_sha256"] = hashlib.sha256(
        json.dumps(
            {
                "sha": sha,
                "nightly_run_id": nightly_run_id,
                "nightly_attempt": nightly_attempt,
                "pins": pins,
                "release_friday": release_friday.isoformat(),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    result["state"] = "OBSERVED_INPUTS"
    result["reason"] = (
        "redacted SHA and revisions recorded; authenticated Weekly proof and immutable "
        "candidate selection are still required"
    )
    return result


def _atomic_json(destination: Path, value: dict[str, Any]) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", dir=destination.parent, prefix=".candidate-", delete=False, encoding="utf-8"
    ) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(value, stream, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    os.replace(temporary, destination)


def _parse_run_created_at(value: str) -> datetime:
    """Fail closed on invalid or non-UTC Actions run creation timestamps."""
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return datetime.min


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--nightly-run-id", required=True, type=int)
    parser.add_argument("--nightly-attempt", required=True, type=int)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--run-created-at", required=True)
    args = parser.parse_args()
    upstream = {
        key: os.environ.get(name, "")
        for key, name in (
            ("audit", "CADENCE_AUDIT_RESULT"),
            ("weekly", "CADENCE_WEEKLY_RESULT"),
            ("weekly_fake", "CADENCE_FAKE_RESULT"),
            ("missions-weekly", "CADENCE_MISSIONS_RESULT"),
        )
    }
    report = snapshot(
        root=args.root,
        sha=args.sha,
        nightly_run_id=args.nightly_run_id,
        nightly_attempt=args.nightly_attempt,
        now=_parse_run_created_at(args.run_created_at),
        upstream=upstream,
        agent=os.environ.get("SOAK_AGENT", ""),
        backend_revision=os.environ.get("SOAK_BACKEND_REVISION", ""),
        model_id=os.environ.get("SOAK_MODEL", ""),
        model_revision=os.environ.get("SOAK_MODEL_REVISION", ""),
        judge_revision=os.environ.get("JUDGE_MODEL_REVISION", ""),
    )
    _atomic_json(args.out, report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as output:
            output.write("## Tuesday candidate input snapshot (#1284, report-only)\n\n")
            output.write(f"Candidate SHA: `{report['candidate_sha'] or 'BLOCKED'}`\n\n")
            output.write(
                f"Nightly ID/attempt: {report['source_nightly_run_id']}/"
                f"{report['source_nightly_attempt']}\n\n"
            )
            output.write(f"Observation: {report['state']} — {report['reason']}\n\n")
            output.write("**Freeze, tags, candidate release: NOT AUTHORIZED.**\n")
    # This is never a release gate, including for missing optional pin vars.
    return 0


if __name__ == "__main__":
    sys.exit(main())
