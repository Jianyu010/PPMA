"""Read-only, redacted cross-cadence ref inventory for #1284.

A Git ref is not proof that its creating workflow passed. This report labels a
recorded Weekly ref as RECORDED_UNVERIFIED until a separate authenticated
checkpoint observer receipt is checked. A canonical candidate tag proves only
its immutable SHA/pins, not #1288's physical matrix or human sign-off.
No release or pointer is ever written here.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import urllib.error
from collections.abc import Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from scripts.ci_cadence import SHA
from scripts.ci_cadence_refs import read_candidate
from scripts.ci_gate import GitHub

_WEEKLY = re.compile(r"weekly-(\d{4}-\d{2}-\d{2})\Z")
_CANDIDATE = re.compile(r"biweekly-candidate-(\d{4}-\d{2}-\d{2})\Z")


def _latest_ref(
    gh: Any,
    prefix: str,
    pattern: re.Pattern[str],
    *,
    inventory: list[tuple[str, str, str]] | None = None,
) -> tuple[str, Mapping[str, Any]] | None:
    refs = gh.call("GET", f"/git/matching-refs/tags/{prefix}")
    if not isinstance(refs, list):
        raise ValueError("invalid ref listing")
    candidates: list[tuple[str, Mapping[str, Any]]] = []
    for item in refs:
        if not isinstance(item, Mapping):
            raise ValueError("malformed ref entry")
        full = item.get("ref")
        if not isinstance(full, str) or not full.startswith(f"refs/tags/{prefix}"):
            raise ValueError("unexpected ref entry")
        name = full.removeprefix("refs/tags/")
        match = pattern.fullmatch(name)
        if match is None:
            # An invalid future-looking tag cannot be silently ignored in favor
            # of an older green one.
            raise ValueError("invalid cadence ref name")
        try:
            day = date.fromisoformat(match.group(1))
            if day.isoformat() != match.group(1):
                raise ValueError("noncanonical ref date")
            # A future Weekly tag cannot be a completed rollback checkpoint.
            # Candidate fixtures may describe the next release Tuesday, so this
            # temporal rule is deliberately limited to observed Weekly refs.
            if prefix == "weekly-" and day > datetime.now(UTC).date():
                raise ValueError("future Weekly checkpoint")
        except ValueError as exc:
            raise ValueError("invalid cadence ref date") from exc
        if inventory is not None:
            # Compare the complete validated namespace, not only the newest tag.
            obj = item.get("object")
            if (
                not isinstance(obj, Mapping)
                or obj.get("type") not in ("tag", "commit")
                or not isinstance(obj.get("sha"), str)
                or SHA.fullmatch(obj["sha"]) is None
            ):
                raise ValueError("invalid Weekly inventory object")
            inventory.append((name, obj["type"], obj["sha"]))
        candidates.append((name, item))
    return max(candidates, key=lambda entry: entry[0]) if candidates else None


def _read_weekly_checkpoint(gh: Any) -> dict[str, Any]:
    """Read the newest immutable Weekly ref; this is not an authenticated PASS."""
    inventory: list[tuple[str, str, str]] = []
    latest = _latest_ref(gh, "weekly-", _WEEKLY, inventory=inventory)
    inventory_sha256 = hashlib.sha256(
        json.dumps(sorted(inventory), separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    if latest is None:
        return {
            "state": "BLOCKED",
            "reason": "no recorded Weekly checkpoint",
            "inventory_sha256": inventory_sha256,
        }
    name, ref = latest
    obj = ref.get("object")
    if isinstance(obj, Mapping) and obj.get("type") == "tag":
        tag_sha = obj.get("sha")
        if not isinstance(tag_sha, str) or SHA.fullmatch(tag_sha) is None:
            raise ValueError("invalid annotated Weekly ref")
        tag = gh.call("GET", f"/git/tags/{tag_sha}")
        if not isinstance(tag, Mapping) or tag.get("tag") != name:
            raise ValueError("mismatched annotated Weekly tag")
        obj = tag.get("object")
    if (
        not isinstance(obj, Mapping)
        or obj.get("type") != "commit"
        or not isinstance(obj.get("sha"), str)
        or SHA.fullmatch(obj["sha"]) is None
    ):
        raise ValueError("invalid Weekly ref object")
    return {
        "state": "RECORDED_UNVERIFIED",
        "tag": name,
        "sha": obj["sha"],
        "inventory_sha256": inventory_sha256,
        "reason": "immutable ref exists; authenticated checkpoint receipt required",
    }


def _read_weekly_pointer(gh: Any) -> str | None:
    """Read the exact lightweight alias, never infer it from a prefix match."""
    try:
        ref = gh.call("GET", "/git/ref/tags/latest-weekly-pass")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if not isinstance(ref, Mapping) or ref.get("ref") != "refs/tags/latest-weekly-pass":
        raise ValueError("invalid Weekly pointer ref identity")
    obj = ref.get("object")
    if not isinstance(obj, Mapping) or obj.get("type") != "commit":
        raise ValueError("invalid Weekly pointer commit")
    sha = obj.get("sha")
    if not isinstance(sha, str) or SHA.fullmatch(sha) is None:
        raise ValueError("invalid Weekly pointer SHA")
    return sha


def inspect(gh: Any, nightly: Mapping[str, Any]) -> dict[str, Any]:
    """Observe refs only; never convert a tag's existence into a release PASS."""
    report: dict[str, Any] = {
        "schema_version": 1,
        "mode": "read-only; recorded refs are not authenticated promotion evidence",
        "latest_proven_nightly": {"state": "BLOCKED", "reason": "no trusted Nightly report"},
        "weekly_checkpoint": {"state": "BLOCKED", "reason": "no checkpoint verified"},
        "latest_weekly_pointer": {"state": "BLOCKED", "reason": "alias not authenticated"},
        "biweekly_candidate": {"state": "BLOCKED", "reason": "no frozen candidate verified"},
        "stable_release": {
            "state": "BLOCKED",
            "reason": "physical matrix and manual sign-off not authenticated by this audit",
        },
    }
    if isinstance(nightly, Mapping):
        source = nightly.get("latest_proven_nightly")
        if isinstance(source, Mapping) and source.get("state") == "PASS":
            sha, run_id, attempt = source.get("sha"), source.get("run_id"), source.get("attempt")
            if (
                isinstance(sha, str)
                and SHA.fullmatch(sha)
                and type(run_id) is int
                and run_id > 0
                and type(attempt) is int
                and attempt > 0
            ):
                report["latest_proven_nightly"] = {
                    "state": "PASS",
                    "sha": sha,
                    "run_id": run_id,
                    "attempt": attempt,
                }

    initial_inventory_ok = True
    try:
        report["weekly_checkpoint"] = _read_weekly_checkpoint(gh)
    except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException):
        initial_inventory_ok = False
        report["weekly_checkpoint"] = {
            "state": "BLOCKED",
            "reason": "Weekly ref inventory unavailable or malformed",
        }

    # The mutable alias is informational only. Even a matching SHA cannot
    # authenticate its CAS history or the Weekly run that produced the tag.
    # Re-read around the comparison so a concurrent update cannot be called
    # a stable observation; this is still not an atomic snapshot.
    try:
        checkpoint = report["weekly_checkpoint"]
        # A failed alias GET must not bypass the second Weekly inventory.
        # The checkpoint could roll over while the alias endpoint is failing;
        # both observations must then be BLOCKED rather than showing an old SHA.
        pointer_error = False
        try:
            before = _read_weekly_pointer(gh)
            after = _read_weekly_pointer(gh)
        except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException):
            pointer_error = True
            before = after = None
        # Bracket the alias reads with a second full Weekly inventory.
        # If the namespace changes or becomes unreadable, invalidate BOTH
        # observations: retaining the old checkpoint would mislead consumers.
        # No two separate GitHub reads form an atomic snapshot.
        try:
            refreshed = _read_weekly_checkpoint(gh)
        except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException):
            report["weekly_checkpoint"] = {
                "state": "BLOCKED",
                "reason": "Weekly checkpoint rescan unavailable or malformed",
            }
            raise
        if not initial_inventory_ok:
            report["weekly_checkpoint"] = {
                "state": "BLOCKED",
                "reason": "initial Weekly checkpoint inventory unavailable or malformed",
            }
            raise ValueError("initial Weekly inventory unavailable")
        if refreshed != checkpoint:
            report["weekly_checkpoint"] = {
                "state": "BLOCKED",
                "reason": "Weekly checkpoint changed during inventory",
            }
            raise ValueError("Weekly checkpoint changed during inventory")
        if pointer_error:
            raise ValueError("Weekly pointer read failed")
        if before != after:
            # Preserve the specific CAS race diagnosis in the redacted audit.
            # This is not a transport or permission failure.
            report["latest_weekly_pointer"] = {
                "state": "BLOCKED",
                "reason": "Weekly pointer changed during inventory",
            }
            raise ValueError("Weekly pointer changed during inventory")
        if after is None:
            report["latest_weekly_pointer"] = {
                "state": "BLOCKED",
                "reason": "alias not observed (404); absence and CAS progress unverified",
            }
        elif checkpoint.get("state") != "RECORDED_UNVERIFIED":
            report["latest_weekly_pointer"] = {
                "state": "BLOCKED",
                "reason": "cannot compare alias with an authenticated checkpoint inventory",
            }
        elif after != checkpoint.get("sha"):
            report["latest_weekly_pointer"] = {
                "state": "STALE",
                "sha": after,
                "reason": "alias differs from newest recorded immutable checkpoint",
            }
        else:
            report["latest_weekly_pointer"] = {
                "state": "RECORDED_UNVERIFIED",
                "sha": after,
                "reason": "alias matches recorded checkpoint; CAS and run proof not authenticated",
            }
    except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException):
        # Preserve the cause when a failed/changed Weekly namespace, rather
        # than an alias GET, invalidated both observations. Never expose the
        # transport exception (which can contain credentials) in the receipt.
        checkpoint_reason = report["weekly_checkpoint"].get("reason")
        pointer_reason = report["latest_weekly_pointer"].get("reason")
        if pointer_reason == "Weekly pointer changed during inventory":
            reason = pointer_reason
        elif checkpoint_reason in (
            "Weekly checkpoint rescan unavailable or malformed",
            "initial Weekly checkpoint inventory unavailable or malformed",
            "Weekly checkpoint changed during inventory",
        ):
            reason = checkpoint_reason
        else:
            reason = "Weekly pointer inventory unavailable or malformed"
        report["latest_weekly_pointer"] = {"state": "BLOCKED", "reason": reason}

    try:
        latest = _latest_ref(gh, "biweekly-candidate-", _CANDIDATE)
        if latest is not None:
            name, _ = latest
            verified = read_candidate(gh, name)
            if verified is None:
                raise ValueError("candidate disappeared during read")
            sha, digest = verified
            report["biweekly_candidate"] = {
                "state": "RECORDED_UNVERIFIED",
                "tag": name,
                "sha": sha,
                "manifest_sha256": digest,
                "reason": "canonical frozen inputs; physical matrix and sign-off not verified",
            }
    except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException):
        report["biweekly_candidate"] = {
            "state": "BLOCKED",
            "reason": "candidate ref missing or invalid",
        }
    return report


