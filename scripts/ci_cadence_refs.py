"""Strict, opt-in, create-only GitHub Weekly checkpoint ref writer (#1284).

Each writer has exactly one approved caller (``weekly-checkpoint.yml`` and
``biweekly-candidate.yml``, both created by an observer of a completed Cadence evidence run), and
GitHub is the atomic CAS authority (the only write is POST /git/refs, never PATCH or DELETE, and
an ambiguous POST is never automatically retried). The reader does: ``scripts.ci_release`` reads
the frozen ``biweekly-candidate-YYYY-MM-DD`` tag to decide which commit a release names.
"""

from __future__ import annotations

import hashlib
import json
import re
import urllib.error
from collections.abc import Mapping
from contextlib import suppress
from datetime import date
from typing import Any

from scripts.ci_cadence import (
    CANDIDATE_PINS,
    DIGEST,
    SHA,
    Decision,
    candidate_manifest,
    freeze_candidate,
    immutable_ref,
)

_WEEKLY = re.compile(r"weekly-(\d{4}-\d{2}-\d{2})\Z")
_CANDIDATE = re.compile(r"biweekly-candidate-(\d{4}-\d{2}-\d{2})\Z")


def _calendar(day: str) -> bool:
    try:
        return date.fromisoformat(day).isoformat() == day
    except ValueError:
        return False


def _valid_checkpoint(name: str) -> bool:
    """Only a concrete calendar date under the immutable weekly namespace."""
    found = _WEEKLY.fullmatch(name)
    return found is not None and _calendar(found.group(1))


def _valid_candidate(name: str) -> bool:
    """Only a concrete calendar date under the immutable candidate namespace."""
    found = _CANDIDATE.fullmatch(name)
    return found is not None and _calendar(found.group(1))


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

    The policy flag is fail-closed; the one approved caller is
    :func:`scripts.ci_cadence_checkpoint.advance`, run by ``weekly-checkpoint.yml``. An existing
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
        # The refusal is kept, not swallowed: a 404 (GitHub will not resolve that object for a
        # new ref), a 401/403 (token or ruleset) and a 422 (name already taken) each need a
        # different repair, and a frozen receipt that only says "unconfirmed" cannot say which
        # one happened (#2100).
        refusal = ""
        try:
            gh.call(
                "POST",
                "/git/refs",
                {"ref": f"refs/tags/{name}", "sha": desired_sha},
            )
        except urllib.error.HTTPError as exc:
            refusal = f" (HTTP {exc.code})"
        except (OSError, ValueError, TypeError) as exc:
            refusal = f" ({type(exc).__name__})"
        after = _exact_ref(gh, name)
        if after is None:
            return Decision("BLOCKED", f"checkpoint creation unconfirmed{refusal}", desired_sha)
        return immutable_ref(name=name, desired_sha=desired_sha, current_sha=after, proof=proof)
    except (OSError, ValueError, TypeError, urllib.error.HTTPError) as exc:
        return Decision(
            "BLOCKED",
            f"checkpoint API evidence unavailable ({type(exc).__name__})",
            desired_sha,
        )


def _canonical_candidate(text: str) -> tuple[str, str] | None:
    """(candidate SHA, manifest digest) from a tag message, only for exact bytes."""
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    if not isinstance(parsed, dict) or set(parsed) != {"sha", "cutoff", "pins"}:
        return None
    sha, cutoff, pins = parsed["sha"], parsed["cutoff"], parsed["pins"]
    if not isinstance(sha, str) or not isinstance(cutoff, str) or not isinstance(pins, dict):
        return None
    if set(pins) != set(CANDIDATE_PINS) or any(
        not isinstance(value, str) or DIGEST.fullmatch(value) is None for value in pins.values()
    ):
        return None
    # Only the one canonical serialization is a frozen candidate: a reordered or
    # reformatted message is unknown provenance, never an equivalent pin set.
    if candidate_manifest(sha=sha, cutoff_at=cutoff, pins=pins) != text:
        return None
    return sha, hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_candidate(gh: Any, name: str) -> tuple[str, str] | None:
    """Read an exact annotated candidate tag as (candidate SHA, manifest digest)."""
    try:
        response = gh.call("GET", f"/git/ref/tags/{name}")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if not isinstance(response, Mapping) or response.get("ref") != f"refs/tags/{name}":
        raise ValueError("incomplete ref response")
    ref = response.get("object")
    if (
        not isinstance(ref, Mapping)
        or ref.get("type") != "tag"
        or not isinstance(ref.get("sha"), str)
        or SHA.fullmatch(ref["sha"]) is None
    ):
        raise ValueError("candidate is not an annotated tag object")
    tag = gh.call("GET", f"/git/tags/{ref['sha']}")
    if not isinstance(tag, Mapping) or tag.get("tag") != name:
        raise ValueError("incomplete tag object response")
    commit = tag.get("object")
    if (
        not isinstance(commit, Mapping)
        or commit.get("type") != "commit"
        or not isinstance(commit.get("sha"), str)
        or SHA.fullmatch(commit["sha"]) is None
    ):
        raise ValueError("candidate tag does not name a commit")
    message = tag.get("message")
    if not isinstance(message, str):
        raise ValueError("candidate tag carries no manifest")
    parsed = _canonical_candidate(message.rstrip("\n"))
    if parsed is None or parsed[0] != commit["sha"]:
        raise ValueError("candidate tag manifest is not the frozen candidate")
    return commit["sha"], parsed[1]


