"""Strict offline refusal and retry tests for Weekly pointer planning (#1284)."""

from __future__ import annotations

import socket
import unittest
from unittest.mock import patch

from scripts.ci_cadence import Decision
from scripts.ci_cadence_pointer import plan_latest_weekly_pass

A = "a" * 40
B = "b" * 40
C = "c" * 40
OLD = "weekly/2026-10-19"
NEW = "weekly/2026-10-26"
PROOF = Decision("PASS", "trusted full weekly", B, NEW, "f" * 64)


class PointerTests(unittest.TestCase):
    def plan(self, **overrides: object) -> Decision:
        params: dict[str, object] = {
            "proof": PROOF,
            "checkpoint_refs": {OLD: A, NEW: B},
            "current_pointer_sha": A,
            "current_is_ancestor": True,
            "refs_complete": True,
            "policy_approved": True,
        }
        params.update(overrides)
        return plan_latest_weekly_pass(**params)  # type: ignore[arg-type]  # negative inputs

    def test_no_owner_approval_never_grants_mutation(self) -> None:
        assert self.plan(policy_approved=False).state == "BLOCKED"

    def test_newer_proven_candidate_is_not_a_blind_patch_permission(self) -> None:
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network")):
            result = self.plan()
        assert result.state == "BLOCKED"
        assert "atomic pointer CAS" in result.reason

    def test_duplicate_retry_is_no_write_idempotent(self) -> None:
        assert self.plan(current_pointer_sha=B).state == "PASS"
        assert "no write" in self.plan(current_pointer_sha=B).reason

    def test_missing_pointer_is_still_not_mutation_permission(self) -> None:
        result = self.plan(current_pointer_sha=None, current_is_ancestor=None)
        assert result.state == "BLOCKED"
        assert "atomic pointer CAS" in result.reason

    def test_later_checkpoint_prevents_out_of_order_retry(self) -> None:
        refs = {OLD: A, NEW: B, "weekly/2026-11-02": C}
        assert self.plan(checkpoint_refs=refs).state == "BLOCKED"

    def test_forged_or_conflicted_tag_never_approves_pointer(self) -> None:
        for refs in ({OLD: A}, {OLD: A, NEW: C}):
            with self.subTest(refs=refs):
                assert self.plan(checkpoint_refs=refs).state == "BLOCKED"

    def test_unknown_current_pointer_or_nonancestor_rejected(self) -> None:
        assert self.plan(current_pointer_sha=C).state == "BLOCKED"
        assert self.plan(current_is_ancestor=False).state == "BLOCKED"
        assert self.plan(current_is_ancestor=None).state == "BLOCKED"

    def test_incomplete_pagination_or_invalid_refs_fail_closed(self) -> None:
        assert self.plan(refs_complete=False).state == "BLOCKED"
        assert self.plan(checkpoint_refs={OLD: A, "weekly/2026-02-30": B}).state == "BLOCKED"
        assert self.plan(checkpoint_refs={OLD: A, NEW: "short"}).state == "BLOCKED"
        refs = {OLD: A, NEW: B, "other/2026-10-26": B}
        assert self.plan(checkpoint_refs=refs).state == "BLOCKED"

    def test_older_pointer_or_ambiguous_current_date_rejected(self) -> None:
        old_proof = Decision("PASS", "old", A, OLD, "f" * 64)
        assert self.plan(proof=old_proof, current_pointer_sha=B).state == "BLOCKED"
        assert self.plan(checkpoint_refs={OLD: B, NEW: B}, current_pointer_sha=A).state == "BLOCKED"

    def test_input_must_be_pre_filtered_after_complete_pagination(self) -> None:
        # Raw GitHub refs also include nightly and the moving alias. The
        # caller must filter only after a complete authenticated listing.
        raw = {OLD: A, NEW: B, "ppma-v0.1.2": C, "latest-weekly-pass": A}
        assert self.plan(checkpoint_refs=raw).state == "BLOCKED"
        filtered = {OLD: A, NEW: B}
        assert self.plan(checkpoint_refs=filtered, current_pointer_sha=B).state == "PASS"

    def test_invalid_proof_object_is_blocked_without_throwing(self) -> None:
        invalid_proofs: tuple[object, ...] = (None, {}, "invalid")
        for proof in invalid_proofs:
            with self.subTest(proof=proof):
                assert self.plan(proof=proof).state == "BLOCKED"
                assert self.plan(proof=proof, policy_approved=False).state == "BLOCKED"

    def test_missing_or_malformed_proof_rejected(self) -> None:
        for proof in (
            Decision("BLOCKED", "no", B, NEW, "f" * 64),
            Decision("PASS", "no hash", B, NEW),
            Decision("PASS", "bad hash", B, NEW, "z" * 64),
            Decision("PASS", "bad ref", B, "weekly/2026-02-30", "f" * 64),
        ):
            with self.subTest(proof=proof):
                assert self.plan(proof=proof).state == "BLOCKED"


if __name__ == "__main__":
    unittest.main()
