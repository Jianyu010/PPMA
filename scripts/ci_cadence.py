"""Offline, report-only promotion evidence decisions for PPMA issue #1284.

This module NEVER calls GitHub, makes model calls, or mutates git refs.  The caller
must independently authenticate provenance through trusted Actions API metadata;
untrusted artifacts alone cannot assert ``verified=True``.

No release gate is enabled until #1283's policy and ADR amendment are approved.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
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
    receipt: Mapping[str, Any],
    *,
    sha: str,
    night: Decision,
    checkpoint_date: str,
    expected_environment_digest: str | None = None,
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

    # #2098: cadence environment verification (#2098 F5)
    if receipt.get("environment_drift") is True:
        return Decision("BLOCKED", "BLOCKED (environment)", sha)
    env_digest = receipt.get("environment_digest")
    if env_digest == "unverified":
        return Decision("BLOCKED", "BLOCKED (environment)", sha)
    if expected_environment_digest is not None:
        if (
            not isinstance(env_digest, str)
            or not _valid_digest(env_digest)
            or env_digest != expected_environment_digest
        ):
            return Decision("BLOCKED", "BLOCKED (environment)", sha)
    elif env_digest is not None and not _valid_digest(env_digest):
        return Decision("BLOCKED", "BLOCKED (environment)", sha)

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
    secondary_receipts: Sequence[Mapping[str, Any]] | None = None,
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
    if secondary_receipts is not None:
        for sec in secondary_receipts:
            if not isinstance(sec, Mapping):
                return Decision("BLOCKED", "invalid secondary row receipt in evidence", frozen.sha)
            if sec.get("result") == "FAIL" or sec.get("state") == "FAIL":
                row_label = sec.get("id") or sec.get("platform") or "unknown"
                return Decision(
                    "FAIL", f"secondary row failed during candidate cycle: {row_label}", frozen.sha
                )
            if sec.get("result") == "BLOCKED" or sec.get("state") == "BLOCKED":
                row_label = sec.get("id") or sec.get("platform") or "unknown"
                return Decision(
                    "BLOCKED",
                    f"secondary row blocked during candidate cycle: {row_label}",
                    frozen.sha,
                )
    return Decision(
        "PASS",
        "candidate evidence complete; existing authorized release path still required",
        frozen.sha,
    )


SUPPORTED_PLATFORMS = frozenset(("linux", "macos", "windows"))
STANDARD_SECONDARY_PLATFORMS = ("macos", "windows")
DEFAULT_ROTATION_CONFIG = Path("docs/ops/cadence-rotation.json")
ROW_ID_PATTERN = re.compile(r"^[a-z0-9_-]+\Z")


def validate_rotation_config(config: Mapping[str, Any]) -> dict[str, Any]:
    """Validate secondary rotation config against cadence constraints.

    Rejects unknown rows, missing labels and impossible frequencies.
    """
    if not isinstance(config, Mapping):
        raise ValueError("cadence rotation config must be a JSON object")
    schema = config.get("schema")
    if not isinstance(schema, str) or not schema.startswith("ppma-cadence-rotation"):
        raise ValueError(f"invalid schema: {schema}")

    min_freq = config.get("min_frequency_per_week", 2)
    if type(min_freq) is not int or min_freq < 1 or min_freq > 7:
        raise ValueError(
            f"impossible frequency: min_frequency_per_week must be between 1 and 7, got {min_freq}"
        )

    rows = config.get("rows")
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)) or not rows:
        raise ValueError("cadence rotation config must list at least one row")

    validated_rows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    primary_row: dict[str, Any] | None = None

    for row in rows:
        if not isinstance(row, Mapping):
            raise ValueError("each rotation row must be an object")
        rid = row.get("id")
        if not isinstance(rid, str) or not ROW_ID_PATTERN.fullmatch(rid) or rid in seen_ids:
            raise ValueError(f"invalid or duplicate row id: {rid}")
        seen_ids.add(rid)

        platform = row.get("platform")
        if not isinstance(platform, str) or platform not in SUPPORTED_PLATFORMS:
            raise ValueError(f"unknown row platform: {platform}")

        backend = row.get("backend")
        if not isinstance(backend, str) or not backend:
            raise ValueError(f"missing backend label in row: {rid}")

        runner = row.get("runner")
        if not isinstance(runner, list) or any(
            not isinstance(lbl, str) or not lbl for lbl in runner
        ):
            raise ValueError(f"missing runner labels in row: {rid}")

        has_primary_flag = "primary" in row
        is_primary = row.get("primary")
        if has_primary_flag and type(is_primary) is not bool:
            raise ValueError(f"row primary must be boolean in row: {rid}")
        if is_primary is True and platform != "linux":
            raise ValueError(
                f"primary row must have platform 'linux', got '{platform}' in row: {rid}"
            )

        if not has_primary_flag and platform == "linux" and primary_row is None:
            effective_primary = True
        else:
            effective_primary = bool(is_primary)

        row_dict = {
            "id": rid,
            "platform": platform,
            "backend": backend,
            "runner": list(runner),
            "primary": effective_primary,
        }
        if row_dict["primary"]:
            if primary_row is not None:
                raise ValueError("multiple primary rows configured")
            primary_row = row_dict
        validated_rows.append(row_dict)

    if primary_row is None:
        raise ValueError("no primary row configured")

    secondary_rows = [r for r in validated_rows if not r["primary"]]
    if secondary_rows and len(secondary_rows) * min_freq > 7:
        raise ValueError(
            f"impossible frequency: {len(secondary_rows)} secondary rows with "
            f"{min_freq} runs/week exceeds 7 nights/week"
        )

    return {
        "schema": schema,
        "min_frequency_per_week": min_freq,
        "rows": validated_rows,
    }


def secondary_rotation(at: date | datetime, config: Mapping[str, Any]) -> dict[str, Any]:
    """Pure function of date and config selecting tonight's secondary platform row.

    - If no secondary row is configured: returns state NOT_CONFIGURED and missing labels.
    - If a secondary row has no runner: returns state BLOCKED with 'BLOCKED (no runner)'.
    - If a secondary row is scheduled: returns state CONFIGURED with the row.
    """
    if isinstance(at, datetime):
        if at.tzinfo is None:
            raise ValueError("cadence rotation time must be timezone-aware")
        target_date = at.astimezone(UTC).date()
    elif isinstance(at, date):
        target_date = at
    else:
        raise TypeError("at must be date or timezone-aware datetime")

    valid_config = validate_rotation_config(config)
    configured_platforms = {r["platform"] for r in valid_config["rows"]}
    missing_platforms = [p for p in STANDARD_SECONDARY_PLATFORMS if p not in configured_platforms]

    secondary_rows = sorted(
        [r for r in valid_config["rows"] if not r["primary"]],
        key=lambda r: r["id"],
    )

    if not secondary_rows:
        missing_desc = ", ".join(missing_platforms) if missing_platforms else "none"
        return {
            "date": target_date.isoformat(),
            "state": "NOT_CONFIGURED",
            "row": None,
            "reason": f"no secondary rows configured; missing: {missing_desc}",
            "missing_labels": missing_platforms,
        }

    idx = target_date.toordinal() % len(secondary_rows)
    selected = secondary_rows[idx]
    runner = selected.get("runner", [])
    if not runner:
        return {
            "date": target_date.isoformat(),
            "state": "BLOCKED",
            "row": selected,
            "reason": f"BLOCKED (no runner): secondary row '{selected['id']}' has no runner",
            "missing_labels": missing_platforms,
        }

    return {
        "date": target_date.isoformat(),
        "state": "CONFIGURED",
        "row": selected,
        "reason": f"scheduled secondary row: {selected['id']}",
        "missing_labels": missing_platforms,
    }


def rotation_schedule(
    start: date | datetime,
    config: Mapping[str, Any],
    days: int = 14,
) -> list[dict[str, Any]]:
    """Generate rotation decisions across `days` consecutive days starting at `start`."""
    if isinstance(start, datetime):
        if start.tzinfo is None:
            raise ValueError("cadence rotation time must be timezone-aware")
        base_date = start.astimezone(UTC).date()
    elif isinstance(start, date):
        base_date = start
    else:
        raise TypeError("start must be date or timezone-aware datetime")

    return [secondary_rotation(base_date + timedelta(days=i), config) for i in range(days)]


def format_rotation_table(schedule: Sequence[Mapping[str, Any]]) -> str:
    """Format a 14-day schedule as a deterministic Markdown table."""
    lines = [
        "| Date | Platform | Row ID | Runner | State | Reason |",
        "|---|---|---|---|---|---|",
    ]
    for item in schedule:
        dt = item.get("date", "")
        row = item.get("row") or {}
        platform = row.get("platform", "-")
        rid = row.get("id", "-")
        runner = ", ".join(row.get("runner", [])) if row.get("runner") else "none"
        state = item.get("state", "")
        reason = item.get("reason", "")
        lines.append(f"| {dt} | {platform} | {rid} | {runner} | {state} | {reason} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """CLI helper for cadence secondary rotation inspection and workflow integration."""
    parser = argparse.ArgumentParser(
        prog="ci_cadence", description="Cadence secondary rotation helper"
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_ROTATION_CONFIG)
    parser.add_argument("--at", help="ISO datetime or date (defaults to UTC today)")
    parser.add_argument("--table", action="store_true", help="Print 14-day rotation table")
    parser.add_argument("--days", type=int, default=14, help="Days to show in table (default: 14)")
    parser.add_argument("--github-output", type=Path, help="Write GitHub Action step outputs")
    parser.add_argument("--check", action="store_true", help="Validate config only")
    args = parser.parse_args(argv)

    if not args.config.is_file():
        sys.stderr.write(f"Config file not found: {args.config}\n")
        return 2

    try:
        raw_config = json.loads(args.config.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        sys.stderr.write(f"Config read/parse error: {exc}\n")
        return 1

    if args.check:
        try:
            validate_rotation_config(raw_config)
            print("Configuration is valid.")
            return 0
        except ValueError as exc:
            sys.stderr.write(f"Config validation error: {exc}\n")
            return 1

    if args.at:
        try:
            at_dt = datetime.fromisoformat(args.at.replace("Z", "+00:00"))
            at_val: date | datetime = at_dt.astimezone(UTC).date() if at_dt.tzinfo else at_dt.date()
        except ValueError:
            try:
                at_val = date.fromisoformat(args.at)
            except ValueError as exc:
                sys.stderr.write(f"Invalid date/datetime: {args.at} ({exc})\n")
                return 1
    else:
        at_val = datetime.now(UTC).date()

    if args.table:
        sched = rotation_schedule(at_val, raw_config, days=args.days)
        print(format_rotation_table(sched))
        return 0

    decision = secondary_rotation(at_val, raw_config)
    row = decision.get("row") or {}
    row_id = row.get("id", "")
    platform = row.get("platform", "")
    backend = row.get("backend", "fake")
    state = decision["state"]
    reason = decision["reason"]
    missing = ",".join(decision.get("missing_labels", []))
    runner_json = json.dumps(row.get("runner", []))

    print(f"Date: {decision['date']}")
    print(f"State: {state}")
    print(f"Row: {row_id or 'none'}")
    print(f"Reason: {reason}")

    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as out:
            out.write(f"row={row_id}\n")
            out.write(f"platform={platform}\n")
            out.write(f"backend={backend}\n")
            out.write(f"state={state}\n")
            out.write(f"reason={reason}\n")
            out.write(f"missing_labels={missing}\n")
            out.write(f"runner={runner_json}\n")

    return 0


if __name__ == "__main__":
    sys.exit(main())
