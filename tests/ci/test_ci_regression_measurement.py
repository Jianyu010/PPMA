"""Offline fail-closed tests for the #2052 trusted measurement join.

Synthetic reports and archives only: no model, no network, no GitHub write.
Every negative path must refuse (BLOCKED) rather than convert an unknown into
zero or let an unqualified cohort mint a new best.
"""

from __future__ import annotations

import errno
import json
import os
import socket
import tempfile
from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from scripts.ci_regression_measurement import (
    eligible_cohorts,
    export_history_archive,
    join_task_measurements,
    qualified_cohort,
    restore_history_archive,
    validate_measurement_payload,
    write_measurement,
)
from scripts.ci_regression_metrics import (
    FORMAT,
    MetricsError,
    _load_history,
    ingest,
)

SHA = "a" * 40
OTHER_SHA = "b" * 40
HASH_ONE = "c" * 64
HASH_TWO = "d" * 64
SOURCE = "status_inference_live+parent_monotonic_ns-v1"
PRICE = "price-table-2026-11"


def _pin(case_hash: str) -> dict[str, Any]:
    return {
        "sha": SHA,
        "case_hash": case_hash,
        "platform": "linux",
        "backend": "openai-compat",
        "agent": "claude-code",
        "model": "model-x",
        "prompt_version": "v1",
        "judge_model": "judge-1",
        "rubric_version": "rubric-1",
        "judge_prompt_version": "jp-1",
        "judge_min_score": 0.5,
    }


def _attempt(
    repeat: int,
    *,
    retry: int = 0,
    verdict: str = "PASS",
    case_hash: str = HASH_ONE,
    usage_class: str = "product",
    **metrics: Any,
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "model_calls": 1,
        "input_tokens": 100,
        "output_tokens": 50,
        "wall_seconds": 2.0,
        "queue_seconds": 0.1,
        "first_answer_seconds": 0.5,
        "complete_seconds": 1.8,
        "cache_read_tokens": 10,
        "cache_write_tokens": 5,
        "cost_usd": 0.02,
    }
    values.update(metrics)
    return {
        "repeat": repeat,
        "retry": retry,
        "verdict": verdict,
        "hard_failure": False,
        "pin": _pin(case_hash),
        "usage_class": usage_class,
        "metrics": values,
    }


def _case_row(
    case_id: str,
    case_hash: str,
    attempts: list[dict[str, Any]],
    *,
    verdict: str = "PASS",
    status: str = "active",
) -> dict[str, Any]:
    return {
        "id": case_id,
        "evidence_pin": _pin(case_hash),
        "status": status,
        "verdict": verdict,
        "attempts": attempts,
    }


def _report(*cases: dict[str, Any], sha: str = SHA) -> dict[str, Any]:
    report_pin = _pin(HASH_ONE)
    report_pin["case_hash"] = None
    return {
        "run_id": "actions-9-1",
        "sha": sha,
        "tier": "weekly",
        "assessed_on": "2026-11-04",
        "evidence_pin": report_pin,
        "verdict": "PASS",
        "cases": list(cases),
    }


def _green_case(case_id: str = "respond-once", case_hash: str = HASH_ONE) -> dict[str, Any]:
    return _case_row(case_id, case_hash, [_attempt(i) for i in (1, 2, 3)])


def _join(
    reports: list[tuple[str, dict[str, Any]]],
    *,
    sha: str = SHA,
    price_revision: str | None = PRICE,
    measurement_source: str = SOURCE,
) -> dict[str, Any]:
    return join_task_measurements(
        reports,
        sha=sha,
        tier="weekly",
        run_id="actions-9-1",
        started_at="2026-11-04T10:00:00Z",
        finished_at="2026-11-04T11:00:00Z",
        environment={"os_version": "linux-6", "architecture": "x86_64", "runner_class": "ci"},
        environment_id="ci-linux-1",
        price_revision=price_revision,
        measurement_source=measurement_source,
    )


def test_join_authenticates_identities_and_builds_qualified_cohort() -> None:
    payload = _join([("core-confidence", _report(_green_case()))])
    validate_measurement_payload(payload)
    case = payload["cases"]["core-confidence/respond-once"]
    assert case["qualified"] is True
    assert case["hard_invariants"] == "PASS"
    assert case["physical_ledger_complete"] is True
    assert case["pins"]["case_hash"] == HASH_ONE
    assert case["pins"]["measurement_source"] == SOURCE
    assert case["pins"]["price_revision"] == PRICE
    assert case["pins"]["rubric_revision"] == "rubric-1"
    # Baseline-facing metrics are the cohort medians, with latencies measured.
    assert case["metrics"]["wall_seconds"] == 2.0
    assert case["metrics"]["queue_seconds"] == 0.1
    assert case["metrics"]["first_answer_seconds"] == 0.5
    assert case["metrics"]["complete_seconds"] == 1.8
    assert case["metrics"]["input_tokens"] == 100
    assert case["metrics"]["cost_usd"] == 0.02
    # Totals sum every physical attempt exactly.
    assert case["totals"]["model_calls"] == 3
    assert case["totals"]["input_tokens"] == 300
    assert case["totals"]["output_tokens"] == 150
    assert case["totals"]["cost_usd"] == pytest.approx(0.06)
    assert case["totals"]["wall_seconds"] == pytest.approx(6.0)
    cohorts = eligible_cohorts(payload)
    assert len(cohorts) == 1
    assert cohorts[0]["run_id"] == "actions-9-1"
    assert cohorts[0]["medians"]["wall_seconds"] == 2.0


