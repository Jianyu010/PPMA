"""Disconnected, one-shot GraphQL compare-and-swap for #1284's Weekly alias.

GitHub GraphQL updateRefs has a server-atomic beforeOid precondition, unlike
REST PATCH /git/refs. The adapter deliberately has no token, HTTP client,
workflow caller or automatic retry. A production caller must authenticate
all Weekly artifacts, the complete ref namespace, ancestry and the exact
pointer both before and after using it. A pointer PASS is never a release PASS.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from contextlib import suppress
from http.client import HTTPException
from typing import Any

from scripts.ci_cadence import SHA, Decision
from scripts.ci_cadence_pointer import CAS_REQUIRED_REASON, plan_latest_weekly_pass

ZERO = "0" * 40
POINTER = "refs/tags/latest-weekly-pass"


class TransportError(Exception):
    """Explicit transport failure/ambiguous response, never a programming error."""


_NODE = re.compile(r"[A-Za-z0-9_+/=-]{8,256}\Z")
_MUTATION = "mutation($input:UpdateRefsInput!){updateRefs(input:$input){clientMutationId}}"


def cas_request(
    *, repository_node_id: str, before_sha: str | None, after_sha: str
) -> dict[str, Any]:
    """Build exactly one atomic update; absent ref uses GitHub's zero-OID CAS."""
    if not isinstance(repository_node_id, str) or _NODE.fullmatch(repository_node_id) is None:
        raise ValueError("invalid repository node id")
    if not isinstance(after_sha, str) or SHA.fullmatch(after_sha) is None:
        raise ValueError("invalid target SHA")
    if before_sha is not None and (
        not isinstance(before_sha, str) or SHA.fullmatch(before_sha) is None
    ):
        raise ValueError("invalid expected SHA")
    if before_sha == after_sha:
        raise ValueError("duplicate target is a no-write observation")
    return {
        "query": _MUTATION,
        "variables": {
            "input": {
                "repositoryId": repository_node_id,
                "refUpdates": [
                    {
                        "name": POINTER,
                        "beforeOid": before_sha if before_sha is not None else ZERO,
                        "afterOid": after_sha,
                        "force": False,
                    }
                ],
            }
        },
    }


def attempt_cas(
    *,
    post_graphql: Callable[[Mapping[str, Any]], Any],
    read_pointer: Callable[[], tuple[str, str | None]],
    read_checkpoints: Callable[[], tuple[str, Mapping[str, str], bool]],
    repository_node_id: str,
    proof: Decision,
    checkpoint_refs: Mapping[str, str],
    current_pointer_sha: str | None,
    current_is_ancestor: bool | None,
    refs_complete: bool,
    policy_approved: bool = False,
) -> Decision:
    """Attempt at most one CAS, then re-read; never retry an ambiguous reply.

    The planner is the independent monotonic precondition. Its default
    mutation decision stays BLOCKED for callers without this atomic adapter.
    Read callbacks must return the authenticated repository node ID with every
    pointer/namespace observation. No REST PATCH, write on an unproved run or
    ref rollback is possible here. Only declared transport errors are masked;
    callback contract/programming errors propagate instead of becoming BLOCKED.
    """
    decision = plan_latest_weekly_pass(
        proof=proof,
        checkpoint_refs=checkpoint_refs,
        current_pointer_sha=current_pointer_sha,
        current_is_ancestor=current_is_ancestor,
        refs_complete=refs_complete,
        policy_approved=policy_approved,
    )
    if decision.state != "PASS" and decision.reason != CAS_REQUIRED_REASON:
        return decision
    if not isinstance(decision.sha, str) or SHA.fullmatch(decision.sha) is None:
        return Decision("BLOCKED", "planner returned invalid CAS target")
    if not isinstance(repository_node_id, str) or _NODE.fullmatch(repository_node_id) is None:
        return Decision("BLOCKED", "invalid repository identity", decision.sha)

    def confirm() -> Decision:
        # Both no-write retries and ambiguous writes need fresh observations.
        try:
            pointer_repo, observed = read_pointer()
            refs_repo, refs_after, complete_after = read_checkpoints()
            # A competing CAS writer can advance the pointer between these
            # reads. Re-read once; never claim a stale alias as confirmed.
            final_repo, final_observed = read_pointer()
            # A newer checkpoint can appear between the pointer samples.
            # Bracket confirmation with a second full namespace observation.
            final_refs_repo, final_refs, final_complete = read_checkpoints()
        except (OSError, HTTPException, TransportError):
            return Decision("BLOCKED", "post-CAS transport evidence unavailable", decision.sha)
        if (
            pointer_repo != repository_node_id
            or refs_repo != repository_node_id
            or final_repo != repository_node_id
            or final_refs_repo != repository_node_id
        ):
            return Decision("BLOCKED", "post-CAS repository identity mismatch", decision.sha)
        if final_observed != observed:
            return Decision("BLOCKED", "pointer changed during post-CAS confirmation", decision.sha)
        if final_refs != refs_after or final_complete != complete_after:
            return Decision(
                "BLOCKED", "checkpoint namespace changed during post-CAS confirmation", decision.sha
            )
        if observed != decision.sha:
            return Decision("BLOCKED", "pointer differs from planned SHA", decision.sha)
        verified = plan_latest_weekly_pass(
            proof=proof,
            checkpoint_refs=final_refs,
            current_pointer_sha=observed,
            current_is_ancestor=None,
            refs_complete=final_complete,
            policy_approved=policy_approved,
        )
        if verified.state != "PASS":
            return Decision(
                "BLOCKED", "newer checkpoint or incomplete post-CAS listing", decision.sha
            )
        return Decision(
            "PASS",
            "pointer and newest immutable checkpoint re-observed; no release authorization",
            decision.sha,
            decision.planned_ref,
        )

    if decision.state == "PASS":
        return confirm()  # Idempotent event: no write, but still re-read.
    # A write must be bound to the same authenticated repository as both reads.
    # Revalidate the caller snapshot before issuing any irreversible mutation.
    try:
        pointer_repo, pointer_before = read_pointer()
        refs_repo, refs_before, complete_before = read_checkpoints()
    except (OSError, HTTPException, TransportError):
        return Decision("BLOCKED", "pre-CAS transport evidence unavailable", decision.sha)
    if pointer_repo != repository_node_id or refs_repo != repository_node_id:
        return Decision("BLOCKED", "pre-CAS repository identity mismatch", decision.sha)
    if pointer_before != current_pointer_sha:
        return Decision("BLOCKED", "pointer changed since planning", decision.sha)
    if complete_before is not True or refs_before != checkpoint_refs:
        return Decision("BLOCKED", "checkpoint namespace changed since planning", decision.sha)
    try:
        payload = cas_request(
            repository_node_id=repository_node_id,
            before_sha=current_pointer_sha,
            after_sha=decision.sha,
        )
    except ValueError:
        return Decision("BLOCKED", "invalid atomic CAS request", decision.sha)
    # Caller supplies a trusted transport; ambiguous replies are never retried.
    with suppress(OSError, HTTPException, TransportError):
        post_graphql(payload)
    return confirm()
