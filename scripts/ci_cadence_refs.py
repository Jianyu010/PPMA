"""Strict, opt-in, create-only GitHub Weekly checkpoint ref writer (#1284).

Nothing imports or invokes this module from a workflow. #1283 must approve any
future caller. GitHub is the atomic CAS authority: the only write is POST /git/refs,
never PATCH or DELETE, and an ambiguous POST is never automatically retried.
"""

from __future__ import annotations

import re
import urllib.error
from collections.abc import Mapping
from contextlib import suppress
from datetime import date
from typing import Any

from scripts.ci_cadence import DIGEST, SHA, Decision, immutable_ref

_WEEKLY = re.compile(r"weekly-(\d{4}-\d{2}-\d{2})\Z")


def _valid_checkpoint(name: str) -> bool:
    """Only a concrete calendar date under the immutable weekly namespace."""
    found = _WEEKLY.fullmatch(name)
    if found is None:
        return False
    try:
        return date.fromisoformat(found.group(1)).isoformat() == found.group(1)
    except ValueError:
        return False


def _exact_ref(gh: Any, name: str) -> str | None:
    """Read an exact lightweight tag, rejecting any ambiguous object shape."""
    try:
        response = gh.call("GET", f"/git/ref/tags/{name}")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if not isinstance(response, Mapping) or response.get("ref") != f"refs/tags/{name}":
        raise ValueError("incomplete ref response")
    obj = response.get("object")
    if not isinstance(obj, Mapping) or obj.get("type") != "commit":
        raise ValueError("checkpoint is not a lightweight commit tag")
    sha = obj.get("sha")
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise ValueError("invalid ref object SHA")
    return sha


def create_weekly_checkpoint(
    gh: Any,
    *,
    name: str,
    desired_sha: str,
    proof: Decision,
    policy_approved: bool = False,
) -> Decision:
    """Create-if-absent with one POST at most; never move a checkpoint.

    The policy flag is fail-closed, and no production caller exists. An existing
    same-SHA tag is idempotent; a conflicting tag stays immutable. 422 or a lost
    POST response is resolved only by a fresh authoritative GET, not a retry.
    """
    if policy_approved is not True:
        return Decision("BLOCKED", "#1283 weekly checkpoint policy not approved", desired_sha)
    if (
        not isinstance(name, str)
        or not _valid_checkpoint(name)
        or not isinstance(desired_sha, str)
        or SHA.fullmatch(desired_sha) is None
        or not isinstance(proof.manifest_digest, str)
        or DIGEST.fullmatch(proof.manifest_digest) is None
    ):
        return Decision("BLOCKED", "invalid checkpoint ref, SHA or proof digest", desired_sha)
    planned = immutable_ref(name=name, desired_sha=desired_sha, current_sha=None, proof=proof)
    if planned.state != "PASS":
        return planned
    try:
        current = _exact_ref(gh, name)
        decision = immutable_ref(
            name=name, desired_sha=desired_sha, current_sha=current, proof=proof
        )
        if decision.state != "PASS" or current is not None:
            return decision

        # GitHub POST /git/refs fails atomically on duplicate names. Never
        # retry an ambiguous create (timeout/422): only reread its exact tag.
        with suppress(OSError, ValueError, TypeError, urllib.error.HTTPError):
            gh.call(
                "POST",
                "/git/refs",
                {"ref": f"refs/tags/{name}", "sha": desired_sha},
            )
        after = _exact_ref(gh, name)
        if after is None:
            return Decision("BLOCKED", "checkpoint creation unconfirmed", desired_sha)
        return immutable_ref(name=name, desired_sha=desired_sha, current_sha=after, proof=proof)
    except (OSError, ValueError, TypeError, urllib.error.HTTPError) as exc:
        return Decision(
            "BLOCKED",
            f"checkpoint API evidence unavailable ({type(exc).__name__})",
            desired_sha,
        )


_LATEST_WEEKLY = "latest-weekly-pass"


def advance_latest_weekly_pass(
    gh: Any,
    *,
    checkpoint_name: str,
    desired_sha: str,
    proof: Decision,
    policy_approved: bool = False,
) -> Decision:
    """Move a lightweight pointer monotonically without changing historic tags.

    Unconnected opt-in helper. A future trusted main-only caller must authenticate
    complete Weekly evidence before constructing proof. The immutable dated
    checkpoint must already name the proven SHA. GitHub's non-forced PATCH is
    the final fast-forward check if another workflow wins the race.
    There is at most one write, even if the response is lost.
    """
    if policy_approved is not True:
        return Decision("BLOCKED", "Weekly pointer promotion not authorized", desired_sha)
    if (
        not isinstance(checkpoint_name, str)
        or not _valid_checkpoint(checkpoint_name)
        or not isinstance(desired_sha, str)
        or SHA.fullmatch(desired_sha) is None
        or not isinstance(proof, Decision)
        or proof.state != "PASS"
        or proof.sha != desired_sha
        or proof.planned_ref != checkpoint_name
        or not isinstance(proof.manifest_digest, str)
        or DIGEST.fullmatch(proof.manifest_digest) is None
    ):
        return Decision("BLOCKED", "unproven checkpoint or invalid pointer inputs", desired_sha)
    try:
        if _exact_ref(gh, checkpoint_name) != desired_sha:
            return Decision("BLOCKED", "immutable Weekly tag is absent or mismatched", desired_sha)
        current = _exact_ref(gh, _LATEST_WEEKLY)
        if current == desired_sha:
            return Decision("PASS", "idempotent Weekly pointer", desired_sha, _LATEST_WEEKLY)
        # A descendant of a previous pointer still must be on main's ancestry.
        on_main = gh.call("GET", f"/compare/{desired_sha}...main?per_page=1")
        if not isinstance(on_main, Mapping) or on_main.get("status") not in ("ahead", "identical"):
            return Decision("BLOCKED", "checkpoint no longer on main ancestry", desired_sha)
        if current is not None:
            forward = gh.call("GET", f"/compare/{current}...{desired_sha}?per_page=1")
            if (
                not isinstance(forward, Mapping)
                or forward.get("status") != "ahead"
                or type(forward.get("ahead_by")) is not int
                or forward["ahead_by"] <= 0
            ):
                return Decision("BLOCKED", "out-of-order or divergent Weekly pointer", desired_sha)
        try:
            if current is None:
                # Atomic create, not update; concurrent creator makes POST fail.
                gh.call(
                    "POST",
                    "/git/refs",
                    {"ref": f"refs/tags/{_LATEST_WEEKLY}", "sha": desired_sha},
                )
            else:
                # NEVER force: concurrent newer tip makes this non-FF and rejects it.
                gh.call(
                    "PATCH",
                    f"/git/refs/tags/{_LATEST_WEEKLY}",
                    {"sha": desired_sha, "force": False},
                )
        except (OSError, ValueError, TypeError, urllib.error.HTTPError):
            # Ambiguous response => authoritative read ONLY; never retry writes.
            pass
        final = _exact_ref(gh, _LATEST_WEEKLY)
        if final == desired_sha:
            return Decision("PASS", "confirmed forward Weekly pointer", desired_sha, _LATEST_WEEKLY)
        return Decision("BLOCKED", "pointer race or update unconfirmed", desired_sha)
    except (OSError, ValueError, TypeError, urllib.error.HTTPError) as exc:
        return Decision(
            "BLOCKED", f"pointer API evidence unavailable ({type(exc).__name__})", desired_sha
        )
