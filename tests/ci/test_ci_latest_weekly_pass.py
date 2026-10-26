"""Cross-module #1284 D11 tag namespace and pointer refusal tests (offline)."""

from __future__ import annotations

import socket
import unittest
from unittest.mock import patch

from scripts.ci_cadence import Decision, nightly, weekly
from scripts.ci_cadence_pointer import plan_latest_weekly_pass
from scripts.ci_cadence_refs import create_weekly_checkpoint

A = "a" * 40
B = "b" * 40
NAME = "weekly-2026-10-27"
PROOF = Decision("PASS", "verified synthetic receipt", B, NAME, "f" * 64)


class CrossModuleCadenceTests(unittest.TestCase):
    def test_weekly_decision_uses_approved_tag_format(self) -> None:
        night = nightly(
            {
                "sha": B,
                "verified": True,
                "run_id": 1,
                "attempt": 1,
                "completed_at": "2026-10-27T00:00:00Z",
                "source_branch": "main",
                "main_ancestor": True,
                "steps": {"check": "success", "soak": "success", "live": "success"},
            },
            sha=B,
        )
        result = weekly(
            {
                "sha": B,
                "verified": True,
                "run_id": 2,
                "attempt": 1,
                "completed_at": "2026-10-27T15:00:00Z",
                "nightly_run_id": 1,
                "verified_nightly_run_id": 1,
                "artifact_sha256": "f" * 64,
                "manifest_sha256": "f" * 64,
                "steps": {"scenarios": "success", "soak": "success", "live": "success"},
            },
            sha=B,
            night=night,
            checkpoint_date="2026-10-27",
        )
        assert result.state == "PASS"
        assert result.planned_ref == NAME

    def test_read_only_pointer_never_grants_mutation(self) -> None:
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network")):
            planned = plan_latest_weekly_pass(
                proof=PROOF,
                checkpoint_refs={"weekly-2026-10-20": A, NAME: B},
                current_pointer_sha=A,
                current_is_ancestor=True,
                refs_complete=True,
                policy_approved=True,
            )
        assert planned.state == "BLOCKED"
        assert "atomic pointer CAS" in planned.reason

    def test_legacy_slash_tag_is_invalid_even_when_proof_is_green(self) -> None:
        rejected = plan_latest_weekly_pass(
            proof=Decision("PASS", "legacy", B, "weekly/2026-10-27", "f" * 64),
            checkpoint_refs={"weekly/2026-10-27": B},
            current_pointer_sha=None,
            current_is_ancestor=None,
            refs_complete=True,
            policy_approved=True,
        )
        assert rejected.state == "BLOCKED"
        assert "candidate has no complete Weekly proof" in rejected.reason

    def test_checkpoint_without_approval_never_contacts_server(self) -> None:
        class NoNetwork:
            def call(self, *args: object, **kwargs: object) -> object:
                raise AssertionError("unexpected API call")

        result = create_weekly_checkpoint(NoNetwork(), name=NAME, desired_sha=B, proof=PROOF)
        assert result.state == "BLOCKED"


if __name__ == "__main__":
    unittest.main()