def test_majority_pass_with_missing_measurement_never_qualifies() -> None:
    attempts = [_attempt(1), _attempt(2), _attempt(3, output_tokens=None)]
    payload = _join([("core-confidence", _report(_case_row("respond-once", HASH_ONE, attempts)))])
    case = payload["cases"]["core-confidence/respond-once"]
    # A correctness majority with a truncated measurement is not a cohort:
    # no metrics (never zeros), no eligible cohort, no reference input.
    assert case["qualified"] is False
    assert case["metrics"] == {}
    assert eligible_cohorts(payload) == []
    assert qualified_cohort(case) is None


def test_failed_and_retried_attempts_remain_visible_in_totals() -> None:
    # The planned first attempts are all green; the repair retry still spent
    # real usage and must stay visible in the totals.
    attempts = [
        _attempt(1),
        _attempt(2),
        _attempt(3),
        _attempt(2, retry=1, verdict="FAIL", input_tokens=400, cost_usd=0.08),
    ]
    payload = _join([("core-confidence", _report(_case_row("respond-once", HASH_ONE, attempts)))])
    case = payload["cases"]["core-confidence/respond-once"]
    # Every physical attempt costs usage, including the failed retry.
    assert case["totals"]["model_calls"] == 4
    assert case["totals"]["input_tokens"] == 100 + 100 + 100 + 400
    assert case["totals"]["cost_usd"] == pytest.approx(0.02 * 3 + 0.08)
    assert len(case["physical_attempts"]) == 4
    # The cohort still qualifies on its three planned first attempts only,
    # and its medians never include the failure or the retry.
    assert case["qualified"] is True
    assert case["metrics"]["input_tokens"] == 100
    assert case["metrics"]["cost_usd"] == 0.02
    # F13: a PASS verdict carrying a failed repair row is a legitimate
    # ledger; re-validation must not reject it.
    validate_measurement_payload(payload)


def test_failed_planned_attempt_disqualifies_the_cohort() -> None:
    """A failed planned repeat breaks qualification even when the case passed."""
    attempts = [
        _attempt(1),
        _attempt(2, verdict="FAIL"),
        _attempt(3),
    ]
    payload = _join([("core-confidence", _report(_case_row("respond-once", HASH_ONE, attempts)))])
    case = payload["cases"]["core-confidence/respond-once"]
    assert case["qualified"] is False
    assert case["metrics"] == {}
    assert eligible_cohorts(payload) == []
    # ...while the failed attempt's usage remains accounted, never dropped.
    assert case["totals"]["model_calls"] == 3


def test_cache_subsets_are_never_added_to_input_totals() -> None:
    attempts = [_attempt(i, input_tokens=100, cache_read_tokens=100) for i in (1, 2, 3)]
    payload = _join([("core-confidence", _report(_case_row("respond-once", HASH_ONE, attempts)))])
    case = payload["cases"]["core-confidence/respond-once"]
    # Cache read equals input here (provider includes hits in input): the
    # totals must still report input alone, with cache listed apart — a
    # "total tokens" figure would double-count the cache subset.
    assert case["totals"]["input_tokens"] == 300
    assert case["totals"]["cache_read_tokens"] == 300
    assert "total_tokens" not in case["totals"]
    assert "total_tokens" not in case["metrics"]
    assert case["metrics"]["cache_read_tokens"] == 100


def test_judge_and_ci_overhead_stay_out_of_product_cost() -> None:
    attempts = [
        _attempt(1),
        _attempt(2),
        _attempt(3),
        _attempt(
            1,
            retry=1,
            usage_class="judge",
            model_calls=2,
            input_tokens=999,
            cost_usd=0.5,
        ),
    ]
    payload = _join([("core-confidence", _report(_case_row("respond-once", HASH_ONE, attempts)))])
    case = payload["cases"]["core-confidence/respond-once"]
    assert case["totals"]["input_tokens"] == 300
    assert case["totals"]["cost_usd"] == pytest.approx(0.06)
    assert case["overhead"]["state"] == "MEASURED"
    assert case["overhead"]["totals"]["judge"]["input_tokens"] == 999
    assert case["overhead"]["totals"]["judge"]["cost_usd"] == pytest.approx(0.5)
    assert case["overhead"]["totals"]["ci"]["attempts"] == 0
    # Overhead never qualifies or leaks into the product cohort medians.
    assert case["qualified"] is True
    assert case["metrics"]["input_tokens"] == 100


