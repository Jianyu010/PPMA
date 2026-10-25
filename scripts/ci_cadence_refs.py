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

_WEEKLY = re.compile(r"weekly/(\d{4}-\d{2}-\d{2})\Z")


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
    planned = immutable_ref(
        name=name, desired_sha=desired_sha, current_sha=None, proof=proof
    )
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
        return immutable_ref(
            name=name, desired_sha=desired_sha, current_sha=after, proof=proof
        )
    except (OSError, ValueError, TypeError, urllib.error.HTTPError) as exc:
        return Decision(
            "BLOCKED",
            f"checkpoint API evidence unavailable ({type(exc).__name__})",
            desired_sha,
        )
