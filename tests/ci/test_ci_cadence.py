"""Strict zero-network tests for the report-only #1284 cadence foundation."""

from __future__ import annotations

import socket
import unittest
from typing import Any
from unittest.mock import patch

from scripts.ci_cadence import (
    Decision,
    freeze_candidate,
    immutable_ref,
    newest_nightly,
    nightly,
    release_evidence,
    weekly,
)


A = "a" * 40
B = "b" * 40
D = "d" * 64
E = "e" * 64
TIME = "2026-10-24T08:00:00+00:00"


def night(**changes: Any) -> dict[str, Any]:
    receipt: dict[str, Any] = {
        "sha": A,
        "verified": True,
        "run_id": 8,
        "attempt": 1,
        "completed_at": TIME,
        "source_branch": "main",
        "main_ancestor": True,
        "steps": {"check": "success", "soak": "success", "live": "success"},
    }
    receipt.update(changes)
    return receipt


def week(**changes: Any) -> dict[str, Any]:
    receipt: dict[str, Any] = {
        "sha": A,
        "verified": True,
        "run_id": 20,
        "attempt": 1,
        "completed_at": TIME,
        "nightly_run_id": 8,
        "verified_nightly_run_id": 8,
        "artifact_sha256": D,
        "manifest_sha256": E,
        "steps": {"scenarios": "success", "soak": "success", "live": "success"},
    }
    receipt.update(changes)
    return receipt


def pins() -> dict[str, str]:
    return {
        field: D
        for field in ("fixtures", "scenarios", "dependencies", "backend", "model", "judge")
    }


def frozen(**changes: Any) -> Decision:
    args: dict[str, Any] = {
        "sha": A,
        "night": nightly(night(), sha=A),
        "manifest": pins(),
        "cutoff_at": "2026-10-24T09:00:00Z",
        "nightly_completed_at": TIME,
        "existing_sha": None,
        "policy_approved": True,
    }
    args.update(changes)
    return freeze_candidate(**args)


def row(**changes: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": "windows-url",
        "sha": A,
        "manifest_sha256": frozen().manifest_digest,
        "artifact_sha256": D,
        "verified": True,
        "result": "PASS",
        "native_gui_required": True,
        "real_desktop": True,
    }
    result.update(changes)
    return result


def signoff(**changes: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "verified": True,
        "sha": A,
        "manifest_sha256": frozen().manifest_digest,
        "result": "PASS",
    }
    result.update(changes)
    return result


class NightlyTests(unittest.TestCase):
    def test_green_nightly(self) -> None:
        self.assertEqual(nightly(night(), sha=A).state, "PASS")

    def test_wrong_sha_is_stale(self) -> None:
        self.assertEqual(nightly(night(), sha=B).state, "STALE")

    def test_missing_provenance_blocked(self) -> None:
        self.assertEqual(nightly(night(verified=False), sha=A).state, "BLOCKED")

    def test_not_main_blocked(self) -> None:
        self.assertEqual(nightly(night(source_branch="feature"), sha=A).state, "BLOCKED")

    def test_missing_or_skipped_soak_blocked(self) -> None:
        missing = night(steps={"check": "success", "live": "success"})
        skipped = night(steps={"check": "success", "soak": "skipped", "live": "success"})
        self.assertEqual(nightly(missing, sha=A).state, "BLOCKED")
        self.assertEqual(nightly(skipped, sha=A).state, "BLOCKED")

    def test_failure_does_not_turn_green(self) -> None:
        failed = night(steps={"check": "success", "soak": "failure", "live": "success"})
        self.assertEqual(nightly(failed, sha=A).state, "FAIL")

    def test_bad_run_identity_and_timezone(self) -> None:
        self.assertEqual(nightly(night(attempt=0), sha=A).state, "BLOCKED")
        wrong_zone = night(completed_at="2026-10-24T08:00:00+08:00")
        self.assertEqual(nightly(wrong_zone, sha=A).state, "BLOCKED")

    def test_failed_later_retry_wins(self) -> None:
        retry = night(attempt=2, steps={"check": "success", "soak": "failure", "live": "success"})
        self.assertEqual(newest_nightly([night(), retry], sha=A).state, "FAIL")

    def test_conflicting_same_attempt_blocked(self) -> None:
        receipts = [night(), night(source_branch="other")]
        self.assertEqual(newest_nightly(receipts, sha=A).state, "BLOCKED")

    def test_no_run_is_blocked(self) -> None:
        self.assertEqual(newest_nightly([], sha=A).state, "BLOCKED")


class WeeklyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.green = nightly(night(), sha=A)

    def assess(
        self, receipt: dict[str, Any] | None = None,
        night_decision: Decision | None = None,
    ) -> Decision:
        return weekly(
            receipt or week(), sha=A, night=night_decision or self.green,
            checkpoint_date="2026-10-24",
        )

    def test_weekly_proposes_immutable_reference(self) -> None:
        result = self.assess()
        self.assertEqual((result.state, result.planned_ref), ("PASS", "weekly/2026-10-24"))

    def test_wrong_nightly_cannot_upgrade(self) -> None:
        self.assertEqual(self.assess(night_decision=Decision("PASS", "other", B)).state, "BLOCKED")

    def test_missing_manifest_or_artifact(self) -> None:
        self.assertEqual(self.assess(week(manifest_sha256=None)).state, "BLOCKED")
        self.assertEqual(self.assess(week(artifact_sha256="bad")).state, "BLOCKED")

    def test_source_nightly_identity(self) -> None:
        self.assertEqual(self.assess(week(verified_nightly_run_id=9)).state, "BLOCKED")

    def test_scenario_not_run(self) -> None:
        skipped = week(steps={"scenarios": "skipped", "soak": "success", "live": "success"})
        self.assertEqual(self.assess(skipped).state, "BLOCKED")

    def test_bad_calendar_date(self) -> None:
        result = weekly(week(), sha=A, night=self.green, checkpoint_date="2026-02-30")
        self.assertEqual(result.state, "BLOCKED")

    def test_ref_conflict_and_idempotency(self) -> None:
        proof = self.assess()
        for existing, expected in ((None, "PASS"), (A, "PASS"), (B, "BLOCKED")):
            with self.subTest(existing=existing):
                result = immutable_ref(
                    name="weekly/2026-10-24", desired_sha=A, current_sha=existing, proof=proof
                )
                self.assertEqual(result.state, expected)

    def test_ref_proof_cannot_swap_target(self) -> None:
        result = immutable_ref(
            name="weekly/2026-10-25", desired_sha=A, current_sha=None, proof=self.assess()
        )
        self.assertEqual(result.state, "BLOCKED")


class CandidateTests(unittest.TestCase):
    def test_freeze_is_report_only(self) -> None:
        result = frozen()
        self.assertEqual((result.state, result.planned_ref), ("PASS", "biweekly/candidate"))
        self.assertEqual(len(result.manifest_digest or ""), 64)

    def test_policy_unapproved_blocks(self) -> None:
        self.assertEqual(frozen(policy_approved=False).state, "BLOCKED")

    def test_cutoff_rejects_late_nightly(self) -> None:
        self.assertEqual(frozen(nightly_completed_at="2026-10-24T10:00:00Z").state, "STALE")

    def test_newer_main_cannot_repoint_frozen_candidate(self) -> None:
        self.assertEqual(frozen(existing_sha=B).state, "BLOCKED")

    def test_input_pin_required(self) -> None:
        self.assertEqual(frozen(manifest={"fixtures": D}).state, "BLOCKED")

    def test_manifest_digest_changes_on_revision(self) -> None:
        alternative = pins()
        alternative["fixtures"] = E
        self.assertNotEqual(frozen().manifest_digest, frozen(manifest=alternative).manifest_digest)

    def test_freeze_deterministic(self) -> None:
        self.assertEqual(frozen(), frozen(existing_sha=A))


class ReleaseTests(unittest.TestCase):
    def assess(
        self, *, frozen_decision: Decision | None = None, parent: str = A,
        manifest: str | None = None, rows: list[dict[str, Any]] | None = None,
        manual: dict[str, Any] | None = None, approved: bool = True,
    ) -> Decision:
        proof = frozen_decision or frozen()
        return release_evidence(
            frozen=proof, release_parent_sha=parent,
            manifest_digest=manifest if manifest is not None else (proof.manifest_digest or ""),
            required_rows=rows if rows is not None else [row()],
            manual_signoff=manual if manual is not None else signoff(),
            policy_approved=approved,
        )

    def test_full_synthetic_evidence(self) -> None:
        self.assertEqual(self.assess().state, "PASS")

    def test_unapproved_release_stays_blocked(self) -> None:
        self.assertEqual(self.assess(approved=False).state, "BLOCKED")

    def test_release_parent_sha_mismatch(self) -> None:
        self.assertEqual(self.assess(parent=B).state, "STALE")

    def test_stale_input_digest(self) -> None:
        self.assertEqual(self.assess(manifest=E).state, "STALE")

    def test_required_rows_must_exist_and_be_unique(self) -> None:
        self.assertEqual(self.assess(rows=[]).state, "BLOCKED")
        self.assertEqual(self.assess(rows=[row(), row()]).state, "BLOCKED")

    def test_missing_real_desktop(self) -> None:
        self.assertEqual(self.assess(rows=[row(real_desktop=False)]).state, "BLOCKED")

    def test_row_wrong_sha_or_not_executed(self) -> None:
        self.assertEqual(self.assess(rows=[row(sha=B)]).state, "STALE")
        self.assertEqual(self.assess(rows=[row(result="NOT_RUN")]).state, "BLOCKED")

    def test_failed_row_never_passes(self) -> None:
        self.assertEqual(self.assess(rows=[row(result="FAIL")]).state, "FAIL")

    def test_manual_missing_or_stale(self) -> None:
        self.assertEqual(self.assess(manual={}).state, "BLOCKED")
        self.assertEqual(self.assess(manual=signoff(sha=B)).state, "STALE")

    def test_manual_failure_overrides(self) -> None:
        self.assertEqual(self.assess(manual=signoff(result="FAIL")).state, "FAIL")

    def test_no_network_even_under_full_run(self) -> None:
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network touched")):
            self.assertEqual(self.assess().state, "PASS")
            self.assertEqual(frozen().state, "PASS")
            result = weekly(
                week(), sha=A, night=nightly(night(), sha=A), checkpoint_date="2026-10-24"
            )
            self.assertEqual(result.state, "PASS")


if __name__ == "__main__":
    unittest.main()
