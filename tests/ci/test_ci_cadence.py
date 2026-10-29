"""Strict zero-network tests for the report-only #1284 cadence foundation."""

from __future__ import annotations

import hashlib
import socket
import unittest
from types import MappingProxyType
from typing import Any, cast
from unittest.mock import patch

from scripts.ci_cadence import (
    Decision,
    candidate_manifest,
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
MALFORMED_APPROVALS: tuple[object, ...] = (False, None, 0, 1, "false", [], {})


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
        for field in (
            "fixtures",
            "scenarios",
            "dependencies",
            "backend",
            "model",
            "judge",
            "test_spec_revision",
        )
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
        assert nightly(night(), sha=A).state == "PASS"

    def test_malformed_receipts_and_unhashable_steps_are_blocked(self) -> None:
        """Corrupt JSON shapes must not crash or suppress a newer failed Nightly."""
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network")):
            invalid_receipts: tuple[object, ...] = (None, [], "receipt", 42)
            for bad in invalid_receipts:
                with self.subTest(receipt=bad):
                    assert nightly(cast(Any, bad), sha=A).state == "BLOCKED"
                    assert newest_nightly(cast(Any, [bad, night()]), sha=A).state == "BLOCKED"
            for bad in (None, 42, "not-a-list"):
                with self.subTest(receipts=bad):
                    assert newest_nightly(cast(Any, bad), sha=A).state == "BLOCKED"
            for bad_sha in (None, "", True, "short"):
                with self.subTest(sha=bad_sha):
                    corrupted: dict[str, Any] = {"sha": bad_sha}
                    # A malformed Mapping cannot be ignored to reveal an old PASS.
                    assert newest_nightly([corrupted, night()], sha=A).state == "BLOCKED"
            bad_steps = night(steps={"check": [], "soak": "success", "live": "success"})
            assert nightly(bad_steps, sha=A).state == "BLOCKED"

    def test_wrong_sha_is_stale(self) -> None:
        assert nightly(night(), sha=B).state == "STALE"

    def test_missing_provenance_blocked(self) -> None:
        assert nightly(night(verified=False), sha=A).state == "BLOCKED"

    def test_not_main_blocked(self) -> None:
        assert nightly(night(source_branch="feature"), sha=A).state == "BLOCKED"

    def test_missing_or_skipped_soak_blocked(self) -> None:
        missing = night(steps={"check": "success", "live": "success"})
        skipped = night(steps={"check": "success", "soak": "skipped", "live": "success"})
        assert nightly(missing, sha=A).state == "BLOCKED"
        assert nightly(skipped, sha=A).state == "BLOCKED"

    def test_failure_does_not_turn_green(self) -> None:
        failed = night(steps={"check": "success", "soak": "failure", "live": "success"})
        assert nightly(failed, sha=A).state == "FAIL"

    def test_bad_run_identity_and_timezone(self) -> None:
        assert nightly(night(attempt=0), sha=A).state == "BLOCKED"
        wrong_zone = night(completed_at="2026-10-24T08:00:00+08:00")
        assert nightly(wrong_zone, sha=A).state == "BLOCKED"

    def test_boolean_run_identity_is_not_an_integer(self) -> None:
        for field in ("run_id", "attempt"):
            for value in (True, False):
                with self.subTest(field=field, value=value):
                    receipt = night(**{field: value})
                    assert nightly(receipt, sha=A).state == "BLOCKED"
                    assert newest_nightly([receipt], sha=A).state == "BLOCKED"

    def test_failed_later_retry_wins(self) -> None:
        retry = night(attempt=2, steps={"check": "success", "soak": "failure", "live": "success"})
        assert newest_nightly([night(), retry], sha=A).state == "FAIL"

    def test_conflicting_same_attempt_blocked(self) -> None:
        receipts = [night(), night(source_branch="other")]
        assert newest_nightly(receipts, sha=A).state == "BLOCKED"

    def test_no_run_is_blocked(self) -> None:
        assert newest_nightly([], sha=A).state == "BLOCKED"


class WeeklyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.green = nightly(night(), sha=A)

    def assess(
        self,
        receipt: dict[str, Any] | None = None,
        night_decision: Decision | None = None,
    ) -> Decision:
        return weekly(
            receipt or week(),
            sha=A,
            night=night_decision or self.green,
            checkpoint_date="2026-10-24",
        )

    def test_malformed_weekly_decisions_block(self) -> None:
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network")):
            missing_night = weekly(week(), sha=A, night=cast(Any, {}), checkpoint_date="2026-10-24")
            assert missing_night.state == "BLOCKED"
            bad_receipt = weekly(
                cast(Any, []), sha=A, night=self.green, checkpoint_date="2026-10-24"
            )
            assert bad_receipt.state == "BLOCKED"
            bad_ref = immutable_ref(
                name="weekly-2026-10-24",
                desired_sha=A,
                current_sha=None,
                proof=cast(Any, {}),
            )
            assert bad_ref.state == "BLOCKED"

    def test_weekly_proposes_immutable_reference(self) -> None:
        result = self.assess()
        assert (result.state, result.planned_ref) == ("PASS", "weekly-2026-10-24")

    def test_wrong_nightly_cannot_upgrade(self) -> None:
        assert self.assess(night_decision=Decision("PASS", "other", B)).state == "BLOCKED"

    def test_missing_manifest_or_artifact(self) -> None:
        assert self.assess(week(manifest_sha256=None)).state == "BLOCKED"
        assert self.assess(week(artifact_sha256="bad")).state == "BLOCKED"

    def test_source_nightly_identity(self) -> None:
        assert self.assess(week(verified_nightly_run_id=9)).state == "BLOCKED"

    def test_boolean_nightly_ids_are_not_provenance(self) -> None:
        for field in ("nightly_run_id", "verified_nightly_run_id"):
            with self.subTest(field=field):
                assert self.assess(week(**{field: True})).state == "BLOCKED"
        both_booleans = week(nightly_run_id=True, verified_nightly_run_id=True)
        assert self.assess(both_booleans).state == "BLOCKED"

    def test_scenario_not_run(self) -> None:
        skipped = week(steps={"scenarios": "skipped", "soak": "success", "live": "success"})
        assert self.assess(skipped).state == "BLOCKED"

    def test_bad_calendar_date(self) -> None:
        result = weekly(week(), sha=A, night=self.green, checkpoint_date="2026-02-30")
        assert result.state == "BLOCKED"

    def test_ref_conflict_and_idempotency(self) -> None:
        proof = self.assess()
        for existing, expected in ((None, "PASS"), (A, "PASS"), (B, "BLOCKED")):
            with self.subTest(existing=existing):
                result = immutable_ref(
                    name="weekly-2026-10-24", desired_sha=A, current_sha=existing, proof=proof
                )
                assert result.state == expected

    def test_ref_proof_cannot_swap_target(self) -> None:
        result = immutable_ref(
            name="weekly-2026-10-25", desired_sha=A, current_sha=None, proof=self.assess()
        )
        assert result.state == "BLOCKED"


class CandidateTests(unittest.TestCase):
    def test_malformed_freeze_inputs_block_without_exception(self) -> None:
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network")):
            invalid_pins: tuple[object, ...] = (None, [], "invalid", 123)
            for bad in invalid_pins:
                with self.subTest(bad=bad):
                    assert frozen(manifest=cast(Any, bad)).state == "BLOCKED"
                    assert frozen(night=cast(Any, bad)).state == "BLOCKED"

    def test_freeze_is_report_only(self) -> None:
        result = frozen()
        assert (result.state, result.planned_ref) == ("PASS", "biweekly/candidate")
        assert len(result.manifest_digest or "") == 64

    def test_policy_unapproved_blocks(self) -> None:
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network touched")):
            for value in MALFORMED_APPROVALS:
                with self.subTest(policy=value):
                    assert frozen(policy_approved=value).state == "BLOCKED"

    def test_cutoff_rejects_late_nightly(self) -> None:
        assert frozen(nightly_completed_at="2026-10-24T10:00:00Z").state == "STALE"

    def test_newer_main_cannot_repoint_frozen_candidate(self) -> None:
        assert frozen(existing_sha=B).state == "BLOCKED"

    def test_input_pin_required(self) -> None:
        assert frozen(manifest={"fixtures": D}).state == "BLOCKED"

    def test_test_specification_revision_is_a_required_pin(self) -> None:
        # #1284 requires the test specification revision in the frozen candidate.
        without_spec = pins()
        without_spec.pop("test_spec_revision")
        assert frozen(manifest=without_spec).state == "BLOCKED"
        assert frozen().state == "PASS"

    def test_recorded_manifest_is_the_digest_source(self) -> None:
        result = frozen()
        text = candidate_manifest(sha=A, cutoff_at="2026-10-24T09:00:00Z", pins=pins())
        assert text is not None
        assert hashlib.sha256(text.encode()).hexdigest() == result.manifest_digest

    def test_valid_non_dict_mapping_can_be_canonically_frozen(self) -> None:
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network")):
            expected = frozen()
            wrapped = MappingProxyType(pins())
            actual = frozen(manifest=wrapped)
        assert actual.state == "PASS"
        assert actual.manifest_digest == expected.manifest_digest

    def test_manifest_digest_changes_on_revision(self) -> None:
        alternative = pins()
        alternative["fixtures"] = E
        assert frozen().manifest_digest != frozen(manifest=alternative).manifest_digest

    def test_freeze_deterministic(self) -> None:
        first = frozen()
        assert first == frozen(existing_sha=A, existing_manifest_digest=first.manifest_digest)

    def test_same_sha_without_authenticated_old_pins_is_blocked(self) -> None:
        assert frozen(existing_sha=A).state == "BLOCKED"
        assert frozen(existing_manifest_digest=D).state == "BLOCKED"

    def test_same_sha_changed_pins_or_cutoff_cannot_rewrite_candidate(self) -> None:
        first = frozen()
        altered = pins()
        altered["backend"] = E
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network touched")):
            assert (
                frozen(
                    existing_sha=A,
                    existing_manifest_digest=first.manifest_digest,
                    manifest=altered,
                ).state
                == "BLOCKED"
            )
            assert (
                frozen(
                    existing_sha=A,
                    existing_manifest_digest=first.manifest_digest,
                    cutoff_at="2026-10-24T08:59:00Z",
                ).state
                == "BLOCKED"
            )
            assert frozen(existing_sha=A, existing_manifest_digest=first.manifest_digest) == first

    def test_equivalent_utc_cutoff_spelling_has_one_manifest_digest(self) -> None:
        for cutoff in ("2026-10-24T09:00:00+00:00", "2026-10-24T09:00:00.000Z"):
            with self.subTest(cutoff=cutoff):
                assert frozen().manifest_digest == frozen(cutoff_at=cutoff).manifest_digest


class ReleaseTests(unittest.TestCase):
    def assess(
        self,
        *,
        frozen_decision: Decision | None = None,
        parent: str = A,
        manifest: str | None = None,
        rows: list[dict[str, Any]] | None = None,
        manual: dict[str, Any] | None = None,
        approved: bool = True,
    ) -> Decision:
        proof = frozen_decision or frozen()
        return release_evidence(
            frozen=proof,
            release_parent_sha=parent,
            manifest_digest=manifest if manifest is not None else (proof.manifest_digest or ""),
            required_rows=rows if rows is not None else [row()],
            manual_signoff=manual if manual is not None else signoff(),
            policy_approved=approved,
        )

    def test_malformed_release_proofs_and_rows_block(self) -> None:
        proof = frozen()
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network")):
            invalid_release: tuple[object, ...] = (None, {}, "bad", 123)
            for bad in invalid_release:
                with self.subTest(bad=bad):
                    bad_freeze = release_evidence(
                        frozen=cast(Any, bad),
                        release_parent_sha=A,
                        manifest_digest=proof.manifest_digest or "",
                        required_rows=[row()],
                        manual_signoff=signoff(),
                        policy_approved=True,
                    )
                    bad_rows = release_evidence(
                        frozen=proof,
                        release_parent_sha=A,
                        manifest_digest=proof.manifest_digest or "",
                        required_rows=cast(Any, bad),
                        manual_signoff=signoff(),
                        policy_approved=True,
                    )
                    assert bad_freeze.state == "BLOCKED"
                    assert bad_rows.state == "BLOCKED"

    def test_full_synthetic_evidence(self) -> None:
        assert self.assess().state == "PASS"

    def test_unapproved_release_stays_blocked(self) -> None:
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network touched")):
            for value in MALFORMED_APPROVALS:
                with self.subTest(policy=value):
                    # Deliberately feed malformed external approval values.
                    assert self.assess(approved=cast(bool, value)).state == "BLOCKED"

    def test_weekly_proof_is_not_a_frozen_candidate(self) -> None:
        nightly_proof = nightly(night(), sha=A)
        weekly_proof = weekly(week(), sha=A, night=nightly_proof, checkpoint_date="2026-10-24")
        assert weekly_proof.state == "PASS"
        assert self.assess(frozen_decision=weekly_proof).state == "BLOCKED"

    def test_missing_frozen_manifest_digest_is_blocked(self) -> None:
        proof = frozen()
        assert (
            self.assess(
                frozen_decision=Decision(
                    "PASS", proof.reason, A, "biweekly/candidate", "not-a-digest"
                )
            ).state
            == "BLOCKED"
        )

    def test_release_parent_sha_mismatch(self) -> None:
        assert self.assess(parent=B).state == "STALE"

    def test_stale_input_digest(self) -> None:
        assert self.assess(manifest=E).state == "STALE"

    def test_required_rows_must_exist_and_be_unique(self) -> None:
        assert self.assess(rows=[]).state == "BLOCKED"
        assert self.assess(rows=[row(), row()]).state == "BLOCKED"

    def test_missing_or_malformed_matrix_artifact_digest_is_blocked(self) -> None:
        for value in (None, "", "abc", 0, False, "a" * 63):
            with self.subTest(artifact_sha256=value):
                assert self.assess(rows=[row(artifact_sha256=value)]).state == "BLOCKED"

    def test_missing_real_desktop(self) -> None:
        assert self.assess(rows=[row(real_desktop=False)]).state == "BLOCKED"

    def test_missing_or_non_boolean_native_gui_requirement(self) -> None:
        for value in (None, 0, 1, "false", "true"):
            with self.subTest(value=value):
                assert self.assess(rows=[row(native_gui_required=value)]).state == "BLOCKED"
        missing = row()
        del missing["native_gui_required"]
        assert self.assess(rows=[missing]).state == "BLOCKED"
        optional_headless = row(native_gui_required=False, real_desktop=False)
        assert self.assess(rows=[optional_headless]).state == "PASS"

    def test_malformed_matrix_or_signoff_blocks_instead_of_raising(self) -> None:
        invalids: list[Any] = [None, "row", [], 1]
        for invalid in invalids:
            with self.subTest(invalid=invalid):
                assert self.assess(rows=[invalid]).state == "BLOCKED"
                if invalid is None:
                    proof = frozen()
                    assert (
                        release_evidence(
                            frozen=proof,
                            release_parent_sha=A,
                            manifest_digest=proof.manifest_digest or "",
                            required_rows=[row()],
                            manual_signoff=None,
                            policy_approved=True,
                        ).state
                        == "BLOCKED"
                    )
                else:
                    assert self.assess(manual=invalid).state == "BLOCKED"

    def test_row_wrong_sha_or_not_executed(self) -> None:
        assert self.assess(rows=[row(sha=B)]).state == "STALE"
        assert self.assess(rows=[row(result="NOT_RUN")]).state == "BLOCKED"

    def test_failed_row_never_passes(self) -> None:
        assert self.assess(rows=[row(result="FAIL")]).state == "FAIL"

    def test_manual_missing_or_stale(self) -> None:
        assert self.assess(manual={}).state == "BLOCKED"
        assert self.assess(manual=signoff(sha=B)).state == "STALE"

    def test_manual_failure_overrides(self) -> None:
        assert self.assess(manual=signoff(result="FAIL")).state == "FAIL"

    def test_no_network_even_under_full_run(self) -> None:
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network touched")):
            assert self.assess().state == "PASS"
            assert frozen().state == "PASS"
            result = weekly(
                week(), sha=A, night=nightly(night(), sha=A), checkpoint_date="2026-10-24"
            )
            assert result.state == "PASS"


if __name__ == "__main__":
    unittest.main()