def test_cost_without_pinned_price_is_blocked() -> None:
    with pytest.raises(MetricsError, match="missing_price_provenance"):
        _join([("core-confidence", _report(_green_case()))], price_revision=None)


def test_forged_or_stale_report_identity_is_blocked() -> None:
    with pytest.raises(MetricsError, match="stale measurement report identity"):
        _join([("core-confidence", _report(_green_case(), sha=OTHER_SHA))])
    foreign_pin = _report(_green_case())
    foreign_pin["cases"][0]["evidence_pin"]["backend"] = "other-backend"
    with pytest.raises(MetricsError, match="disagrees with the run identity"):
        _join([("core-confidence", foreign_pin)])


def test_reused_case_hash_under_several_ids_is_blocked() -> None:
    report = _report(_green_case("one", HASH_ONE), _green_case("two", HASH_ONE))
    with pytest.raises(MetricsError, match="reuses one case hash"):
        _join([("core-confidence", report)])


def test_partial_judge_pin_is_blocked() -> None:
    report = _report(_green_case())
    report["evidence_pin"]["rubric_version"] = None
    with pytest.raises(MetricsError, match="partial judge/rubric pin"):
        _join([("core-confidence", report)])


def test_malformed_attempt_counters_are_blocked_not_zero_filled() -> None:
    bad = _attempt(1, model_calls=-1)
    report = _report(_case_row("respond-once", HASH_ONE, [bad, _attempt(2), _attempt(3)]))
    with pytest.raises(MetricsError, match="model_calls"):
        _join([("core-confidence", report)])
    bad_float = _attempt(1, input_tokens=1.5)
    report = _report(_case_row("respond-once", HASH_ONE, [bad_float, _attempt(2), _attempt(3)]))
    with pytest.raises(MetricsError, match="input_tokens"):
        _join([("core-confidence", report)])


def test_validate_rejects_mixed_measurement_source_rows() -> None:
    payload = _join([("core-confidence", _report(_green_case()))])
    payload["cases"]["core-confidence/respond-once"]["physical_attempts"][0][
        "measurement_source"
    ] = "another-source"
    with pytest.raises(MetricsError, match="mixed measurement sources"):
        validate_measurement_payload(payload)


def test_validate_rejects_price_rows_disagreeing_with_pins() -> None:
    payload = _join([("core-confidence", _report(_green_case()))])
    row = payload["cases"]["core-confidence/respond-once"]["physical_attempts"][0]
    row["price_revision"] = "price-table-OLD"
    with pytest.raises(MetricsError, match="mismatched price revision"):
        validate_measurement_payload(payload)


def test_validate_rejects_tampered_totals_and_forged_qualification() -> None:
    payload = _join([("core-confidence", _report(_green_case()))])
    key = "core-confidence/respond-once"
    tampered = deepcopy(payload)
    tampered["cases"][key]["totals"]["input_tokens"] += 1
    with pytest.raises(MetricsError, match="totals disagree"):
        validate_measurement_payload(tampered)
    forged = deepcopy(payload)
    forged["cases"][key]["qualified"] = False
    with pytest.raises(MetricsError, match="qualification flag disagrees"):
        validate_measurement_payload(forged)


def test_unknown_latency_stays_absent_from_partially_observed_median() -> None:
    attempts = [
        _attempt(1, first_answer_seconds=None),
        _attempt(2),
        _attempt(3),
    ]
    payload = _join([("core-confidence", _report(_case_row("respond-once", HASH_ONE, attempts)))])
    case = payload["cases"]["core-confidence/respond-once"]
    assert case["qualified"] is True
    # One unobserved repeat keeps the whole latency median an explicit unknown.
    assert "first_answer_seconds" not in case["metrics"]
    assert case["metrics"]["complete_seconds"] == 1.8


def test_write_measurement_is_create_only(tmp_path: Path) -> None:
    payload = _join([("core-confidence", _report(_green_case()))])
    target = tmp_path / "measurement.json"
    write_measurement(target, payload)
    with pytest.raises(MetricsError, match="new file"):
        write_measurement(target, payload)


