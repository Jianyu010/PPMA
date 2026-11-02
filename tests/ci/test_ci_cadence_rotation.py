"""Tests for cadence secondary-row rotation (#2102).

Covers pure date rotation, 14-day frequency coverage, distinct NOT_CONFIGURED and
BLOCKED (no runner) states, config validation, date boundaries and DST, cancelled
duplicates, independent nightly tagging, nightly issue reporting, biweekly verifier
blocking, and weekly checkpoint row accounting.
"""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from scripts import ci_cadence, ci_cadence_checkpoint, ci_nightly, ci_release_evidence


@pytest.fixture
def base_config() -> dict[str, Any]:
    return {
        "schema": "ppma-cadence-rotation-v1",
        "min_frequency_per_week": 2,
        "rows": [
            {
                "id": "linux",
                "platform": "linux",
                "backend": "openai-compat",
                "runner": ["self-hosted", "ppma-gate"],
                "primary": True,
            }
        ],
    }


@pytest.fixture
def full_rotation_config() -> dict[str, Any]:
    return {
        "schema": "ppma-cadence-rotation-v1",
        "min_frequency_per_week": 2,
        "rows": [
            {
                "id": "linux",
                "platform": "linux",
                "backend": "openai-compat",
                "runner": ["self-hosted", "ppma-gate"],
                "primary": True,
            },
            {
                "id": "macos-row",
                "platform": "macos",
                "backend": "openai-compat",
                "runner": ["macos-14"],
                "primary": False,
            },
            {
                "id": "windows-row",
                "platform": "windows",
                "backend": "openai-compat",
                "runner": ["windows-2022"],
                "primary": False,
            },
        ],
    }


def test_validate_rotation_config_valid(
    base_config: dict[str, Any], full_rotation_config: dict[str, Any]
) -> None:
    res1 = ci_cadence.validate_rotation_config(base_config)
    assert res1["schema"] == "ppma-cadence-rotation-v1"
    assert len(res1["rows"]) == 1

    res2 = ci_cadence.validate_rotation_config(full_rotation_config)
    assert len(res2["rows"]) == 3


def test_validate_rotation_config_rejects_unknown_rows(base_config: dict[str, Any]) -> None:
    bad = json.loads(json.dumps(base_config))
    bad["rows"].append(
        {
            "id": "solaris-row",
            "platform": "solaris",
            "backend": "fake",
            "runner": ["solaris-11"],
        }
    )
    with pytest.raises(ValueError, match="unknown row platform"):
        ci_cadence.validate_rotation_config(bad)


def test_validate_rotation_config_rejects_missing_labels(base_config: dict[str, Any]) -> None:
    # Missing runner key entirely
    bad1 = json.loads(json.dumps(base_config))
    del bad1["rows"][0]["runner"]
    with pytest.raises(ValueError, match="missing runner labels"):
        ci_cadence.validate_rotation_config(bad1)

    # Runner is not a list
    bad2 = json.loads(json.dumps(base_config))
    bad2["rows"][0]["runner"] = "self-hosted"
    with pytest.raises(ValueError, match="missing runner labels"):
        ci_cadence.validate_rotation_config(bad2)

    # Runner contains empty string
    bad3 = json.loads(json.dumps(base_config))
    bad3["rows"][0]["runner"] = [""]
    with pytest.raises(ValueError, match="missing runner labels"):
        ci_cadence.validate_rotation_config(bad3)

    # Missing backend
    bad4 = json.loads(json.dumps(base_config))
    bad4["rows"][0]["backend"] = ""
    with pytest.raises(ValueError, match="missing backend label"):
        ci_cadence.validate_rotation_config(bad4)

    bad5 = json.loads(json.dumps(base_config))
    del bad5["rows"][0]["backend"]
    with pytest.raises(ValueError, match="missing backend label"):
        ci_cadence.validate_rotation_config(bad5)


def test_validate_rotation_config_rejects_impossible_frequencies(
    full_rotation_config: dict[str, Any],
) -> None:
    bad = json.loads(json.dumps(full_rotation_config))
    bad["min_frequency_per_week"] = 0
    with pytest.raises(ValueError, match="impossible frequency"):
        ci_cadence.validate_rotation_config(bad)

    bad["min_frequency_per_week"] = 8
    with pytest.raises(ValueError, match="impossible frequency"):
        ci_cadence.validate_rotation_config(bad)

    # 2 secondary rows * 4 runs/week = 8 > 7 nights/week
    bad["min_frequency_per_week"] = 4
    with pytest.raises(ValueError, match="impossible frequency"):
        ci_cadence.validate_rotation_config(bad)


