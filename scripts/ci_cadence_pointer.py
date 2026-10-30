"""Offline, non-authorizing monotonic Weekly pointer planner (#1284).

The GitHub REST API does not provide an expected-old-SHA compare-and-swap
precondition on PATCH /git/refs. This module deliberately never writes a ref:
read/compare/PATCH is not atomic under concurrent workflow retries.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date

from scripts.ci_cadence import SHA, Decision

CAS_REQUIRED_REASON = (
    "monotonic candidate found, but GitHub REST has no atomic pointer CAS; no write"
)


def _weekly_date(name: str) -> date | None:
    if not isinstance(name, str) or not name.startswith("weekly-"):
        return None
    raw = name.removeprefix("weekly-")
    try:
        day = date.fromisoformat(raw)
    except ValueError:
        return None
    return day if day.isoformat() == raw else None


def plan_latest_weekly_pass(
    *,
    proof: Decision,
    checkpoint_refs: Mapping[str, str],
    current_pointer_sha: str | None,
    current_is_ancestor: bool | None,
    refs_complete: bool,
    policy_approved: bool = False,
) -> Decision:
    """Validate a complete trusted ref snapshot; never authorize a mutable write.

    `checkpoint_refs` contains ONLY normalized `weekly-YYYY-MM-DD` keys,
    filtered from a fully paginated authenticated GitHub tags listing.
    `refs_complete` attests to pagination BEFORE filtering; never pass an
    incomplete page or the raw unfiltered listing. `current_is_ancestor`
    must come from GitHub's authenticated compare API. None is verified here.
    Even when eligible, changing a pointer stays BLOCKED until a genuinely
    atomic expected-old-SHA server operation is available and owner-approved.
    """
    if policy_approved is not True:
        return Decision("BLOCKED", "#1283 pointer policy not approved")
    if not isinstance(proof, Decision):
        return Decision("BLOCKED", "invalid Weekly proof")
    sha, name = proof.sha, proof.planned_ref
    if (
        proof.state != "PASS"
        or not isinstance(sha, str)
        or SHA.fullmatch(sha) is None
        or not isinstance(name, str)
        or _weekly_date(name) is None
        or not isinstance(proof.manifest_digest, str)
        or len(proof.manifest_digest) != 64
        or any(c not in "0123456789abcdef" for c in proof.manifest_digest)
    ):
        return Decision("BLOCKED", "candidate has no complete Weekly proof", sha)
    if refs_complete is not True or not isinstance(checkpoint_refs, Mapping):
        return Decision("BLOCKED", "incomplete trusted checkpoint ref listing", sha)
    if not checkpoint_refs:
        return Decision("BLOCKED", "no immutable Weekly checkpoint tags", sha)
    dated: dict[str, date] = {}
    for ref, value in checkpoint_refs.items():
        if not isinstance(ref, str) or (day := _weekly_date(ref)) is None:
            return Decision("BLOCKED", "invalid checkpoint tag in listing", sha)
        if not isinstance(value, str) or SHA.fullmatch(value) is None:
            return Decision("BLOCKED", "invalid checkpoint SHA in listing", sha)
        dated[ref] = day
    if checkpoint_refs.get(name) != sha:
        return Decision("BLOCKED", "candidate checkpoint tag absent or conflicted", sha)
    if dated[name] != max(dated.values()):
        return Decision("BLOCKED", "candidate is older than a recorded checkpoint", sha)
    if current_pointer_sha is not None and (
        not isinstance(current_pointer_sha, str) or SHA.fullmatch(current_pointer_sha) is None
    ):
        return Decision("BLOCKED", "invalid current pointer SHA", sha)
    if current_pointer_sha == sha:
        return Decision("PASS", "already points to newest proved Weekly SHA; no write", sha, name)
    if current_pointer_sha is not None:
        previous_dates = [
            day for ref, day in dated.items() if checkpoint_refs[ref] == current_pointer_sha
        ]
        if not previous_dates:
            return Decision("BLOCKED", "current pointer has no immutable checkpoint", sha)
        if max(previous_dates) >= dated[name]:
            return Decision("BLOCKED", "pointer date would not advance", sha)
        if current_is_ancestor is not True:
            return Decision("BLOCKED", "candidate ancestry unproved or diverged", sha)
    elif current_is_ancestor is not None:
        return Decision("BLOCKED", "unexpected ancestry for absent pointer", sha)
    return Decision(
        "BLOCKED",
        CAS_REQUIRED_REASON,
        sha,
        name,
    )