def _example_run(run_id: str = "actions-42-2", sha: str = SHA, wall: float = 1.2) -> dict[str, Any]:
    return {
        "schema_version": FORMAT,
        "run_id": run_id,
        "sha": sha,
        "started_at": "2026-10-23T10:00:00Z",
        "finished_at": "2026-10-23T11:00:00Z",
        "platform": "linux",
        "backend": "fake",
        "agent": "fake",
        "model": "fixed-test-model",
        "judge": {"model": None, "rubric_version": None},
        "environment": {
            "id": "synthetic-linux-1",
            "os_version": "test-linux",
            "architecture": "x86_64",
            "runner_class": "fake-runner",
        },
        "cost_model": None,
        "verdict": "PASS",
        "scenarios": [
            {
                "id": "core-confidence",
                "verdict": "PASS",
                "cases": [
                    {
                        "id": "respond-once",
                        "case_hash": HASH_ONE,
                        "status": "active",
                        "verdict": "PASS",
                        "attempts": [
                            {
                                "repeat": i + 1,
                                "verdict": "PASS",
                                "metrics": {
                                    "model_calls": 1,
                                    "input_tokens": 100,
                                    "output_tokens": 20,
                                    "wall_seconds": wall,
                                },
                            }
                            for i in range(3)
                        ],
                    }
                ],
            }
        ],
    }


def _seed_history(history: Path, tmp_path: Path, *, runs: int = 1, wall: float = 1.2) -> None:
    for index in range(runs):
        run_file = tmp_path / f"run-{wall}-{index}.json"
        run_file.write_text(json.dumps(_example_run(run_id=f"actions-{100 + index}-1", wall=wall)))
        ingest(history, run_file, SHA)


def test_archive_export_restore_roundtrip_on_another_runner(tmp_path: Path) -> None:
    with (
        tempfile.TemporaryDirectory() as first,
        tempfile.TemporaryDirectory() as second,
        patch.object(socket, "socket", side_effect=AssertionError("no network in PR CI")),
    ):
        history = Path(first) / "history"
        _seed_history(history, tmp_path)
        archive = Path(second) / "durable-archive"
        result = export_history_archive(history, archive)
        assert result["state"] == "ARCHIVE_EXPORTED"
        assert (archive / "manifest.json").is_file()
        # The other runner restores without any local cache trust shortcut:
        # every byte re-verifies against the manifest before it is consumed.
        restored = Path(second) / "restored-history"
        restore = restore_history_archive(archive, restored)
        assert restore["state"] == "ARCHIVE_RESTORED"
        assert restore["verified"] is True
        assert restore["records"] == 1
        before = _load_history(history)
        after = _load_history(restored)
        assert before == after
        # Duplicate import of the same archive is idempotent.
        again = restore_history_archive(archive, restored)
        assert again["restored_files"] == 0
        assert again["duplicate_files"] == 1


def test_archive_restore_refuses_tampering_and_partial_archives(tmp_path: Path) -> None:
    with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
        history = Path(first) / "history"
        _seed_history(history, tmp_path)
        archive = Path(second) / "archive"
        export_history_archive(history, archive)

        tampered = Path(second) / "tampered"
        tampered.mkdir()
        for member in archive.rglob("*"):
            relative = member.relative_to(archive)
            destination = tampered / relative
            if member.is_dir():
                destination.mkdir(parents=True)
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(member.read_bytes())
        record = next((tampered / "records").glob("*.json"))
        payload = json.loads(record.read_text(encoding="utf-8"))
        payload["record"]["repeat_count"] = 2
        record.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(MetricsError, match="digest mismatch"):
            restore_history_archive(tampered, Path(second) / "h1")

        incomplete = Path(second) / "incomplete"
        incomplete.mkdir()
        shutil_copytree_filtered(archive, incomplete, skip={"records"})
        with pytest.raises(MetricsError, match="disagree with its manifest"):
            restore_history_archive(incomplete, Path(second) / "h2")


def test_archive_restore_refuses_conflicting_destination(tmp_path: Path) -> None:
    with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
        history = Path(first) / "history"
        _seed_history(history, tmp_path)
        archive = Path(second) / "archive"
        export_history_archive(history, archive)
        restored = Path(second) / "restored"
        restore_history_archive(archive, restored)
        # A second archive whose record carries the same logical identity
        # (run/SHA/key) but different measured bytes must never merge into
        # the restored history.
        other_history = Path(first) / "other-history"
        _seed_history(other_history, tmp_path, wall=9.9)
        other_archive = Path(second) / "other-archive"
        export_history_archive(other_history, other_archive)
        foreign = next((other_archive / "records").glob("*.json"))
        victim = next((restored / "records").glob("*.json"))
        assert foreign.name == victim.name
        with pytest.raises(MetricsError, match="conflicting evidence"):
            restore_history_archive(other_archive, restored)


def test_archive_export_refuses_existing_output_and_symlinked_history(
    tmp_path: Path,
) -> None:
    history = tmp_path / "history"
    _seed_history(history, tmp_path)
    with pytest.raises(MetricsError, match="new directory"):
        export_history_archive(history, history)
    link = tmp_path / "linked"
    link.symlink_to(history, target_is_directory=True)
    with pytest.raises(MetricsError, match="unsafe metric history path"):
        export_history_archive(link, tmp_path / "elsewhere")