def test_rotation_pure_function_of_date_and_config(full_rotation_config: dict[str, Any]) -> None:
    dt = date(2026, 11, 2)
    res1 = ci_cadence.secondary_rotation(dt, full_rotation_config)
    res2 = ci_cadence.secondary_rotation(dt, full_rotation_config)
    assert res1 == res2
    assert res1["state"] == "CONFIGURED"
    assert isinstance(res1["row"], dict)
    assert res1["row"]["platform"] in ("macos", "windows")


def test_14_day_table_shows_each_configured_row_at_least_twice(
    full_rotation_config: dict[str, Any],
) -> None:
    start = date(2026, 11, 2)
    sched = ci_cadence.rotation_schedule(start, full_rotation_config, days=14)
    assert len(sched) == 14

    counts: dict[str, int] = {}
    for entry in sched:
        assert entry["state"] == "CONFIGURED"
        row = entry["row"]
        assert isinstance(row, dict)
        rid = str(row["id"])
        counts[rid] = counts.get(rid, 0) + 1

    assert "macos-row" in counts
    assert "windows-row" in counts
    assert counts["macos-row"] >= 2
    assert counts["windows-row"] >= 2
    # With 2 rows over 14 days, each runs 7 times
    assert counts["macos-row"] == 7
    assert counts["windows-row"] == 7

    table_md = ci_cadence.format_rotation_table(sched)
    assert "| 2026-11-02 |" in table_md
    assert "macos-row" in table_md
    assert "windows-row" in table_md


def test_not_configured_when_no_secondary_rows(base_config: dict[str, Any]) -> None:
    dt = date(2026, 11, 2)
    res = ci_cadence.secondary_rotation(dt, base_config)
    assert res["state"] == "NOT_CONFIGURED"
    assert res["state"] != "PASS"
    assert res["row"] is None
    assert "macos" in res["missing_labels"]
    assert "windows" in res["missing_labels"]


def test_blocked_no_runner() -> None:
    cfg = {
        "schema": "ppma-cadence-rotation-v1",
        "min_frequency_per_week": 2,
        "rows": [
            {
                "id": "linux",
                "platform": "linux",
                "backend": "openai-compat",
                "runner": ["self-hosted", "ppma-gate"],
                "primary": True,
            },
            {
                "id": "scratch-secondary",
                "platform": "macos",
                "backend": "openai-compat",
                "runner": ["macos-scratch-runner"],
                "primary": False,
            },
        ],
    }
    dt = date(2026, 11, 2)
    res = ci_cadence.secondary_rotation(dt, cfg)
    assert res["state"] == "CONFIGURED"

    # Now make the runner empty:
    rows = cfg["rows"]
    assert isinstance(rows, list)
    rows[1]["runner"] = []
    res_blocked = ci_cadence.secondary_rotation(dt, cfg)
    assert res_blocked["state"] == "BLOCKED"
    assert res_blocked["state"] != "PASS"
    assert "BLOCKED (no runner)" in res_blocked["reason"]

    # Distinct states
    assert res_blocked["state"] != "NOT_CONFIGURED"


def test_date_boundaries_and_dst(full_rotation_config: dict[str, Any]) -> None:
    # 23:59:59 UTC to 00:00:00 UTC next day moves rotation
    t1 = datetime(2026, 11, 2, 23, 59, 59, tzinfo=UTC)
    t2 = datetime(2026, 11, 3, 0, 0, 0, tzinfo=UTC)
    r1 = ci_cadence.secondary_rotation(t1, full_rotation_config)
    r2 = ci_cadence.secondary_rotation(t2, full_rotation_config)
    assert r1["date"] != r2["date"]
    assert isinstance(r1["row"], dict)
    assert isinstance(r2["row"], dict)
    assert r1["row"]["id"] != r2["row"]["id"]

    # Month end boundary
    m1 = datetime(2026, 2, 28, 20, 0, 0, tzinfo=UTC)
    m2 = datetime(2026, 3, 1, 2, 0, 0, tzinfo=UTC)
    rm1 = ci_cadence.secondary_rotation(m1, full_rotation_config)
    rm2 = ci_cadence.secondary_rotation(m2, full_rotation_config)
    assert rm1["date"] == "2026-02-28"
    assert rm2["date"] == "2026-03-01"

    # Datetime with non-UTC timezone offset (e.g. UTC-5 vs UTC-4 across DST)
    eastern_dst = timezone(timedelta(hours=-4))
    eastern_std = timezone(timedelta(hours=-5))
    dt_dst = datetime(2026, 11, 1, 10, 0, 0, tzinfo=eastern_dst)
    dt_std = datetime(2026, 11, 1, 10, 0, 0, tzinfo=eastern_std)
    # Both evaluate without exception
    rdst = ci_cadence.secondary_rotation(dt_dst, full_rotation_config)
    rstd = ci_cadence.secondary_rotation(dt_std, full_rotation_config)
    assert rdst["state"] == "CONFIGURED"
    assert rstd["state"] == "CONFIGURED"


