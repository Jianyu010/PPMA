"""Execute both observer fallback scripts against the actual writer receipt schema.

No GitHub token, socket or live model call is needed. A successful writer must not
have its truthful receipt silently replaced by the emergency BLOCKED fallback.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[2]
A, B = "a" * 40, "b" * 40
DIGEST = "f" * 64


def fallback(
    lane: str,
    report: dict[str, Any],
    *,
    outcome: str,
    run_id: int = 91,
    attempt: int = 1,
    sha: str = A,
) -> dict[str, Any]:
    workflow = (ROOT / ".github" / "workflows" / lane).read_text(encoding="utf-8")
    script = textwrap.dedent(
        workflow.split("python3 -I - <<'PY'\n", 1)[1].split("\n          PY", 1)[0]
    )
    # The inline fallback is an offline, pure receipt validator.
    no_socket = (
        "import socket\n"
        "socket.socket.connect = lambda *args, **kwargs: "
        "(_ for _ in ()).throw(AssertionError('network forbidden'))\n"
    )
    candidate = lane == "biweekly-candidate.yml"
    directory = "biweekly-candidate-result" if candidate else "weekly-checkpoint-result"
    filename = "candidate.json" if candidate else "checkpoint.json"
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp, directory, filename)
        target.parent.mkdir(parents=True)
        target.write_text(json.dumps(report), encoding="utf-8")
        env = {
            **os.environ,
            "RUNNER_TEMP": tmp,
            "SOURCE_RUN_ID": str(run_id),
            "SOURCE_ATTEMPT": str(attempt),
            "SOURCE_SHA": sha,
            "VERIFY_OUTCOME": outcome,
        }
        subprocess.run(
            [sys.executable, "-I", "-c", no_socket + script],
            check=True,
            env=env,
            timeout=15,
        )
        return cast(dict[str, Any], json.loads(target.read_text(encoding="utf-8")))


def candidate_receipt(*, state: str = "PASS") -> dict[str, Any]:
    return {
        "schema_version": 1,
        "mode": "create-only biweekly candidate freeze; no release authorization",
        "source_run_id": 91,
        "source_attempt": 1,
        "source_sha": A,
        "candidate_sha": B,
        "release_friday": "2026-11-06",
        "candidate": {
            "state": state,
            "reason": "exact proof" if state == "PASS" else "post-write read unavailable",
            "ref": "biweekly-candidate-2026-11-03" if state == "PASS" else None,
        },
        "manifest_sha256": DIGEST if state == "PASS" else None,
        "created": True,
        "created_ambiguous": False,
        "ref_posts_attempted": 1,
        "ref_posts_acknowledged": 1,
        "ref_posts_rejected_4xx": 0,
        "ref_posts_rejected_422": 0,
        "attempted_candidate_ref": "biweekly-candidate-2026-11-03",
        "stable_release": "NOT_AUTHORIZED",
    }


def weekly_receipt(*, state: str = "PASS") -> dict[str, Any]:
    return {
        "schema_version": 1,
        "mode": "create-only Weekly rollback checkpoint; no release authorization",
        "source_run_id": 91,
        "source_attempt": 1,
        "source_sha": A,
        "proven_nightly_sha": B if state == "PASS" else None,
        "proven_nightly_attempt": 1 if state == "PASS" else None,
        "checkpoint": {
            "state": state,
            "reason": "authenticated full Weekly" if state == "PASS" else "no Weekly due",
            "ref": "weekly-2026-10-31" if state == "PASS" else None,
        },
        "proof_manifest_sha256": DIGEST if state == "PASS" else None,
        "environment_digest": DIGEST if state == "PASS" else None,
        # #2100: a PASS carries what its durable manifest is built from.
        "version": "0.0.42" if state == "PASS" else None,
        "backend": "openai-compat" if state == "PASS" else None,
        "model": "openai/gpt-5.1" if state == "PASS" else None,
        "judge": "none" if state == "PASS" else None,
        "artifact_sha256": (
            {"audit": DIGEST, "weekly": DIGEST, "weekly_fake": DIGEST} if state == "PASS" else {}
        ),
        "source_completed_at": "2026-10-31T09:00:00Z" if state == "PASS" else None,
        "created": state == "PASS",
        "biweekly_candidate": "NOT_AUTHORIZED",
        "stable_release": "NOT_AUTHORIZED",
        "rows_ran": ["linux"],
        "rows_blocked": [],
        "rows_not_configured": ["macos", "windows"],
        "rows_not_proven": [],
        # #2039: separated coverage, recovery, and performance states
        "coverage_manifest_sha256": DIGEST if state == "PASS" else None,
        "required_coverage_verdict": "PASS" if state == "PASS" else None,
        "recovery_verdict": "PASS" if state == "PASS" else None,
        "performance_verdict": "NO_BASELINE" if state == "PASS" else None,
        "legacy_rollout_state": "REPORT_ONLY",
        "full_cadence_contract": "NOT_AUTHORIZED",
    }


def test_candidate_successful_freeze_keeps_full_audit_receipt() -> None:
    report = candidate_receipt()
    assert fallback("biweekly-candidate.yml", report, outcome="success") == report


def test_candidate_idempotent_verified_existing_ref_needs_no_post() -> None:
    report = candidate_receipt()
    report.update(
        created=False,
        ref_posts_attempted=0,
        ref_posts_acknowledged=0,
    )
    report.pop("attempted_candidate_ref")
    assert fallback("biweekly-candidate.yml", report, outcome="success") == report


def test_candidate_pass_rejects_ambiguous_post() -> None:
    report = candidate_receipt()
    report.update(created=False, created_ambiguous=True, ref_posts_acknowledged=0)
    result = fallback("biweekly-candidate.yml", report, outcome="success")
    assert result["candidate"]["state"] == "BLOCKED"


def test_candidate_pass_accepts_verified_same_ref_422_race() -> None:
    report = candidate_receipt()
    report.update(
        created=False,
        ref_posts_acknowledged=0,
        ref_posts_rejected_4xx=1,
        ref_posts_rejected_422=1,
    )
    # The writer has re-read the exact annotated tag and verified the pins.
    assert fallback("biweekly-candidate.yml", report, outcome="success") == report


def test_candidate_pass_accepts_bounded_acknowledged_retry() -> None:
    report = candidate_receipt()
    report.update(
        ref_posts_attempted=2,
        ref_posts_rejected_4xx=1,
        ref_posts_rejected_422=1,
    )
    assert fallback("biweekly-candidate.yml", report, outcome="success") == report


def test_candidate_pass_rejects_non_422_client_refusal() -> None:
    report = candidate_receipt()
    report.update(
        created=False,
        ref_posts_acknowledged=0,
        ref_posts_rejected_4xx=1,
        ref_posts_rejected_422=0,
    )
    result = fallback("biweekly-candidate.yml", report, outcome="success")
    assert result["candidate"]["state"] == "BLOCKED"


def test_candidate_pass_rejects_unbounded_ref_retries() -> None:
    report = candidate_receipt()
    report.update(
        ref_posts_attempted=5,
        ref_posts_rejected_4xx=4,
        ref_posts_rejected_422=4,
    )
    result = fallback("biweekly-candidate.yml", report, outcome="success")
    assert result["candidate"]["state"] == "BLOCKED"


def test_candidate_pass_rejects_mismatched_attempted_ref() -> None:
    report = candidate_receipt()
    report["attempted_candidate_ref"] = "biweekly-candidate-2026-11-10"
    result = fallback("biweekly-candidate.yml", report, outcome="success")
    assert result["candidate"]["state"] == "BLOCKED"


def test_candidate_post_write_failure_keeps_acknowledged_ref_identity() -> None:
    report = candidate_receipt(state="BLOCKED")
    assert fallback("biweekly-candidate.yml", report, outcome="failure") == report


def test_candidate_lost_reply_is_not_misreported_as_no_attempt() -> None:
    report = candidate_receipt(state="BLOCKED")
    report.update(created=False, created_ambiguous=True, ref_posts_acknowledged=0)
    assert fallback("biweekly-candidate.yml", report, outcome="failure") == report


def test_candidate_definitive_422_is_not_ambiguous() -> None:
    report = candidate_receipt(state="BLOCKED")
    report.update(
        created=False,
        ref_posts_acknowledged=0,
        ref_posts_rejected_4xx=1,
        ref_posts_rejected_422=1,
    )
    assert fallback("biweekly-candidate.yml", report, outcome="failure") == report


def test_candidate_malformed_audit_is_replaced_not_trusted() -> None:
    report = candidate_receipt()
    report["created_ambiguous"] = True
    result = fallback("biweekly-candidate.yml", report, outcome="success")
    assert result["candidate"]["state"] == "BLOCKED"
    assert result["created"] is False


def test_candidate_failed_writer_cannot_keep_a_pass() -> None:
    result = fallback("biweekly-candidate.yml", candidate_receipt(), outcome="failure")
    assert result["candidate"]["state"] == "BLOCKED"
    assert result["created"] is False
    assert result["created_ambiguous"] is False
    assert result["ref_posts_attempted"] == 0
    assert result["ref_posts_acknowledged"] == 0
    assert result["ref_posts_rejected_4xx"] == 0
    assert result["ref_posts_rejected_422"] == 0
    assert "attempted_candidate_ref" not in result
    # The emergency receipt must be accepted as-is by the same validator.
    assert fallback("biweekly-candidate.yml", result, outcome="success") == result


def test_weekly_full_pass_keeps_platform_accounting() -> None:
    report = weekly_receipt()
    assert fallback("weekly-checkpoint.yml", report, outcome="success") == report


def test_weekly_benign_skip_keeps_platform_accounting() -> None:
    report = weekly_receipt(state="SKIPPED")
    assert fallback("weekly-checkpoint.yml", report, outcome="success") == report


def test_weekly_invalid_row_is_replaced_not_uploaded() -> None:
    report = weekly_receipt()
    report["rows_ran"] = ["linux\nTOKEN=secret"]
    result = fallback("weekly-checkpoint.yml", report, outcome="success")
    assert result["checkpoint"]["state"] == "BLOCKED"
    assert result["rows_ran"] == []
    assert result["rows_blocked"] == []
    assert result["rows_not_configured"] == []
    assert result["rows_not_proven"] == []
    assert result["environment_digest"] is None


def test_weekly_real_rotation_id_vocabulary_is_preserved() -> None:
    report = weekly_receipt()
    report["rows_ran"] = ["linux", "windows-openai_compat"]
    report["rows_not_proven"] = ["macos-fake"]
    assert fallback("weekly-checkpoint.yml", report, outcome="success") == report


def test_weekly_rejects_unvalidated_display_text() -> None:
    report = weekly_receipt()
    report["rows_ran"] = ["macos (not configured)"]
    result = fallback("weekly-checkpoint.yml", report, outcome="success")
    assert result["checkpoint"]["state"] == "BLOCKED"


def test_weekly_refuses_token_shaped_row_values() -> None:
    for token in ("ghp_" + "a" * 36, "sk-" + "a" * 38, "a" * 40):
        report = weekly_receipt()
        report["rows_not_proven"] = [token]
        result = fallback("weekly-checkpoint.yml", report, outcome="success")
        assert result["checkpoint"]["state"] == "BLOCKED"
        assert result["rows_not_proven"] == []


def test_weekly_rejects_embedded_and_other_provider_token_shapes() -> None:
    # These strings obey the row-ID alphabet but are not safe artifact IDs.
    for token in (
        "linux-ghp_" + "a" * 36,
        "linux-glpat-" + "a" * 24,
        "linux-gldt-" + "a" * 24,
        "linux-glrt-" + "a" * 24,
        "linux-glptt-" + "a" * 24,
        "linux-glcbt-" + "a" * 24,
        "linux-gloas-" + "a" * 24,
        "linux-glsoat-" + "a" * 24,
        "linux-xoxc-" + "a" * 24,
        "linux-xoxd-" + "a" * 24,
        "linux-xoxe-" + "a" * 24,
        "windows-npm_" + "a" * 24,
        "linux-hf_" + "a" * 24,
        "macos-xapp-" + "a" * 24,
        "linux-xoxa-" + "a" * 24,
        "linux-sk-proj-" + "a" * 24,
        "untrustedsk-proj-" + "a" * 24,
        "platformsk-live-" + "a" * 24,
        "foosk-live-" + "a" * 24,
        "foosk-live-" + "a" * 12,
        "freebsdsk-test-" + "a" * 12,
        "datask-live-" + "a" * 24,
        "medisk-test-" + "a" * 24,
        "freebsdsk-test-" + "a" * 24,
        "gpusk-live-" + "a" * 24,
        "linux-sk_test-" + "a" * 10,
        "linux-sk_live_" + "a" * 12,
        "linuxsk-proj-" + "a" * 24,
        "row1sk_live_" + "a" * 24,
        "linuxsk-ant-api03-" + "a" * 20,
        "platformsk-svcacct-" + "a" * 24,
        "tasksk-test-" + "a" * 24,
        "windows1sk_admin_" + "a" * 24,
        "linux-sk_live_" + "a" * 24,
        "linux-sk-ant-api03-" + "a" * 20,
        "sk-svcacct-" + "a" * 24,
        "linux-sk_" + "a" * 24,
        "linux-" + "a" * 40 + "-fake",
    ):
        report = weekly_receipt()
        report["rows_not_proven"] = [token]
        result = fallback("weekly-checkpoint.yml", report, outcome="success")
        assert result["checkpoint"]["state"] == "BLOCKED"
        assert result["rows_not_proven"] == []


def test_weekly_accepts_legitimate_row_ids_with_short_prefixes_and_digest() -> None:
    # Do not mistake task/disk names, backend names or 32-hex IDs for tokens.
    for row_id in (
        "task_run",
        "disk-io",
        "linux-hf_compat",
        "task_run_long_" + "z" * 24,
        "linuxsk-proj-smoke",
        "disk-io-sk-test-small",
        "windows-npm_registry",
        "linux-" + "a" * 32 + "-fake",
    ):
        report = weekly_receipt()
        report["rows_ran"] = [row_id]
        assert fallback("weekly-checkpoint.yml", report, outcome="success") == report


def test_weekly_does_not_mistake_disk_test_and_live_rows_for_tokens() -> None:
    # Regression for OpenCode F5 on #2280: "disk" ends in "sk" and must
    # not make normal test/live row IDs look like embedded provider secrets.
    for row_id in (
        "disk-test-unit-suite",
        "disk-live-runner-image",
        "task-live-runner-01",
        "disk-test-unit-suite-2026-11-03",
        "disk-live-runner-image-2026",
        "task-live-runner-2026-11-03",
        "foo-disk-test-unit-suite-2026-11-03",
        "foo-task-live-runner-2026-11-03",
        # F3: underscore-joined producer row labels are legitimate, even
        # though Python's regex word boundary treats "_" as a word char.
        "linux_disk-test-unit-suite",
        "runner_disk-live-runner-image-2026",
        "linux_task-live-runner-2026-11-03",
        "disk-test-unit-suite-2026-11-03-long",
    ):
        report = weekly_receipt()
        report["rows_ran"] = [row_id]
        assert fallback("weekly-checkpoint.yml", report, outcome="success") == report


def test_candidate_pass_rejects_mixed_acknowledged_and_non_422_refusal() -> None:
    report = candidate_receipt()
    report.update(
        ref_posts_attempted=2,
        ref_posts_acknowledged=1,
        ref_posts_rejected_4xx=1,
        ref_posts_rejected_422=0,
    )
    result = fallback("biweekly-candidate.yml", report, outcome="success")
    assert result["candidate"]["state"] == "BLOCKED"
    assert result["created"] is False


def test_weekly_failed_writer_cannot_keep_a_pass() -> None:
    result = fallback("weekly-checkpoint.yml", weekly_receipt(), outcome="failure")
    assert result["checkpoint"]["state"] == "BLOCKED"


def test_weekly_missing_environment_digest_cannot_pass() -> None:
    report = weekly_receipt()
    report["environment_digest"] = None
    result = fallback("weekly-checkpoint.yml", report, outcome="success")
    assert result["checkpoint"]["state"] == "BLOCKED"
    assert result["created"] is False


def test_weekly_malformed_environment_digest_cannot_pass() -> None:
    report = weekly_receipt()
    report["environment_digest"] = "unsafe"
    result = fallback("weekly-checkpoint.yml", report, outcome="success")
    assert result["checkpoint"]["state"] == "BLOCKED"
    assert result["environment_digest"] is None