def test_cli_join_validate_export_restore_roundtrip(tmp_path: Path) -> None:
    from scripts.ci_regression_measurement import main

    report_file = tmp_path / "report.json"
    report_file.write_text(json.dumps(_report(_green_case())), encoding="utf-8")
    measurement = tmp_path / "measurement.json"
    rc = main(
        [
            "join",
            "--out",
            str(measurement),
            "--expected-sha",
            SHA,
            "--tier",
            "weekly",
            "--run-id",
            "actions-9-1",
            "--started-at",
            "2026-11-04T10:00:00Z",
            "--finished-at",
            "2026-11-04T11:00:00Z",
            "--environment-id",
            "ci-linux-1",
            "--os-version",
            "linux-6",
            "--architecture",
            "x86_64",
            "--runner-class",
            "ci",
            "--measurement-source",
            SOURCE,
            "--price-revision",
            PRICE,
            "--scenario",
            "core-confidence",
            str(report_file),
        ]
    )
    assert rc == 0
    assert (
        json.loads(measurement.read_text(encoding="utf-8"))["cases"][
            "core-confidence/respond-once"
        ]["qualified"]
        is True
    )
    rc = main(["validate", "--measurement", str(measurement)])
    assert rc == 0
    history = tmp_path / "history"
    _seed_history(history, tmp_path)
    archive = tmp_path / "archive"
    assert main(["export-archive", "--history", str(history), "--out", str(archive)]) == 0
    restored = tmp_path / "restored"
    assert main(["restore-archive", "--archive", str(archive), "--history", str(restored)]) == 0


def shutil_copytree_filtered(source: Path, destination: Path, *, skip: set[str]) -> None:
    for member in source.rglob("*"):
        relative = member.relative_to(source)
        if relative.parts[0] in skip:
            continue
        target = destination / relative
        if member.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(member.read_bytes())


def test_non_active_or_case_failed_rows_never_qualify() -> None:
    """F2: lifecycle-excluded cases cannot feed a reference even when all
    three physical attempts passed."""
    for status in ("probation", "quarantined", "retired"):
        row = _case_row("respond-once", HASH_ONE, [_attempt(i) for i in (1, 2, 3)], status=status)
        payload = _join([("core-confidence", _report(row))])
        case = payload["cases"]["core-confidence/respond-once"]
        assert case["qualified"] is False
        assert case["metrics"] == {}
        assert eligible_cohorts(payload) == []
    failed = _case_row("respond-once", HASH_ONE, [_attempt(i) for i in (1, 2, 3)], verdict="FAIL")
    payload = _join([("core-confidence", _report(failed))])
    case = payload["cases"]["core-confidence/respond-once"]
    assert case["state"] == "FAIL"
    assert case["qualified"] is False


def test_join_authenticates_report_run_identity_and_tier() -> None:
    """F3: a report from another run/attempt or tier of the same commit is foreign."""
    foreign_run = _report(_green_case())
    foreign_run["run_id"] = "actions-9-2"
    with pytest.raises(MetricsError, match="stale measurement report identity"):
        _join([("core-confidence", foreign_run)])
    foreign_tier = _report(_green_case())
    foreign_tier["tier"] = "nightly"
    with pytest.raises(MetricsError, match="stale measurement report identity"):
        _join([("core-confidence", foreign_tier)])


def test_per_case_judge_pins_validate_when_run_judge_unpinned() -> None:
    """F6: multi-case judged reports carry per-case rubric pins; each case is
    authenticated independently instead of being read as 'no judge'."""
    judged_pin_one = {**_pin(HASH_ONE), "judge_model": "judge-A", "rubric_version": "rubric-A"}
    judged_pin_two = {**_pin(HASH_TWO), "judge_model": "judge-A", "rubric_version": "rubric-A"}
    run_pin = {**judged_pin_one, "case_hash": None, "judge_model": None, "rubric_version": None}
    report = _report(_green_case("one", HASH_ONE), _green_case("two", HASH_TWO))
    report["evidence_pin"] = run_pin
    report["cases"][0]["evidence_pin"] = judged_pin_one
    report["cases"][1]["evidence_pin"] = judged_pin_two
    payload = _join([("core-confidence", report)])
    validate_measurement_payload(payload)
    one = payload["cases"]["core-confidence/one"]
    assert one["pins"]["rubric_revision"] == "rubric-A"
    assert len(eligible_cohorts(payload)) == 2
    # A case whose own judge pin is partial is refused even unpinned at run level.
    bad = _report(_green_case("one", HASH_ONE))
    bad["evidence_pin"] = run_pin
    partial = {**judged_pin_one, "rubric_version": None}
    bad["cases"][0]["evidence_pin"] = partial
    with pytest.raises(MetricsError, match="partial judge/rubric pin"):
        _join([("core-confidence", bad)])