def test_cancelled_duplicate_is_unjudged() -> None:
    needs = {
        "check": {"result": "cancelled"},
        "secondary-row": {"result": "cancelled"},
    }
    assert not ci_nightly.night_ran(needs)
    gh = MagicMock()
    # update_state reports unchanged because the night did not run
    status = ci_nightly.update_state(gh, needs, None, {"GITHUB_RUN_ID": "100", "NIGHT": "true"})
    assert status == "state unchanged (the night did not run)"


def test_nightly_tag_rule_unchanged() -> None:
    sha = "a" * 40
    # Secondary failure in receipt steps does not prevent PASS if check, soak, live succeeded
    steps = {
        "check": "success",
        "soak": "success",
        "live": "success",
    }
    receipt = {
        "sha": sha,
        "verified": True,
        "run_id": 12345,
        "attempt": 1,
        "completed_at": "2026-11-02T02:00:00Z",
        "source_branch": "main",
        "main_ancestor": True,
        "steps": steps,
    }
    decision = ci_cadence.nightly(receipt, sha=sha)
    assert decision.state == "PASS"

    # Linux check failed -> BLOCKED/FAIL regardless of secondary
    steps["check"] = "failure"
    decision_fail = ci_cadence.nightly(receipt, sha=sha)
    assert decision_fail.state == "FAIL"


def test_secondary_failures_reach_nightly_issue() -> None:
    needs = {
        "check": {"result": "success"},
        "soak": {"result": "success"},
        "live": {"result": "success"},
        "secondary-row": {
            "result": "failure",
            "outputs": {
                "row": "windows-row",
                "state": "BLOCKED",
                "reason": "BLOCKED (no runner)",
            },
        },
    }
    failed = ci_nightly.failed_jobs(needs)
    assert "secondary-row (windows-row)" in failed

    body = ci_nightly.report_body(
        failed,
        run_url="https://github.com/runs/1",
        compare_url=None,
        summaries="",
        sha="b" * 40,
        run="1",
        secondary_info=ci_nightly.secondary_failure(needs),
    )
    assert "windows-row" in body
    assert "BLOCKED (no runner)" in body


def test_secondary_failure_blocks_biweekly_verifier() -> None:
    sha = "c" * 40
    digest = "d" * 64
    frozen = ci_cadence.Decision("PASS", "frozen", sha, "biweekly/candidate", digest)
    required_rows = [
        {
            "id": "linux-row",
            "sha": sha,
            "manifest_sha256": digest,
            "verified": True,
            "artifact_sha256": digest,
            "result": "PASS",
            "native_gui_required": False,
        }
    ]
    signoff = {
        "verified": True,
        "sha": sha,
        "manifest_sha256": digest,
        "result": "PASS",
    }
    # Clean run passes
    dec_pass = ci_cadence.release_evidence(
        frozen=frozen,
        release_parent_sha=sha,
        manifest_digest=digest,
        required_rows=required_rows,
        manual_signoff=signoff,
        policy_approved=True,
    )
    assert dec_pass.state == "PASS"

    # With red secondary row evidence during candidate cycle
    sec_receipts = [
        {"id": "macos-row", "platform": "macos", "result": "FAIL", "reason": "assertion failed"}
    ]
    dec_fail = ci_cadence.release_evidence(
        frozen=frozen,
        release_parent_sha=sha,
        manifest_digest=digest,
        required_rows=required_rows,
        manual_signoff=signoff,
        policy_approved=True,
        secondary_receipts=sec_receipts,
    )
    assert dec_fail.state == "FAIL"
    assert "secondary row failed during candidate cycle: macos-row" in dec_fail.reason