def summary(report: Mapping[str, Any]) -> str:
    lines = [
        "## Release cadence inventory (#1284; read-only)",
        "",
        "A recorded tag is not a PASS or release authorization.",
        "",
    ]
    for key, label in (
        ("latest_proven_nightly", "Latest proven Nightly"),
        ("weekly_checkpoint", "Weekly rollback checkpoint"),
        ("latest_weekly_pointer", "Mutable Weekly alias (observation only)"),
        ("biweekly_candidate", "Frozen Tuesday candidate"),
        ("stable_release", "Friday stable release"),
    ):
        stage = report[key]
        line = f"- {label}: {stage['state']}"
        for field in ("tag", "sha", "manifest_sha256", "run_id", "attempt"):
            value = stage.get(field)
            if isinstance(value, (str, int)) and (
                field not in ("sha", "manifest_sha256")
                or re.fullmatch(
                    r"[0-9a-f]{40}" if field == "sha" else r"[0-9a-f]{64}",
                    str(value),
                )
            ):
                line += f" | {field}={value}"
        line += f" — {stage.get('reason', 'source audited separately')}"
        lines.append(line)
    lines.extend(["", "No stable tag is written or approved by this inventory.", ""])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nightly-report", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        nightly = json.loads(args.nightly_report.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        nightly = {}
    report = inspect(GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"]), nightly)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    rendered = summary(report)
    print(rendered)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
            out.write(rendered)
    # This is observational: a missing future candidate is not a workflow failure.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
