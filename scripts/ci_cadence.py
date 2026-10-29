"""Offline, report-only promotion evidence decisions for PPMA issue #1284.

This module NEVER calls GitHub, makes model calls, or mutates git refs.  The caller
must independently authenticate provenance through trusted Actions API metadata;
untrusted artifacts alone cannot assert ``verified=True``.

No release gate is enabled until #1283's policy and ADR amendment are approved.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

SHA = re.compile(r"[0-9a-f]{40}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
VALID_STATES = frozenset(("success", "failure", "cancelled", "skipped", "pending"))


@dataclass(frozen=True)
class Decision:
    """One audit decision; a PASS never grants permission to publish by itself."""

    state: str
    reason: str
    sha: str | None = None
    planned_ref: str | None = None
    manifest_digest: str | None = None


def _valid_sha(value: Any) -> bool:
    return isinstance(value, str) and bool(SHA.fullmatch(value))


def _valid_digest(value: Any) -> bool:
    return isinstance(value, str) and bool(DIGEST.fullmatch(value))


def _positive_int(value: Any) -> bool:
    """JSON booleans are not valid GitHub run or attempt IDs."""
    return type(value) is int and value > 0


def _time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.utcoffset() != UTC.utcoffset(None):
        return None
    return parsed


def _sha_and_provenance(receipt: Mapping[str, Any], sha: str) -> Decision | None:
    if not _valid_sha(sha):
        return Decision("BLOCKED", "invalid expected full SHA")
    if not isinstance(receipt, Mapping):
        return Decision("BLOCKED", "malformed provenance receipt", sha)
    if receipt.get("sha") != sha:
        return Decision("STALE", "evidence does not match candidate SHA", sha)
    if receipt.get("verified") is not True:
        return Decision("BLOCKED", "trusted API provenance is absent", sha)
    if not _positive_int(receipt.get("run_id")):
        return Decision("BLOCKED", "run ID missing or invalid", sha)
    if not _positive_int(receipt.get("attempt")):
        return Decision("BLOCKED", "run attempt missing or invalid", sha)
    if _time(receipt.get("completed_at")) is None:
        return Decision("BLOCKED", "UTC completion time missing", sha)
    return None


def _steps(receipt: Mapping[str, Any], names: Sequence[str], sha: str) -> Decision | None:
    steps = receipt.get("steps")
    if not isinstance(steps, dict) or set(steps) != set(names):
        return Decision("BLOCKED", "mandatory steps missing or extra/ambiguous", sha)
    if any(not isinstance(state, str) or state not in VALID_STATES for state in steps.values()):
        return Decision("BLOCKED", "invalid step state", sha)
    if any(state in ("failure", "cancelled") for state in steps.values()):
        return Decision("FAIL", "mandatory step failed or was cancelled", sha)
    if any(state != "success" for state in steps.values()):
        return Decision("BLOCKED", "mandatory step not actually executed", sha)
    return None


def nightly(receipt: Mapping[str, Any], *, sha: str) -> Decision:
    """An exact-main-SHA Nightly requires real check, soak and live steps."""
    guard = _sha_and_provenance(receipt, sha)
    if guard:
        return guard
    if receipt.get("source_branch") != "main" or receipt.get("main_ancestor") is not True:
        return Decision("BLOCKED", "not an authenticated main commit", sha)
    guard = _steps(receipt, ("check", "soak", "live"), sha)
    return guard or Decision("PASS", "complete Nightly proof; existing tagger still owns tags", sha)


def newest_nightly(receipts: Sequence[Mapping[str, Any]], *, sha: str) -> Decision:
    """Latest attempt per run wins; a failed retry never falls back to green."""
    if not isinstance(receipts, Sequence) or isinstance(receipts, (str, bytes)):
        return Decision("BLOCKED", "invalid Nightly receipt list", sha)
    if any(not isinstance(item, Mapping) or not _valid_sha(item.get("sha")) for item in receipts):
        return Decision("BLOCKED", "malformed Nightly receipt in list", sha)
    candidates = [r for r in receipts if r.get("sha") == sha]
    if not candidates:
        return Decision("BLOCKED", "no Nightly receipt for candidate", sha)
    if any(
        not _positive_int(r.get("run_id")) or not _positive_int(r.get("attempt"))
        for r in candidates
    ):
        return Decision("BLOCKED", "incomplete Nightly attempt identity", sha)
    by_run: dict[int, Mapping[str, Any]] = {}
    for receipt in candidates:
        rid = receipt["run_id"]
        current = by_run.get(rid)
        if current is None or receipt["attempt"] > current["attempt"]:
            by_run[rid] = receipt
        elif receipt["attempt"] == current["attempt"] and dict(receipt) != dict(current):
            return Decision("BLOCKED", "contradictory same-attempt receipts", sha)
    latest = max(by_run.values(), key=lambda r: (r.get("run_id", 0), r.get("attempt", 0)))
    return nightly(latest, sha=sha)


def weekly(
    receipt: Mapping[str, Any], *, sha: str, night: Decision, checkpoint_date: str
) -> Decision:
    """Report eligibility to create an immutable weekly-YYYY-MM-DD tag."""
    if not isinstance(night, Decision) or night.state != "PASS" or night.sha != sha:
        return Decision("BLOCKED", "matching green Nightly is required", sha)
    guard = _sha_and_provenance(receipt, sha)
    if guard:
        return guard
    if not isinstance(checkpoint_date, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}", checkpoint_date
    ):
        return Decision("BLOCKED", "bad checkpoint date", sha)
    try:
        datetime.strptime(checkpoint_date, "%Y-%m-%d")
    except ValueError:
        return Decision("BLOCKED", "non-calendar checkpoint date", sha)
    if not _positive_int(receipt.get("nightly_run_id")) or not _positive_int(
        receipt.get("verified_nightly_run_id")
    ):
        return Decision("BLOCKED", "missing Nightly run ID", sha)
    if receipt["nightly_run_id"] != receipt["verified_nightly_run_id"]:
        return Decision("BLOCKED", "source Nightly API identity not verified", sha)
    if not _valid_digest(receipt.get("artifact_sha256")) or not _valid_digest(
        receipt.get("manifest_sha256")
    ):
        return Decision("BLOCKED", "missing or invalid immutable artifact hashes", sha)
    guard = _steps(receipt, ("scenarios", "soak", "live"), sha)
    if guard:
        return guard
    return Decision(
        "PASS",
        "full Weekly proof; immutable ref can be proposed",
        sha,
        f"weekly-{checkpoint_date}",
        receipt["manifest_sha256"],
    )


def immutable_ref(
    *, name: str, desired_sha: str, current_sha: str | None, proof: Decision
) -> Decision:
    """Create-if-absent planning; never force-update a historical tag."""
    if (
        not isinstance(proof, Decision)
        or proof.state != "PASS"
        or proof.sha != desired_sha
        or proof.planned_ref != name
    ):
        return Decision("BLOCKED", "ref proof mismatch", desired_sha)
    if current_sha is None:
        return Decision(
            "PASS", "CREATE_IF_ABSENT; server must atomically reject conflicts", desired_sha, name
        )
    if current_sha == desired_sha:
        return Decision("PASS", "idempotent; ref already names the proven SHA", desired_sha, name)
    return Decision("BLOCKED", "immutable ref already names another SHA", desired_sha, name)


CANDIDATE_PINS = (
    "fixtures",
    "scenarios",
    "dependencies",
    "backend",
    "model",
    "judge",
    "test_spec_revision",
)


def candidate_manifest(*, sha: str, cutoff_at: str, pins: Mapping[str, Any]) -> str | None:
    """The exact canonical text a frozen candidate is recorded as, or ``None``.

    The tag message and :func:`freeze_candidate`'s digest are the same bytes, so
    anyone holding only the immutable ref can recompute the digest it claims.
    """
    cutoff = _time(cutoff_at)
    if cutoff is None or not _valid_sha(sha) or not isinstance(pins, Mapping):
        return None
    return json.dumps(
        {"sha": sha, "cutoff": cutoff.isoformat(), "pins": dict(pins)},
        sort_keys=True,
        separators=(",", ":"),
    )


def freeze_candidate(
    *,
    sha: str,
    night: Decision,
    manifest: Mapping[str, Any],
    cutoff_at: str,
    nightly_completed_at: str,
    existing_sha: str | None,
    policy_approved: bool,
    existing_manifest_digest: str | None = None,
) -> Decision:
    """Report-only Tuesday freeze; existing SHA, pins and cutoff are immutable."""
    if policy_approved is not True:
        return Decision("BLOCKED", "#1283 candidate-freeze policy not approved", sha)
    if (
        not _valid_sha(sha)
        or not isinstance(night, Decision)
        or night.state != "PASS"
        or night.sha != sha
    ):
        return Decision("BLOCKED", "matching green Nightly required", sha)
    cutoff, completed = _time(cutoff_at), _time(nightly_completed_at)
    if cutoff is None or completed is None:
        return Decision("BLOCKED", "invalid UTC cutoff or completion time", sha)
    if completed > cutoff:
        return Decision("STALE", "Nightly completed after candidate cutoff", sha)
    if existing_sha is not None and existing_sha != sha:
        return Decision("BLOCKED", "candidate already frozen to a different SHA", sha)
    required = CANDIDATE_PINS
    if not isinstance(manifest, Mapping):
        return Decision("BLOCKED", "candidate pin manifest is not a mapping", sha)
    if set(manifest) != set(required) or any(
        not _valid_digest(manifest.get(key)) for key in required
    ):
        return Decision("BLOCKED", "candidate inputs incomplete or unpinned", sha)
    # Accept Mapping implementations while serializing a canonical JSON object.
    payload = candidate_manifest(sha=sha, cutoff_at=cutoff.isoformat(), pins=manifest)
    if payload is None:
        return Decision("BLOCKED", "candidate pin manifest is not serializable", sha)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    # A frozen candidate is its SHA *and* the complete pinned environment/cutoff.
    # Reusing the same SHA with changed fixtures or backend is not idempotent.
    # A missing old digest is unknown provenance, never permission to replace it.
    if existing_sha is None and existing_manifest_digest is not None:
        return Decision("BLOCKED", "orphaned candidate pin digest", sha)
    if existing_sha is not None and existing_manifest_digest != digest:
        return Decision("BLOCKED", "frozen candidate pins or cutoff differ", sha)
    return Decision(
        "PASS", "frozen candidate can be recorded, not released", sha, "biweekly/candidate", digest
    )


def release_evidence(
    *,
    frozen: Decision,
    release_parent_sha: str,
    manifest_digest: str,
    required_rows: Sequence[Mapping[str, Any]],
    manual_signoff: Mapping[str, Any] | None,
    policy_approved: bool,
) -> Decision:
    """No publishing; reject partial or stale real-platform evidence."""
    if policy_approved is not True:
        return Decision("BLOCKED", "#1283 / #1288 stable-release policy not approved")
    if (
        not isinstance(frozen, Decision)
        or frozen.state != "PASS"
        or not _valid_sha(frozen.sha)
        or frozen.planned_ref != "biweekly/candidate"
        or not _valid_digest(frozen.manifest_digest)
    ):
        return Decision("BLOCKED", "candidate is not frozen", getattr(frozen, "sha", None))
    if release_parent_sha != frozen.sha or manifest_digest != frozen.manifest_digest:
        return Decision(
            "STALE", "release parent or inputs do not match frozen candidate", frozen.sha
        )
    if (
        not isinstance(required_rows, Sequence)
        or isinstance(required_rows, (str, bytes))
        or not required_rows
    ):
        return Decision("BLOCKED", "mandatory matrix missing or invalid", frozen.sha)
    seen: set[str] = set()
    for row in required_rows:
        if not isinstance(row, Mapping):
            return Decision("BLOCKED", "invalid matrix row", frozen.sha)
        rid = row.get("id")
        if not isinstance(rid, str) or not rid or rid in seen:
            return Decision("BLOCKED", "duplicate or invalid matrix row", frozen.sha)
        seen.add(rid)
        if row.get("sha") != frozen.sha or row.get("manifest_sha256") != manifest_digest:
            return Decision("STALE", "matrix evidence belongs to another candidate", frozen.sha)
        if row.get("verified") is not True or not _valid_digest(row.get("artifact_sha256")):
            return Decision("BLOCKED", "unauthenticated or incomplete matrix row", frozen.sha)
        if row.get("result") == "FAIL":
            return Decision("FAIL", "mandatory matrix row failed", frozen.sha)
        if row.get("result") != "PASS":
            return Decision("BLOCKED", "mandatory matrix row not PASS", frozen.sha)
        if type(row.get("native_gui_required")) is not bool:
            return Decision("BLOCKED", "native GUI requirement is unspecified", frozen.sha)
        if row["native_gui_required"] and row.get("real_desktop") is not True:
            return Decision("BLOCKED", "headless substitute for required native GUI", frozen.sha)
    if not isinstance(manual_signoff, Mapping) or manual_signoff.get("verified") is not True:
        return Decision("BLOCKED", "authenticated manual sign-off missing", frozen.sha)
    if (
        manual_signoff.get("sha") != frozen.sha
        or manual_signoff.get("manifest_sha256") != manifest_digest
    ):
        return Decision("STALE", "manual sign-off is for another candidate", frozen.sha)
    if manual_signoff.get("result") == "FAIL":
        return Decision("FAIL", "manual sign-off failed", frozen.sha)
    if manual_signoff.get("result") != "PASS":
        return Decision("BLOCKED", "manual sign-off incomplete", frozen.sha)
    return Decision(
        "PASS",
        "candidate evidence complete; existing authorized release path still required",
        frozen.sha,
    )