def test_weekly_checkpoint_names_rows() -> None:
    report = {
        "checkpoint": {"state": "PASS", "reason": "proven", "ref": "weekly-2026-11-03"},
        "proven_nightly_sha": "e" * 40,
        "source_run_id": 42,
        "source_attempt": 1,
        "created": True,
        "rows_ran": ["linux"],
        "rows_blocked": ["windows-scratch"],
        "rows_not_configured": ["macos"],
        "rows_not_proven": ["windows-scratch"],
    }
    text = ci_cadence_checkpoint.summary(report)
    assert "### Platform rows" in text
    assert "- Rows that ran: linux" in text
    assert "- Rows blocked: windows-scratch" in text
    assert "- Rows not configured: macos" in text
    assert "- Rows not proven: windows-scratch" in text


def test_validate_rotation_config_slug_ids(base_config: dict[str, Any]) -> None:
    bad1 = json.loads(json.dumps(base_config))
    bad1["rows"][0]["id"] = "Linux With Spaces"
    with pytest.raises(ValueError, match="invalid or duplicate row id"):
        ci_cadence.validate_rotation_config(bad1)

    bad2 = json.loads(json.dumps(base_config))
    bad2["rows"][0]["id"] = "row$special!"
    with pytest.raises(ValueError, match="invalid or duplicate row id"):
        ci_cadence.validate_rotation_config(bad2)


def test_primary_fallback_and_enforcement() -> None:
    # Linux row without explicit primary flag defaults to primary
    cfg = {
        "schema": "ppma-cadence-rotation-v1",
        "rows": [
            {
                "id": "linux-default",
                "platform": "linux",
                "backend": "openai-compat",
                "runner": ["self-hosted"],
            }
        ],
    }
    val = ci_cadence.validate_rotation_config(cfg)
    assert val["rows"][0]["primary"] is True

    # Non-Linux row cannot be primary
    bad = {
        "schema": "ppma-cadence-rotation-v1",
        "rows": [
            {
                "id": "macos-primary",
                "platform": "macos",
                "backend": "openai-compat",
                "runner": ["macos-14"],
                "primary": True,
            }
        ],
    }
    with pytest.raises(ValueError, match="primary row must have platform 'linux'"):
        ci_cadence.validate_rotation_config(bad)


def test_cli_naive_datetime_and_json_errors(tmp_path: Path, base_config: dict[str, Any]) -> None:
    cfg_file = tmp_path / "rotation.json"
    cfg_file.write_text(json.dumps(base_config), encoding="utf-8")

    # Naive ISO datetime with time component
    assert ci_cadence.main(["--config", str(cfg_file), "--at", "2026-11-02T10:00:00"]) == 0

    # Malformed JSON
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    assert ci_cadence.main(["--config", str(bad_json), "--check"]) == 1


def test_secondary_jobs_do_not_throttle_nightly_merges() -> None:
    # Primary jobs passed, secondary-run failed
    needs = {
        "check": {"result": "success"},
        "soak": {"result": "success"},
        "live": {"result": "success"},
        "secondary-plan": {"result": "success"},
        "secondary-run": {
            "result": "failure",
            "outputs": {"row": "windows-row", "state": "FAIL", "reason": "test failure"},
        },
    }
    # Secondary failure must not cause red_night to be True (#2102 F10)
    assert not ci_nightly.red_night(needs)

    gh = MagicMock()
    # update_state must not open or increment red streak for secondary-only failure
    # (assuming full_night with summaries would keep/close, but state is not red)
    status = ci_nightly.update_state(gh, needs, None, {"GITHUB_RUN_ID": "200", "NIGHT": "true"})
    assert "red; streak" not in status


def test_release_evidence_integration_through_ci_release() -> None:
    from scripts import ci_release

    sha = "f" * 40
    digest = "0" * 64
    frozen = ci_release.Frozen(
        ref="weekly-candidate", sha=sha, digest=digest, day=date(2026, 11, 3)
    )
    required_rows = [
        {
            "id": "linux-row",
            "sha": sha,
            "manifest_sha256": digest,
            "verified": True,
            "artifact_sha256": digest,
            "result": "PASS",
            "native_gui_required": False,
        }
    ]
    signoff = {
        "verified": True,
        "sha": sha,
        "manifest_sha256": digest,
        "result": "PASS",
    }
    sec_failure = [{"id": "macos-row", "platform": "macos", "result": "FAIL", "reason": "crashed"}]

    def evidence_fn(
        _frozen: ci_release.Frozen,
    ) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
        return (required_rows, signoff, sec_failure)

    decision = ci_release.evidence_decision(frozen, evidence_fn)
    assert decision.state == "FAIL"
    assert "secondary row failed during candidate cycle: macos-row" in decision.reason