def test_unknown_cost_or_wall_stays_unknown_in_totals() -> None:
    """F5: any attempt with unknown cost/wall makes the class total unknown,
    never a silent partial sum."""
    attempts = [
        _attempt(1),
        _attempt(2, cost_usd=None),
        _attempt(3),
    ]
    payload = _join([("core-confidence", _report(_case_row("respond-once", HASH_ONE, attempts)))])
    case = payload["cases"]["core-confidence/respond-once"]
    assert case["totals"]["cost_usd"] is None
    assert case["totals"]["wall_seconds"] == pytest.approx(6.0)
    # Counters stay exact: every attempt reported them.
    assert case["totals"]["model_calls"] == 3
    validate_measurement_payload(payload)
    # The partially observed cost also keeps the cohort median absent.
    assert "cost_usd" not in case["metrics"]


def test_validate_rejects_forged_metrics_and_overhead() -> None:
    """F1: a caller-supplied payload cannot claim medians its ledger does not
    support, and overhead must reconcile like product totals."""
    payload = _join([("core-confidence", _report(_green_case()))])
    key = "core-confidence/respond-once"
    forged_metrics = deepcopy(payload)
    forged_metrics["cases"][key]["metrics"]["input_tokens"] = 0
    with pytest.raises(MetricsError, match="metrics disagree"):
        validate_measurement_payload(forged_metrics)
    forged_overhead = deepcopy(payload)
    forged_overhead["cases"][key]["overhead"] = {
        "state": "MEASURED",
        "totals": {
            "judge": {"attempts": 1, "cost_usd": 99.0},
            "ci": {"attempts": 0},
        },
    }
    with pytest.raises(MetricsError, match="overhead disagrees"):
        validate_measurement_payload(forged_overhead)


def test_validate_rejects_duplicate_attempt_slots() -> None:
    """F7: the re-validation path must refuse what the join refuses."""
    payload = _join([("core-confidence", _report(_green_case()))])
    key = "core-confidence/respond-once"
    duplicate = deepcopy(payload)
    duplicate["cases"][key]["physical_attempts"].append(
        deepcopy(duplicate["cases"][key]["physical_attempts"][0])
    )
    with pytest.raises(MetricsError, match="duplicate or invalid physical attempt"):
        validate_measurement_payload(duplicate)


def test_restore_refuses_symlinked_destination_subtree(tmp_path: Path) -> None:
    """F8: a symlinked records subtree or marker is never followed."""
    history = tmp_path / "history"
    _seed_history(history, tmp_path)
    archive = tmp_path / "archive"
    export_history_archive(history, archive)
    trapped = tmp_path / "trapped"
    trapped.mkdir()
    destination = tmp_path / "restore-target"
    (destination / "records").mkdir(parents=True)
    secret = tmp_path / "outside.txt"
    secret.write_text("outside the history", encoding="utf-8")
    (destination / "records" / "evil.json").symlink_to(secret)
    with pytest.raises(MetricsError, match="unsafe metric history restore path"):
        restore_history_archive(archive, destination)
    # A broken symlink marker is caught too, even though exists() is False.
    other = tmp_path / "restore-other"
    other.mkdir()
    (other / ".actions-workflow.json").symlink_to(tmp_path / "missing-target.json")
    with pytest.raises(MetricsError, match="unsafe metric history restore path"):
        restore_history_archive(archive, other)


def test_unexecuted_non_active_case_is_skipped_not_blocking() -> None:
    """F9: an unexecuted probation/quarantined/retired case has no physical
    usage and cannot qualify; it must not block the cases that did execute."""
    idle = _case_row("idle-case", HASH_TWO, [], status="probation")
    executed = _green_case("respond-once", HASH_ONE)
    payload = _join([("core-confidence", _report(idle, executed))])
    assert list(payload["cases"]) == ["core-confidence/respond-once"]
    validate_measurement_payload(payload)
    # An active case with no physical attempts is incomplete: refused.
    empty_active = _case_row("empty-active", HASH_TWO, [])
    with pytest.raises(MetricsError, match="no physical attempt evidence"):
        _join([("core-confidence", _report(empty_active))])