def create_biweekly_candidate(
    gh: Any,
    *,
    name: str,
    desired_sha: str,
    pins: Mapping[str, Any],
    cutoff_at: str,
    nightly_completed_at: str,
    night: Decision,
    policy_approved: bool = False,
) -> Decision:
    """Create-if-absent biweekly candidate tag; never move or rewrite one.

    The tag is annotated and its message is the canonical frozen-candidate text, so
    the pinned SHA, cutoff and inputs are readable from the ref alone and a later
    ``main`` merge cannot alter them. The policy flag is fail-closed; the one caller
    that passes the literal #1283 D11 approval is
    :func:`scripts.ci_cadence_candidate_freeze.freeze`.
    """
    if policy_approved is not True:
        return Decision("BLOCKED", "#1283 candidate-freeze policy not approved", desired_sha)
    if (
        not isinstance(name, str)
        or not _valid_candidate(name)
        or not isinstance(night, Decision)
        or night.state != "PASS"
        or night.sha != desired_sha
    ):
        return Decision("BLOCKED", "invalid candidate ref, SHA or Nightly proof", desired_sha)
    if (
        not isinstance(pins, Mapping)
        or set(pins) != set(CANDIDATE_PINS)
        or any(
            not isinstance(value, str) or DIGEST.fullmatch(value) is None for value in pins.values()
        )
    ):
        return Decision("BLOCKED", "candidate inputs incomplete or unpinned", desired_sha)
    payload = candidate_manifest(sha=desired_sha, cutoff_at=cutoff_at, pins=pins)
    if payload is None:
        return Decision("BLOCKED", "invalid candidate cutoff or pin manifest", desired_sha)

    def frozen(existing: tuple[str, str] | None) -> Decision:
        return freeze_candidate(
            sha=desired_sha,
            night=night,
            manifest=pins,
            cutoff_at=cutoff_at,
            nightly_completed_at=nightly_completed_at,
            existing_sha=None if existing is None else existing[0],
            existing_manifest_digest=None if existing is None else existing[1],
            policy_approved=True,
        )

    # Every input is checked before any network call, so an invalid time can never
    # be reported as an unavailable API or a malformed remote tag.
    planned = frozen(None)
    if planned.state != "PASS":
        return planned
    if planned.manifest_digest != hashlib.sha256(payload.encode("utf-8")).hexdigest():
        return Decision("BLOCKED", "candidate manifest is not the frozen one", desired_sha)
    try:
        existing = read_candidate(gh, name)
        decision = frozen(existing)
        if decision.state != "PASS":
            return decision
        if existing is not None:
            return decision

        tag = gh.call(
            "POST",
            "/git/tags",
            {"tag": name, "message": payload + "\n", "object": desired_sha, "type": "commit"},
        )
        object_sha = tag.get("sha") if isinstance(tag, Mapping) else None
        if not isinstance(object_sha, str) or SHA.fullmatch(object_sha) is None:
            return Decision("BLOCKED", "candidate tag object unconfirmed", desired_sha)

        # GitHub POST /git/refs fails atomically on duplicate names. Never retry
        # an ambiguous create: only reread the exact tag.
        with suppress(OSError, ValueError, TypeError, urllib.error.HTTPError):
            gh.call("POST", "/git/refs", {"ref": f"refs/tags/{name}", "sha": object_sha})
        after = read_candidate(gh, name)
        if after is None:
            return Decision("BLOCKED", "candidate creation unconfirmed", desired_sha)
        return frozen(after)
    except (OSError, ValueError, TypeError, urllib.error.HTTPError) as exc:
        return Decision(
            "BLOCKED",
            f"candidate API evidence unavailable ({type(exc).__name__})",
            desired_sha,
        )