def test_skipped_secondary_run_does_not_fail_night() -> None:
    # Secondary-run is skipped when not CONFIGURED (#2102 F11)
    needs = {
        "check": {"result": "success"},
        "soak": {"result": "success"},
        "live": {"result": "success"},
        "secondary-plan": {
            "result": "success",
            "outputs": {"state": "NOT_CONFIGURED", "row": "", "reason": "no secondary rows"},
        },
        "secondary-run": {"result": "skipped"},
    }
    assert not ci_nightly.red_night(needs)
    assert ci_nightly.failed_jobs(needs) == []
    assert ci_nightly.secondary_failure(needs) is None


def test_secondary_failure_names_row_from_plan_if_run_outputs_empty() -> None:
    # Secondary-run failed and has empty outputs; fallback to plan (#2102 F12)
    needs = {
        "check": {"result": "success"},
        "secondary-plan": {
            "result": "success",
            "outputs": {"state": "CONFIGURED", "row": "macos-row", "platform": "macos"},
        },
        "secondary-run": {"result": "failure", "outputs": {}},
    }
    sec = ci_nightly.secondary_failure(needs)
    assert sec is not None
    assert sec[0] == "macos-row"
    failed = ci_nightly.failed_jobs(needs)
    assert "secondary-run (macos-row)" in failed


def test_collect_secondary_receipts_accepts_failed_nightly_runs() -> None:
    # A nightly whose secondary-run failed concludes failure (#2102 F2)
    sha = "e" * 40
    run_meta = {
        "id": 12345,
        "head_branch": "main",
        "head_sha": sha,
        "status": "completed",
        "conclusion": "failure",
        "path": ".github/workflows/nightly.yml",
        "event": "schedule",
        "repository": {"full_name": "Jianyu010/PPMA", "id": 1},
        "head_repository": {"full_name": "Jianyu010/PPMA", "id": 1},
    }
    artifact = {
        "name": f"secondary-evidence-{sha}-macos-12345-1",
        "archive_download_url": "https://example.com/art.zip",
        "digest": "sha256:" + "a" * 64,
        "workflow_run": {
            "id": 12345,
            "head_branch": "main",
            "head_sha": sha,
            "repository_id": 1,
            "head_repository_id": 1,
        },
    }
    receipt_data = {
        "schema": "ppma-secondary-evidence-v1",
        "sha": sha,
        "platform": "macos",
        "id": "macos-row",
        "result": "FAIL",
        "completed_at": "2026-11-02T10:00:00Z",
    }
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("receipt.json", json.dumps(receipt_data))
    payload = buf.getvalue()
    claimed_digest = "sha256:" + hashlib.sha256(payload).hexdigest()
    artifact["digest"] = claimed_digest

    res = ci_release_evidence.collect_secondary_receipts(
        frozen_sha=sha,
        listed=[artifact],
        fetch=lambda _url: payload,
        run_metadata=lambda _rid: run_meta,
    )
    assert len(res) == 1
    assert res[0]["id"] == "macos-row"
    assert res[0]["result"] == "FAIL"


def test_checkpoint_accounting_with_blocked_checkpoint() -> None:
    # Row accounting derived even when checkpoint is blocked (#2102 F3, F13)
    gh = MagicMock()
    # Mock contents API call: no double repo prefix
    gh.call.return_value = {
        "content": base64.b64encode(
            json.dumps(
                {
                    "schema": "ppma-cadence-rotation-v1",
                    "min_frequency": 2,
                    "rows": [
                        {
                            "id": "linux-row",
                            "platform": "linux",
                            "primary": True,
                            "runner": ["linux"],
                        },
                        {"id": "macos-row", "platform": "macos", "runner": ["macos-14"]},
                    ],
                }
            ).encode("utf-8")
        ).decode("utf-8")
    }
    sec_ev = [
        {"id": "macos-row", "platform": "macos", "result": "PASS", "sha": "c" * 40},
    ]
    res = ci_cadence_checkpoint.advance(
        gh,
        lambda _aid: b"",
        repo="Jianyu010/PPMA",
        run_id=999,
        attempt=1,
        sha="c" * 40,
        policy_approved=False,  # BLOCKED!
        secondary_evidence=sec_ev,
    )
    assert res["checkpoint"]["state"] == "BLOCKED"
    assert "linux" in res["rows_ran"]
    assert "macos-row" in res["rows_ran"]
    assert "windows" in res["rows_not_configured"]