def test_validate_rejects_forged_hard_invariants_and_case_state() -> None:
    """F10/F13: hard invariants are recomputed from the ledger's own rows;
    the case state is the vote layer's correctness verdict (a weekly 2-of-3
    PASS legitimately carries a FAIL row), shape-checked only, because the
    qualification gate recomputes repeat structure from the ledger."""
    payload = _join([("core-confidence", _report(_green_case()))])
    key = "core-confidence/respond-once"
    forged_hard = deepcopy(payload)
    forged_hard["cases"][key]["physical_attempts"][0]["hard_failure"] = True
    with pytest.raises(MetricsError, match="hard invariants disagree"):
        validate_measurement_payload(forged_hard)
    forged_state = deepcopy(payload)
    forged_state["cases"][key]["state"] = "bogus"
    with pytest.raises(MetricsError, match="unknown case state"):
        validate_measurement_payload(forged_state)
    # A legitimate weekly 2-of-3 case: one planned FAIL row, verdict PASS.
    majority = _case_row(
        "respond-once",
        HASH_ONE,
        [_attempt(1), _attempt(2, verdict="FAIL"), _attempt(3)],
    )
    payload = _join([("core-confidence", _report(majority))])
    validate_measurement_payload(payload)
    case = payload["cases"]["core-confidence/respond-once"]
    assert case["state"] == "PASS"
    assert case["qualified"] is False  # the failed repeat breaks the cohort
    # A truncated two-attempt case with a BLOCKED verdict is ledger-accounted.
    truncated = _case_row(
        "respond-once",
        HASH_ONE,
        [_attempt(1), _attempt(2)],
        verdict="BLOCKED",
    )
    payload = _join([("core-confidence", _report(truncated))])
    validate_measurement_payload(payload)
    # A retry carrying a hard failure vetoes qualification at join time.
    retry_hard = _case_row(
        "respond-once",
        HASH_ONE,
        [
            _attempt(1),
            _attempt(2),
            _attempt(3),
            {**_attempt(2, retry=1, usage_class="judge"), "hard_failure": True},
        ],
    )
    payload = _join([("core-confidence", _report(retry_hard))])
    case = payload["cases"]["core-confidence/respond-once"]
    assert case["hard_invariants"] == "FAIL"
    assert case["qualified"] is False


def test_validate_handles_missing_ledger_keys_without_keyerror() -> None:
    """F11: a hand-edited row missing a key is refused with a bounded
    MetricsError, never a raw KeyError from the totals pass."""
    payload = _join([("core-confidence", _report(_green_case()))])
    key = "core-confidence/respond-once"
    broken = deepcopy(payload)
    row = broken["cases"][key]["physical_attempts"][0]
    del row["cost_usd"]
    # Declared totals still claim the forged sums: the totals reconciliation
    # must raise MetricsError, not KeyError.
    with pytest.raises(MetricsError, match="totals disagree"):
        validate_measurement_payload(broken)
    # With totals recomputed to the same unknown-aware semantics it validates.
    row["cost_usd"] = None
    totals = broken["cases"][key]["totals"]
    totals["cost_usd"] = None
    broken["cases"][key]["metrics"].pop("cost_usd", None)
    broken["cases"][key]["qualified"] = True  # cost is not a required measurement
    validate_measurement_payload(broken)


def test_empty_attempt_skip_still_authenticates_status_and_hash() -> None:
    """F14: the unexecuted-case skip applies only to known non-active
    statuses, and the skipped case's identity is still authenticated."""
    idle = _case_row("idle-case", HASH_TWO, [], status="probation")
    executed = _green_case("respond-once", HASH_ONE)
    payload = _join([("core-confidence", _report(idle, executed))])
    assert list(payload["cases"]) == ["core-confidence/respond-once"]
    bogus = {**_case_row("bogus-case", "e" * 64, []), "status": "bogus"}
    with pytest.raises(MetricsError, match="unknown case status"):
        _join([("core-confidence", _report(bogus, executed))])
    no_status = _case_row("nostatus-case", "e" * 64, [])
    del no_status["status"]
    with pytest.raises(MetricsError, match="unknown case status"):
        _join([("core-confidence", _report(no_status, executed))])
    reused = _case_row("reused-hash", HASH_ONE, [], status="retired")
    with pytest.raises(MetricsError, match="reuses one case hash"):
        _join([("core-confidence", _report(executed, reused))])


def test_join_screens_secret_shaped_scenario_and_case_ids() -> None:
    """F15: token-shaped identities are refused here exactly as the green
    envelope refuses them; nothing secret reaches measurement.json."""
    with pytest.raises(MetricsError, match="unsafe scenario identity"):
        _join([("sk-" + "a" * 40, _report(_green_case()))])
    with pytest.raises(MetricsError, match="unsafe scenario identity"):
        _join([("core-Confidence!", _report(_green_case()))])
    bad_case = _case_row("sk-" + "a" * 40, "e" * 64, [_attempt(i) for i in (1, 2, 3)])
    with pytest.raises(MetricsError, match="unsafe case identity"):
        _join([("core-confidence", _report(bad_case))])


def test_join_authenticates_every_evidence_pin_sha() -> None:
    """F16: a cohort measured on one commit is never published as another
    commit's evidence, at report level or per case."""
    foreign_report = _report(_green_case())
    foreign_report["evidence_pin"]["sha"] = None
    with pytest.raises(MetricsError, match="report pin belongs to another commit"):
        _join([("core-confidence", foreign_report)])
    foreign_report = _report(_green_case())
    foreign_report["evidence_pin"]["sha"] = OTHER_SHA
    with pytest.raises(MetricsError, match="report pin belongs to another commit"):
        _join([("core-confidence", foreign_report)])
    foreign_case = _green_case()
    foreign_case["evidence_pin"]["sha"] = OTHER_SHA
    with pytest.raises(MetricsError, match="case pin belongs to another commit"):
        _join([("core-confidence", _report(foreign_case))])


def test_validate_rejects_known_cost_without_pinned_price() -> None:
    """F17: a re-staged payload cannot carry USD without the price-table pin
    the join makes mandatory."""
    payload = _join([("core-confidence", _report(_green_case()))])
    key = "core-confidence/respond-once"
    forged = deepcopy(payload)
    for row in forged["cases"][key]["physical_attempts"]:
        row["cost_usd"] = 1.23
        row["price_revision"] = None
    forged["price_revision"] = None
    forged["cases"][key]["pins"]["price_revision"] = "none"
    forged["cases"][key]["totals"]["cost_usd"] = 3.69
    forged["cases"][key]["metrics"]["cost_usd"] = 1.23
    with pytest.raises(MetricsError, match="missing_price_provenance"):
        validate_measurement_payload(forged)


def test_restore_refuses_preexisting_evidence_outside_the_archive(tmp_path: Path) -> None:
    """F18: a destination holding any file this archive does not contain is
    refused — never merged, and its receipt is never overwritten."""
    history = tmp_path / "history"
    _seed_history(history, tmp_path)
    archive = tmp_path / "archive"
    export_history_archive(history, archive)
    restored = tmp_path / "restored"
    restore_history_archive(archive, restored)
    receipt_before = (restored / ".archive-restore.json").read_bytes()
    stranger = tmp_path / "stranger-history"
    _seed_history(stranger, tmp_path, wall=9.9)
    foreign = next((stranger / "records").glob("*.json"))
    # An identity this archive does not contain: extra evidence, not a conflict.
    (restored / "records" / ("f" * 64 + ".json")).write_bytes(foreign.read_bytes())
    with pytest.raises(MetricsError, match="evidence outside this archive"):
        restore_history_archive(archive, restored)
    # Refused before any write: the receipt still attests the first archive.
    assert (restored / ".archive-restore.json").read_bytes() == receipt_before


def test_restore_rolls_back_when_a_member_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F20/F21: a mid-restore failure unlinks every newly published member,
    leaves no staged temp or receipt behind, and the destination stays
    retryable."""
    history = tmp_path / "history"
    _seed_history(history, tmp_path, runs=2)
    archive = tmp_path / "archive"
    export_history_archive(history, archive)
    restored = tmp_path / "restored"
    real_link = os.link
    calls = {"count": 0}

    def flaky_link(source: str, destination: str, *args: Any, **kwargs: Any) -> None:
        calls["count"] += 1
        if calls["count"] == 2:
            raise OSError(errno.EIO, "i/o error")
        real_link(source, destination, *args, **kwargs)

    monkeypatch.setattr(os, "link", flaky_link)
    with pytest.raises(OSError, match="i/o error"):
        restore_history_archive(archive, restored)
    records = restored / "records"
    published = list(records.glob("*.json")) if records.is_dir() else []
    assert published == []  # the first member was rolled back
    # Staged temporaries keep the member-name prefix in records/ and the
    # receipt prefix in the history root; none may survive a failed restore.
    leftover_members = (
        [f for f in records.iterdir() if f.name.startswith(".")] if records.is_dir() else []
    )
    assert leftover_members == []
    leftover_root = [f for f in restored.iterdir() if f.name.startswith(".")]
    assert leftover_root == []
    assert not (restored / ".archive-restore.json").exists()
    monkeypatch.undo()
    result = restore_history_archive(archive, restored)
    assert result["records"] == 2


def test_receipt_publish_never_truncates_the_previous_valid_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F22: a failed re-import keeps the previous valid receipt intact."""
    history = tmp_path / "history"
    _seed_history(history, tmp_path)
    archive = tmp_path / "archive"
    export_history_archive(history, archive)
    restored = tmp_path / "restored"
    restore_history_archive(archive, restored)
    receipt_before = (restored / ".archive-restore.json").read_bytes()

    def explode(source: str, destination: str) -> None:
        raise OSError(errno.ENOSPC, "no space")

    monkeypatch.setattr(os, "replace", explode)
    with pytest.raises(OSError, match="no space"):
        restore_history_archive(archive, restored)
    assert (restored / ".archive-restore.json").read_bytes() == receipt_before
    monkeypatch.undo()
    assert restore_history_archive(archive, restored)["records"] == 1
