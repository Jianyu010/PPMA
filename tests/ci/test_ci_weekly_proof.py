"""Offline failure-path tests for a completed, authenticated Weekly (#1284)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import textwrap
import unittest
import zipfile
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml  # type: ignore[import-untyped]

from scripts import ci_weekly_proof
from scripts.ci_weekly_proof import (
    ARTIFACTS,
    JOBS,
    WEEKLY_VERDICT_STEPS,
    _zip_json,
    inspect,
    write_proof_atomic,
)

A = "a" * 40
B = "b" * 40
REPO = "Jianyu010/PPMA"
RUN_ID = 72
ATTEMPT = 2


def zipped(members: dict[str, object]) -> bytes:
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, value in members.items():
            archive.writestr(path, json.dumps(value, sort_keys=True))
    return raw.getvalue()


ACTIVE = ("missions-delegation", "real-engine-request-to-review")
PROBATION = ("apps-sender-receiver-roundtrip", "receiver-only")


def attempt_rows(
    scenario_id: str, case_id: str, repeats: int, *, counts: bool, **extra: Any
) -> list[dict[str, Any]]:
    """One case's attempt rows, shaped exactly as the runner publishes them."""
    return [
        {
            "scenario_id": scenario_id,
            "case_id": case_id,
            "repeat": repeat,
            "retry": 0,
            "counts": counts,
            "state": "OBSERVED_PASS",
            **extra,
        }
        for repeat in range(1, repeats + 1)
    ]


def fake_data() -> tuple[
    dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], dict[int, bytes]
]:
    run = {
        "id": RUN_ID,
        "run_attempt": ATTEMPT,
        "name": "Cadence evidence (report-only)",
        "path": ".github/workflows/cadence-evidence.yml",
        "event": "schedule",
        "head_branch": "main",
        "head_sha": A,
        "head_repository": {"full_name": REPO},
        "status": "completed",
        "conclusion": "success",
    }
    jobs = []
    for name, steps in JOBS.items():
        steps_data = [
            {"name": step, "status": "completed", "conclusion": "success"} for step in steps
        ]
        jobs.append(
            {
                "name": name,
                "run_id": RUN_ID,
                "run_attempt": ATTEMPT,
                "status": "completed",
                "conclusion": "success",
                "steps": steps_data,
            }
        )

    night = {"state": "PASS", "sha": B, "run_id": 11, "attempt": 3}
    receipt = {
        "candidate_sha": B,
        "nightly_run_id": 11,
        "nightly_attempt": 3,
        "mode": "report-only; no promotion",
        "state": "BLOCKED",
        "weekly_checkpoint": "NOT_AUTHORIZED",
    }
    scenario = {
        "candidate_sha": B,
        "tier": "weekly",
        "state": "BLOCKED",
        "weekly_checkpoint": "NOT_AUTHORIZED",
        "backend": "fake",
        "repeats_per_case": 1,
        "planned_attempts": 2,
        "cases": [
            *attempt_rows(*ACTIVE, 1, counts=True),
            *attempt_rows(*PROBATION, 1, counts=False),
        ],
        "observed_calls_used": 0,
        "observed_calls_complete": True,
        "required_coverage_verdict": "PASS",
        "coverage_manifest_sha256": "d" * 64,
    }
    live_scenario = {
        **scenario,
        "backend": "openai-compat",
        "repeats_per_case": 3,
        "planned_attempts": 6,
        "environment_digest": "c" * 64,
        "environment_drift": False,
        "cases": [
            *attempt_rows(*ACTIVE, 3, counts=True),
            *attempt_rows(*PROBATION, 3, counts=False),
        ],
        # The lane publishes its own D4 summary; the proof re-derives it from the rows.
        "counted_cases": 1,
        "counted_passes": 1,
        "pass_rate": 1.0,
        "pass_rate_warning": False,
        "observed_calls_used": 6,
    }
    payloads: dict[str, dict[str, object]] = {
        "audit": {"audit.json": {"latest_proven_nightly": night}},
        "weekly": {
            "weekly-execution.json": receipt,
            "weekly-scenarios/scenario-execution.json": live_scenario,
        },
        "weekly_fake": {
            "weekly-fake-execution.json": receipt,
            "weekly-fake/scenario-execution.json": scenario,
        },
    }
    archives = {i: zipped(payloads[name]) for i, name in enumerate(ARTIFACTS, 1)}
    artifacts = []
    for i, name in enumerate(ARTIFACTS, 1):
        archive = archives[i]
        artifacts.append(
            {
                "id": i,
                "name": f"{ARTIFACTS[name][0]}-{RUN_ID}-{ATTEMPT}",
                "digest": "sha256:" + hashlib.sha256(archive).hexdigest(),
                "expired": False,
                "workflow_run": {"id": RUN_ID, "head_sha": A, "head_branch": "main"},
            }
        )
    return run, jobs, artifacts, archives


class MockGH:
    def __init__(self) -> None:
        self.run, self.jobs, self.artifacts, self.archives = fake_data()
        self.calls = 0
        self.recheck: dict[str, Any] | None = None

    def call(self, method: str, path: str) -> dict[str, Any]:
        assert method == "GET", "write attempted by read-only evidence collector"
        assert path == f"/actions/runs/{RUN_ID}"
        self.calls += 1
        return deepcopy(self.recheck if self.calls == 2 and self.recheck is not None else self.run)

    def pages(self, path: str, *, key: str, limit: int) -> list[dict[str, Any]]:
        assert limit <= 3
        if key == "jobs":
            assert path == f"/actions/runs/{RUN_ID}/attempts/{ATTEMPT}/jobs"
            return deepcopy(self.jobs)
        assert key == "artifacts"
        assert path == f"/actions/runs/{RUN_ID}/artifacts"
        return deepcopy(self.artifacts)

    def download(self, artifact_id: int) -> bytes:
        return self.archives[artifact_id]


def test_the_proof_pins_the_step_labels_the_workflow_really_uses() -> None:
    """A renamed step must fail here, not silently refuse every real Weekly lane (#1909)."""
    workflow = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / ".github/workflows/cadence-evidence.yml").read_text(
            encoding="utf-8"
        )
    )

    def step_names(job_name: str) -> set[str]:
        steps = workflow["jobs"][job_name]["steps"]
        return {step["name"] for step in steps if "name" in step}

    for job_name, required_steps in JOBS.items():
        assert set(required_steps) <= step_names(job_name), job_name
    assert set(WEEKLY_VERDICT_STEPS.values()) <= step_names("weekly")


class WeeklyProofTests(unittest.TestCase):
    def assess(self, gh: MockGH) -> dict[str, Any]:
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network")):
            return inspect(gh, gh.download, repo=REPO, run_id=RUN_ID, attempt=ATTEMPT, sha=A)

    @staticmethod
    def mutate(gh: MockGH, job: str, change: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        """Rewrite one authenticated artifact, including the digest that authenticates it."""
        index = list(ARTIFACTS).index(job) + 1
        with zipfile.ZipFile(io.BytesIO(gh.archives[index])) as source:
            payload = {name: json.loads(source.read(name)) for name in source.namelist()}
        gh.archives[index] = zipped(change(payload))
        gh.artifacts[index - 1]["digest"] = (
            "sha256:" + hashlib.sha256(gh.archives[index]).hexdigest()
        )

    def test_a_release_week_biweekly_receipt_is_provable(self) -> None:
        """#1284: the biweekly tier runs the same cases, so its receipt proves the same."""

        def retier(path: str, tier: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
            def change(payload: dict[str, Any]) -> dict[str, Any]:
                return {**payload, path: {**payload[path], "tier": tier}}

            return change

        gh = MockGH()
        for job, path in (
            ("weekly", "weekly-scenarios/scenario-execution.json"),
            ("weekly_fake", "weekly-fake/scenario-execution.json"),
        ):
            self.mutate(gh, job, retier(path, "biweekly"))
        assert self.assess(gh)["state"] == "OBSERVED_PASS"
        # Any tier the lane never runs stays refused.
        gh = MockGH()
        self.mutate(gh, "weekly", retier("weekly-scenarios/scenario-execution.json", "nightly"))
        assert self.assess(gh)["state"] == "BLOCKED"

    def test_a_pass_records_what_its_checkpoint_manifest_is_built_from(self) -> None:
        """#2100: the observer's PASS names the backend, version and model it froze."""

        def label(payload: dict[str, Any]) -> dict[str, Any]:
            path = "weekly-execution.json"
            item = {**payload[path], "version": "0.0.42", "model": "openai/gpt-5.1"}
            return {**payload, path: item}

        gh = MockGH()
        self.mutate(gh, "weekly", label)
        report = self.assess(gh)
        assert report["state"] == "OBSERVED_PASS", report
        assert report["weekly_backend"] == "openai-compat"
        assert report["weekly_version"] == "0.0.42"
        assert report["weekly_model"] == "openai/gpt-5.1"

    def test_a_late_veto_clears_the_manifest_inputs_but_keeps_its_reason(self) -> None:
        """A BLOCKED record freezes nothing, so it names no backend, version or model."""

        def veto(payload: dict[str, Any]) -> dict[str, Any]:
            path = "weekly-fake/scenario-execution.json"
            return {**payload, path: {**payload[path], "observed_calls_used": 1}}

        gh = MockGH()
        # The weekly artifact is read before weekly_fake: its labels must not survive the veto.
        self.mutate(gh, "weekly_fake", veto)
        report = self.assess(gh)
        assert report["state"] == "BLOCKED"
        assert report["reason"] == "weekly_fake: not a complete zero-call observation"
        assert report["weekly_backend"] is None
        assert report["weekly_version"] is None
        assert report["weekly_model"] is None

    def test_complete_evidence_is_observed_but_never_authorizes_tag(self) -> None:
        gh = MockGH()
        report = self.assess(gh)
        assert report["state"] == "OBSERVED_PASS", report
        assert report["source_sha"] == A
        assert report["proven_nightly_sha"] == B
        assert set(report["artifact_sha256"]) == set(ARTIFACTS)
        # The verdict is derived from the authenticated job steps and case rows.
        assert report["weekly_verdict"] == {
            "steps": {"scenarios": "success", "soak": "success", "live": "success"},
            "attempts": 6,
            "counted_attempts": 3,
        }
        # D4 reports the counted-case rate; nothing below two thirds is hidden.
        assert report["pass_rate"] == 1.0
        assert report["pass_rate_warning"] is False
        assert gh.calls == 2
        assert all(
            report[field] == "NOT_AUTHORIZED"
            for field in (
                "weekly_checkpoint",
                "latest_weekly_pass",
                "biweekly_candidate",
                "stable_release",
            )
        )

    def test_required_coverage_failure_or_blocked_refuses_observed_pass(self) -> None:
        """F1: Failing or blocked required coverage refuses OBSERVED_PASS."""
        for verdict in ("FAIL", "BLOCKED"):

            def set_coverage(payload: dict[str, Any], v: str = verdict) -> dict[str, Any]:
                path = "weekly-scenarios/scenario-execution.json"
                return {**payload, path: {**payload[path], "required_coverage_verdict": v}}

            gh = MockGH()
            self.mutate(gh, "weekly", set_coverage)
            report = self.assess(gh)
            assert report["state"] == verdict
            assert f"required coverage not verified (weekly: {verdict})" in report["reason"]

    def test_required_coverage_refused_on_either_lane(self) -> None:
        """F16/F17: the manifest spans lanes; a FAIL on the fake lane refuses too."""
        for job, path in (
            ("weekly", "weekly-scenarios/scenario-execution.json"),
            ("weekly_fake", "weekly-fake/scenario-execution.json"),
        ):
            for verdict in ("FAIL", "BLOCKED"):

                def set_coverage(
                    payload: dict[str, Any], p: str = path, v: str = verdict
                ) -> dict[str, Any]:
                    return {**payload, p: {**payload[p], "required_coverage_verdict": v}}

                gh = MockGH()
                self.mutate(gh, job, set_coverage)
                report = self.assess(gh)
                assert report["state"] == verdict, (job, verdict, report["reason"])
                assert f"required coverage not verified ({job}: {verdict})" in report["reason"]
                # F35: a refused lane never carries the full-cadence contract.
                assert report["full_cadence_contract"] == "NOT_AUTHORIZED"

    def test_full_cadence_contract_requires_both_lanes_even_with_other_proofs(self) -> None:
        """F35: live recovery/performance PASS on one SHA is not full without the fake lane."""

        def complete_live(payload: dict[str, Any]) -> dict[str, Any]:
            path = "weekly-scenarios/scenario-execution.json"
            return {
                **payload,
                path: {
                    **payload[path],
                    "recovery_verdict": "PASS",
                    "performance_verdict": "PASS",
                    "recovery_sha": B,
                    "performance_sha": B,
                },
            }

        for verdict in ("FAIL", "BLOCKED"):

            def fail_fake(payload: dict[str, Any], v: str = verdict) -> dict[str, Any]:
                path = "weekly-fake/scenario-execution.json"
                return {**payload, path: {**payload[path], "required_coverage_verdict": v}}

            gh = MockGH()
            self.mutate(gh, "weekly", complete_live)
            self.mutate(gh, "weekly_fake", fail_fake)
            report = self.assess(gh)
            assert report["state"] == verdict
            assert report["full_cadence_contract"] == "NOT_AUTHORIZED"

        # Both lanes green with the same-SHA recovery/performance proofs: still not a
        # release authorization, but the contract is reported complete.
        gh = MockGH()
        self.mutate(gh, "weekly", complete_live)
        report = self.assess(gh)
        assert report["state"] == "OBSERVED_PASS", report
        assert report["full_cadence_contract"] == "PASS"

    def test_missing_required_coverage_evidence_refuses_observed_pass(self) -> None:
        """F17: an absent or null verdict is missing evidence, never OBSERVED_PASS."""
        for missing in (None,):
            for job, path in (
                ("weekly", "weekly-scenarios/scenario-execution.json"),
                ("weekly_fake", "weekly-fake/scenario-execution.json"),
            ):

                def drop(
                    payload: dict[str, Any], p: str = path, m: Any = missing
                ) -> dict[str, Any]:
                    item = {**payload[p]}
                    item["required_coverage_verdict"] = m
                    return {**payload, p: item}

                gh = MockGH()
                self.mutate(gh, job, drop)
                report = self.assess(gh)
                assert report["state"] == "BLOCKED"
                assert f"required coverage not verified ({job}: missing)" in report["reason"]
                # F28: a non-PASS names no counted-case verdict, so the weekly-proof
                # fallback keeps this receipt and its reason.
                assert report["weekly_verdict"] is None

    def test_recovery_and_performance_on_different_commits_blocks_full_contract(self) -> None:
        """F3: full_cadence_contract requires recovery and performance on the same commit."""

        def set_split_shas(payload: dict[str, Any]) -> dict[str, Any]:
            path = "weekly-scenarios/scenario-execution.json"
            return {
                **payload,
                path: {
                    **payload[path],
                    "recovery_sha": A,
                    "performance_sha": B,
                    "required_coverage_verdict": "PASS",
                    "recovery_verdict": "PASS",
                    "performance_verdict": "PASS",
                },
            }

        gh = MockGH()
        self.mutate(gh, "weekly", set_split_shas)
        report = self.assess(gh)
        assert report["full_cadence_contract"] == "NOT_AUTHORIZED"

    def test_red_weekly_or_skipped_fake_cannot_count_as_complete(self) -> None:
        for state in ("failure", "cancelled", "skipped"):
            gh = MockGH()
            gh.run["conclusion"] = state
            assert self.assess(gh)["state"] != "OBSERVED_PASS"
        gh = MockGH()
        gh.jobs[2]["conclusion"] = "skipped"
        assert self.assess(gh)["state"] == "BLOCKED"

    def test_a_renamed_step_is_never_read_as_proven(self) -> None:
        """The fake lane's real label carries a suffix; a shortened one is a different step."""
        gh = MockGH()
        gh.jobs[2]["steps"][-1]["name"] = "Publish redacted fake observations"
        report = self.assess(gh)
        assert report["state"] == "BLOCKED"
        assert "mandatory step not proven" in report["reason"]

    def test_missing_step_and_partial_scenario_never_pass(self) -> None:
        gh = MockGH()
        gh.jobs[1]["steps"][1]["conclusion"] = "skipped"
        assert self.assess(gh)["state"] == "BLOCKED"
        gh = MockGH()
        # Simulates uploaded full-weekly receipt without a single real case attempt.
        with zipfile.ZipFile(io.BytesIO(gh.archives[2])) as source:
            payload = {name: json.loads(source.read(name)) for name in source.namelist()}
        payload["weekly-scenarios/scenario-execution.json"]["cases"] = []
        gh.archives[2] = zipped(payload)
        gh.artifacts[1]["digest"] = "sha256:" + hashlib.sha256(gh.archives[2]).hexdigest()
        assert self.assess(gh)["state"] == "BLOCKED"

    def test_probation_only_or_unlabelled_case_rows_never_count(self) -> None:
        """D4/F1: a lane of probation cases runs but cannot authorize a checkpoint."""

        def probation(live: dict[str, Any]) -> dict[str, Any]:
            return {
                **live,
                "cases": [dict(row, counts=False) for row in live["cases"]],
                "counted_cases": 0,
                "counted_passes": 0,
                "pass_rate": None,
                "pass_rate_warning": False,
            }

        def unlabelled(live: dict[str, Any]) -> dict[str, Any]:
            return {
                **live,
                "cases": [
                    {key: value for key, value in row.items() if key != "counts"}
                    for row in live["cases"]
                ],
            }

        expected = {
            probation: "weekly: no counted (active) case passed",
            unlabelled: "weekly: complete scenario attempts not proven",
        }
        for mutation, reason in expected.items():
            gh = MockGH()
            with zipfile.ZipFile(io.BytesIO(gh.archives[2])) as source:
                payload = {name: json.loads(source.read(name)) for name in source.namelist()}
            key = "weekly-scenarios/scenario-execution.json"
            payload[key] = mutation(payload[key])
            gh.archives[2] = zipped(payload)
            gh.artifacts[1]["digest"] = "sha256:" + hashlib.sha256(gh.archives[2]).hexdigest()
            with self.subTest(mutation=mutation.__name__):
                report = self.assess(gh)
                assert report["state"] == "BLOCKED"
                assert report["reason"] == reason
                assert report["pass_rate"] is None

    def test_probation_hard_failure_is_named_when_no_active_case_passes(self) -> None:
        """#1922: an uncounted hard failure must not disappear behind the active-case veto."""
        gh = MockGH()

        def change(payload: dict[str, Any]) -> dict[str, Any]:
            live = payload["weekly-scenarios/scenario-execution.json"]
            live["cases"] = [dict(row, counts=False) for row in live["cases"]]
            live["cases"][4].update(state="FAIL", hard_invariant_failed=True)
            live.update(counted_cases=0, counted_passes=0, pass_rate=None, pass_rate_warning=False)
            return payload

        self.mutate(gh, "weekly", change)
        report = self.assess(gh)
        assert report["state"] == "BLOCKED"
        assert report["weekly_checkpoint"] == "NOT_AUTHORIZED"
        assert report["reason"] == (
            "weekly: no counted (active) case passed"
            " (apps-sender-receiver-roundtrip/receiver-only 2/3 hard)"
            "; 1 hard-invariant failure(s)"
        )

    def test_counted_failure_precedes_three_probation_failures_in_bounded_reason(self) -> None:
        """F2: a three-name receipt must not hide the active failure behind probation."""
        gh = MockGH()

        def change(payload: dict[str, Any]) -> dict[str, Any]:
            live = payload["weekly-scenarios/scenario-execution.json"]
            rows: list[dict[str, Any]] = []
            for index in range(3):
                probation = attempt_rows(
                    "apps-sender-receiver-roundtrip",
                    f"probation-{index}",
                    3,
                    counts=False,
                )
                for row in probation[:2]:
                    row["state"] = "FAIL"
                rows.extend(probation)
            active = attempt_rows(*ACTIVE, 3, counts=True)
            for row in active[:2]:
                row["state"] = "FAIL"
            # Source order puts three probation failures before the only active
            # failure. The bounded diagnostic must name the active failure first.
            live["cases"] = [*rows, *active]
            live.update(
                planned_attempts=12,
                observed_calls_used=12,
                counted_cases=1,
                counted_passes=0,
                pass_rate=0.0,
                pass_rate_warning=True,
            )
            return payload

        self.mutate(gh, "weekly", change)
        report = self.assess(gh)
        assert report["state"] == "BLOCKED"
        assert report["weekly_checkpoint"] == "NOT_AUTHORIZED"
        assert report["reason"].startswith(
            "weekly: no counted (active) case passed"
            " (missions-delegation/real-engine-request-to-review 1/3"
        )

    def test_probation_hard_failure_survives_bounded_three_name_limit(self) -> None:
        """F3: a fourth probation hard failure must remain visible in the reason."""
        gh = MockGH()

        def change(payload: dict[str, Any]) -> dict[str, Any]:
            live = payload["weekly-scenarios/scenario-execution.json"]
            rows: list[dict[str, Any]] = []
            for index in range(3):
                active = attempt_rows("missions-delegation", f"active-{index}", 3, counts=True)
                for row in active[:2]:
                    row["state"] = "FAIL"
                rows.extend(active)
            probation = attempt_rows(
                "apps-sender-receiver-roundtrip", "probation-hard", 3, counts=False
            )
            probation[0]["hard_invariant_failed"] = True
            live["cases"] = [*rows, *probation]
            live.update(
                planned_attempts=12,
                observed_calls_used=12,
                counted_cases=3,
                counted_passes=0,
                pass_rate=0.0,
                pass_rate_warning=True,
            )
            return payload

        self.mutate(gh, "weekly", change)
        report = self.assess(gh)
        assert report["state"] == "BLOCKED"
        assert report["weekly_checkpoint"] == "NOT_AUTHORIZED"
        assert "probation-hard" not in report["reason"]
        assert report["reason"].endswith("; 1 hard-invariant failure(s)")

    def test_weekly_failure_summary_includes_bounded_timing(self) -> None:
        """The operator can distinguish a timeout from a quick assertion failure."""
        workflow_path = (
            Path(__file__).resolve().parents[2] / ".github/workflows/cadence-evidence.yml"
        )
        workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
        receipt = next(
            step["run"]
            for step in workflow["jobs"]["weekly"]["steps"]
            if step.get("name") == "Write redacted SHA-bound execution receipt"
        )
        assert "def seconds(value):" in receipt
        assert 'seconds(cause["wall_seconds"])' in receipt
        assert 'seconds(cause["cpu_active_seconds"])' in receipt
        assert "0 <= value < 10000000" in receipt

    def test_an_empty_or_truncated_lane_is_never_a_complete_observation(self) -> None:
        """F1: missing rows are missing evidence, not a vacuous ``all()`` pass."""

        def empty_fake(payload: dict[str, Any]) -> dict[str, Any]:
            fake = payload["weekly-fake/scenario-execution.json"]
            fake["cases"] = []
            fake["planned_attempts"] = 0
            return payload

        def truncated_weekly(payload: dict[str, Any]) -> dict[str, Any]:
            # The probation case's rows vanish and the counted summary still looks right.
            live = payload["weekly-scenarios/scenario-execution.json"]
            live["cases"] = live["cases"][:3]
            return payload

        for job, change in (("weekly_fake", empty_fake), ("weekly", truncated_weekly)):
            gh = MockGH()
            self.mutate(gh, job, change)
            with self.subTest(job=job):
                report = self.assess(gh)
                assert report["state"] == "BLOCKED"
                assert report["reason"] == f"{job}: complete scenario attempts not proven"

    def test_the_weekly_bar_is_a_rate_not_every_repeat(self) -> None:
        """D4: one red repeat costs its own sample, not the counted case's pass."""
        gh = MockGH()
        with zipfile.ZipFile(io.BytesIO(gh.archives[2])) as source:
            payload = {name: json.loads(source.read(name)) for name in source.namelist()}
        key = "weekly-scenarios/scenario-execution.json"
        live = payload[key]
        live["cases"][2]["state"] = "FAIL"
        gh.archives[2] = zipped(payload)
        gh.artifacts[1]["digest"] = "sha256:" + hashlib.sha256(gh.archives[2]).hexdigest()
        report = self.assess(gh)
        assert report["state"] == "OBSERVED_PASS", report
        assert report["pass_rate"] == 1.0
        assert report["weekly_verdict"]["counted_attempts"] == 3

    def test_a_counted_case_that_fails_two_repeats_never_passes(self) -> None:
        gh = MockGH()
        with zipfile.ZipFile(io.BytesIO(gh.archives[2])) as source:
            payload = {name: json.loads(source.read(name)) for name in source.namelist()}
        key = "weekly-scenarios/scenario-execution.json"
        live = payload[key]
        live["cases"][1]["state"] = "FAIL"
        live["cases"][2]["state"] = "FAIL"
        live["counted_passes"] = 0
        live["pass_rate"] = 0.0
        live["pass_rate_warning"] = True
        gh.archives[2] = zipped(payload)
        gh.artifacts[1]["digest"] = "sha256:" + hashlib.sha256(gh.archives[2]).hexdigest()
        report = self.assess(gh)
        assert report["state"] == "BLOCKED"
        # #1922: the veto names the case and its own count, not only the rule it broke.
        assert report["reason"] == (
            "weekly: no counted (active) case passed"
            " (missions-delegation/real-engine-request-to-review 1/3)"
        )

    def test_a_counted_pass_carrying_a_hard_failure_is_no_counted_pass(self) -> None:
        """§13: two green repeats do not outvote a hard-invariant failure on the third."""
        gh = MockGH()
        with zipfile.ZipFile(io.BytesIO(gh.archives[2])) as source:
            payload = {name: json.loads(source.read(name)) for name in source.namelist()}
        key = "weekly-scenarios/scenario-execution.json"
        live = payload[key]
        live["cases"][2].update(state="FAIL", hard_invariant_failed=True)
        live["counted_passes"] = 0
        live["pass_rate"] = 0.0
        live["pass_rate_warning"] = True
        gh.archives[2] = zipped(payload)
        gh.artifacts[1]["digest"] = "sha256:" + hashlib.sha256(gh.archives[2]).hexdigest()
        report = self.assess(gh)
        assert report["state"] == "BLOCKED"
        assert report["reason"] == (
            "weekly: no counted (active) case passed"
            " (missions-delegation/real-engine-request-to-review 2/3 hard)"
            "; 1 hard-invariant failure(s)"
        )

    def test_a_probation_hard_failure_still_refuses_the_checkpoint(self) -> None:
        """§13.1: a counted PASS plus any hard-invariant failure allows no checkpoint."""
        gh = MockGH()
        with zipfile.ZipFile(io.BytesIO(gh.archives[2])) as source:
            payload = {name: json.loads(source.read(name)) for name in source.namelist()}
        live = payload["weekly-scenarios/scenario-execution.json"]
        # The probation case's second repeat hard-fails; the counted case and the reported
        # rate stay green, so only the run-wide veto can refuse this lane.
        live["cases"][4].update(state="FAIL", hard_invariant_failed=True)
        gh.archives[2] = zipped(payload)
        gh.artifacts[1]["digest"] = "sha256:" + hashlib.sha256(gh.archives[2]).hexdigest()
        report = self.assess(gh)
        assert report["state"] == "BLOCKED"
        assert report["reason"] == (
            "weekly: a hard invariant failed; no checkpoint"
            " (apps-sender-receiver-roundtrip/receiver-only 2/3 hard)"
        )

    def test_a_rate_below_two_thirds_is_reported_with_a_warning(self) -> None:
        """D4 reports the rate and warns below 2/3; the counted pass still stands."""
        gh = MockGH()
        with zipfile.ZipFile(io.BytesIO(gh.archives[2])) as source:
            payload = {name: json.loads(source.read(name)) for name in source.namelist()}
        key = "weekly-scenarios/scenario-execution.json"
        live = payload[key]
        second = ("core-confidence", "clear-command")
        live["cases"] += attempt_rows(*second, 3, counts=True)
        live["cases"][6]["state"] = "FAIL"
        live["cases"][7]["state"] = "FAIL"
        live["planned_attempts"] = 9
        live["counted_cases"] = 2
        live["counted_passes"] = 1
        live["pass_rate"] = 0.5
        live["pass_rate_warning"] = True
        gh.archives[2] = zipped(payload)
        gh.artifacts[1]["digest"] = "sha256:" + hashlib.sha256(gh.archives[2]).hexdigest()
        report = self.assess(gh)
        assert report["state"] == "OBSERVED_PASS", report
        assert report["pass_rate"] == 0.5
        assert report["pass_rate_warning"] is True

    def test_duplicated_repeats_or_a_rosy_rate_are_refused(self) -> None:
        def duplicated(live: dict[str, Any]) -> dict[str, Any]:
            live["cases"][2]["repeat"] = 2
            return live

        def rosy(live: dict[str, Any]) -> dict[str, Any]:
            live["counted_passes"] = 0
            live["pass_rate"] = 0.0
            live["pass_rate_warning"] = True
            return live

        expected = {
            duplicated: "weekly: complete scenario attempts not proven",
            rosy: "weekly: reported rate disagrees with its own rows",
        }
        for mutation, reason in expected.items():
            gh = MockGH()
            with zipfile.ZipFile(io.BytesIO(gh.archives[2])) as source:
                payload = {name: json.loads(source.read(name)) for name in source.namelist()}
            key = "weekly-scenarios/scenario-execution.json"
            payload[key] = mutation(payload[key])
            gh.archives[2] = zipped(payload)
            gh.artifacts[1]["digest"] = "sha256:" + hashlib.sha256(gh.archives[2]).hexdigest()
            with self.subTest(mutation=mutation.__name__):
                report = self.assess(gh)
                assert report["state"] == "BLOCKED"
                assert report["reason"] == reason

    def test_candidate_must_match_the_authenticated_nightly_not_workflow_main(self) -> None:
        gh = MockGH()
        assert self.assess(gh)["state"] == "OBSERVED_PASS"
        with zipfile.ZipFile(io.BytesIO(gh.archives[2])) as source:
            payload = {name: json.loads(source.read(name)) for name in source.namelist()}
        payload["weekly-execution.json"]["candidate_sha"] = A
        gh.archives[2] = zipped(payload)
        gh.artifacts[1]["digest"] = "sha256:" + hashlib.sha256(gh.archives[2]).hexdigest()
        assert self.assess(gh)["state"] == "BLOCKED"

    def test_wrong_sha_source_or_run_identity_blocked(self) -> None:
        gh = MockGH()
        gh.run["head_sha"] = B
        assert self.assess(gh)["state"] == "BLOCKED"
        gh = MockGH()
        gh.run["head_repository"]["full_name"] = "fork/PPMA"
        assert self.assess(gh)["state"] == "BLOCKED"
        gh = MockGH()
        gh.jobs[0]["run_attempt"] = 1
        assert self.assess(gh)["state"] == "BLOCKED"

    def test_new_attempt_between_reads_is_blocked(self) -> None:
        gh = MockGH()
        gh.recheck = dict(gh.run, run_attempt=ATTEMPT + 1)
        assert self.assess(gh)["state"] == "BLOCKED"

    def test_missing_expired_duplicate_or_tampered_zip_blocked(self) -> None:
        for case in ("missing", "expired", "duplicate", "tampered", "digest_missing"):
            gh = MockGH()
            if case == "missing":
                gh.artifacts.pop()
            elif case == "expired":
                gh.artifacts[1]["expired"] = True
            elif case == "duplicate":
                gh.artifacts.append(deepcopy(gh.artifacts[1]))
            elif case == "tampered":
                gh.archives[2] = b"fake-zipped-bytes"
            else:
                gh.artifacts[1]["digest"] = None
            with self.subTest(case=case):
                assert self.assess(gh)["state"] == "BLOCKED"

    def test_untrusted_claim_to_promote_does_not_count_as_receipt(self) -> None:
        gh = MockGH()
        with zipfile.ZipFile(io.BytesIO(gh.archives[2])) as source:
            payload = {name: json.loads(source.read(name)) for name in source.namelist()}
        payload["weekly-execution.json"]["weekly_checkpoint"] = "weekly-2026-10-27"
        gh.archives[2] = zipped(payload)
        gh.artifacts[1]["digest"] = "sha256:" + hashlib.sha256(gh.archives[2]).hexdigest()
        assert self.assess(gh)["state"] == "BLOCKED"

    def test_fake_only_weekly_receipt_cannot_masquerade_as_real_lane(self) -> None:
        for forged_backend, forged_calls in (
            ("fake", 3),
            (None, 3),
            ("openai-compat", 0),
        ):
            gh = MockGH()
            with zipfile.ZipFile(io.BytesIO(gh.archives[2])) as source:
                payload = {name: json.loads(source.read(name)) for name in source.namelist()}
            scenario = payload["weekly-scenarios/scenario-execution.json"]
            scenario["backend"] = forged_backend
            scenario["observed_calls_used"] = forged_calls
            gh.archives[2] = zipped(payload)
            gh.artifacts[1]["digest"] = "sha256:" + hashlib.sha256(gh.archives[2]).hexdigest()
            with self.subTest(backend=forged_backend, calls=forged_calls):
                assert self.assess(gh)["state"] == "BLOCKED"

    def test_fake_paid_call_cannot_pass(self) -> None:
        gh = MockGH()
        with zipfile.ZipFile(io.BytesIO(gh.archives[3])) as source:
            payload = {name: json.loads(source.read(name)) for name in source.namelist()}
        payload["weekly-fake/scenario-execution.json"]["observed_calls_used"] = 1
        gh.archives[3] = zipped(payload)
        gh.artifacts[2]["digest"] = "sha256:" + hashlib.sha256(gh.archives[3]).hexdigest()
        assert self.assess(gh)["state"] == "BLOCKED"

    def test_zip_traversal_and_duplicate_are_rejected(self) -> None:
        for unsafe in ("../secrets.json", "/absolute", "C:evil", "a\\\\b", "./x"):
            with (
                self.subTest(unsafe=unsafe),
                pytest.raises(ValueError, match="unsafe artifact member"),
            ):
                _zip_json(
                    zipped({"audit.json": {"ok": True}, unsafe: {"secret": False}}),
                    "audit.json",
                )

    def test_bad_run_attempt_and_input_sha_block(self) -> None:
        gh = MockGH()
        for kwargs in ({"attempt": True}, {"run_id": 0}, {"sha": B}):
            with self.subTest(kwargs=kwargs):
                options: dict[str, Any] = {
                    "repo": REPO,
                    "run_id": RUN_ID,
                    "attempt": ATTEMPT,
                    "sha": A,
                }
                options.update(kwargs)
                report = inspect(gh, gh.download, **options)
                assert report["state"] == "BLOCKED"


class WeeklyReceiptTests(unittest.TestCase):
    """The observer must upload a well-typed BLOCKED result on failure."""

    def test_atomic_publication_never_leaves_a_truncated_proof(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "result" / "proof.json"
            write_proof_atomic(target, {"state": "BLOCKED"})
            assert json.loads(target.read_text(encoding="utf-8")) == {"state": "BLOCKED"}
            with (
                patch("scripts.ci_weekly_proof.os.replace", side_effect=OSError("no rename")),
                pytest.raises(OSError, match="no rename"),
            ):
                write_proof_atomic(target, {"state": "OBSERVED_PASS"})
            assert json.loads(target.read_text(encoding="utf-8")) == {"state": "BLOCKED"}
            assert list(target.parent.iterdir()) == [target]

    @staticmethod
    def fallback(initial: str | None, *, outcome: str) -> dict[str, Any]:
        workflow = (
            Path(__file__).resolve().parents[2] / ".github" / "workflows" / "weekly-proof.yml"
        ).read_text(encoding="utf-8")
        assert "id: verify" in workflow
        assert "VERIFY_OUTCOME: ${{ steps.verify.outcome }}" in workflow
        code = workflow.split("python3 -I - <<'PY'\n", 1)[1].split("\n          PY", 1)[0]
        code = textwrap.dedent(code)
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "weekly-proof-result" / "proof.json"
            dest.parent.mkdir(parents=True)
            if initial is not None:
                dest.write_text(initial, encoding="utf-8")
            env = {
                **os.environ,
                "RUNNER_TEMP": tmp,
                "SOURCE_RUN_ID": str(RUN_ID),
                "SOURCE_ATTEMPT": str(ATTEMPT),
                "SOURCE_SHA": A,
                "VERIFY_OUTCOME": outcome,
            }
            subprocess.run([sys.executable, "-I", "-c", code], check=True, env=env)
            result = json.loads(dest.read_text(encoding="utf-8"))
            assert isinstance(result, dict)
            assert not list(dest.parent.glob(".proof.json.*"))
            return result

    def test_missing_truncated_wrong_types_and_partial_schema_block(self) -> None:
        gh = MockGH()
        verified = inspect(gh, gh.download, repo=REPO, run_id=RUN_ID, attempt=ATTEMPT, sha=A)
        cases = (
            None,
            '{"schema_version": 1, "source_run_id":',
            json.dumps({**verified, "source_run_id": str(RUN_ID)}),
            json.dumps({**verified, "artifact_sha256": {}}),
            json.dumps({"schema_version": 1, "state": "OBSERVED_PASS"}),
        )
        for value in cases:
            with self.subTest(value=value):
                result = self.fallback(value, outcome="success")
                assert result["state"] == "BLOCKED"
                assert type(result["source_run_id"]) is int
                assert result["source_run_id"] == RUN_ID
                assert type(result["source_attempt"]) is int
                assert result["source_attempt"] == ATTEMPT
                assert result["proven_nightly_sha"] is None
                assert result["job_results"] == {}
                assert result["artifact_sha256"] == {}
                assert set(result) == set(verified)

    def test_untrusted_hashes_fields_and_private_reasons_are_blocked(self) -> None:
        """An apparently successful verifier must not publish malformed/private receipts."""
        gh = MockGH()
        verified = inspect(gh, gh.download, repo=REPO, run_id=RUN_ID, attempt=ATTEMPT, sha=A)
        assert verified["state"] == "OBSERVED_PASS"
        cases = (
            {**verified, "proven_nightly_sha": "x" * 40},
            {
                **verified,
                "artifact_sha256": {**verified["artifact_sha256"], "audit": "g" * 64},
            },
            {**verified, "job_results": {**verified["job_results"], "untrusted": "success"}},
            {**verified, "reason": "sensitive\\ncontent"},
            {**verified, "reason": "x" * 257},
            {**verified, "state": "BLOCKED", "job_results": {"untrusted": "success"}},
            {**verified, "state": "FAIL", "artifact_sha256": {"weekly": "z" * 64}},
            # #2100: only a PASS names its manifest inputs, and only in bounded ASCII.
            {**verified, "weekly_version": "x" * 41},
            {**verified, "weekly_backend": "bad\nvalue"},
            {**verified, "state": "BLOCKED", "weekly_model": "openai/gpt-5.1"},
        )
        for candidate in cases:
            with self.subTest(candidate=candidate):
                result = self.fallback(json.dumps(candidate), outcome="success")
                assert result["state"] == "BLOCKED"
                assert result["reason"] == "verifier incomplete or invalid; no trusted evidence"
                assert result["proven_nightly_sha"] is None
                assert result["job_results"] == {}
                assert result["artifact_sha256"] == {}

    def test_valid_observation_retained_only_after_successful_verifier(self) -> None:
        gh = MockGH()
        verified = inspect(gh, gh.download, repo=REPO, run_id=RUN_ID, attempt=ATTEMPT, sha=A)
        assert verified["state"] == "OBSERVED_PASS"
        initial = json.dumps(verified)
        assert self.fallback(initial, outcome="success") == verified
        blocked = self.fallback(initial, outcome="failure")
        assert blocked["state"] == "BLOCKED"
        assert blocked["artifact_sha256"] == {}

    def test_failed_verifier_preserves_valid_blocked_and_fail_reasons(self) -> None:
        """A deliberate negative verdict is evidence, not a verifier crash (F1)."""
        gh = MockGH()
        verified = inspect(gh, gh.download, repo=REPO, run_id=RUN_ID, attempt=ATTEMPT, sha=A)
        for state in ("BLOCKED", "FAIL"):
            with self.subTest(state=state):
                report = {
                    **verified,
                    "state": state,
                    "reason": "weekly real lane not proven",
                    "proven_nightly_sha": None,
                    "job_results": {},
                    "artifact_sha256": {},
                    "weekly_verdict": None,
                    # #2100: a non-PASS names no backend, version or model (inspect blocks them).
                    "weekly_backend": None,
                    "weekly_version": None,
                    "weekly_model": None,
                }
                assert self.fallback(json.dumps(report), outcome="success") == report
                crashed = self.fallback(json.dumps(report), outcome="failure")
                assert crashed["state"] == "BLOCKED"
                assert crashed["reason"] == "verifier incomplete or invalid; no trusted evidence"

    def test_a_negative_verdict_keeps_the_observer_green(self) -> None:
        """A validly observed FAIL/BLOCKED is evidence, not a workflow failure (#2155)."""
        workflow = yaml.safe_load(
            (
                Path(__file__).resolve().parents[2] / ".github" / "workflows" / "weekly-proof.yml"
            ).read_text(encoding="utf-8")
        )
        steps = workflow["jobs"]["inspect"]["steps"]
        verify = next(step for step in steps if step.get("id") == "verify")
        assert "continue-on-error" not in verify
        # Valid negative verdicts exit zero; unexpected exceptions remain red.
        fallback = next(step for step in steps if step.get("id") == "fallback")
        assert fallback["env"]["VERIFY_OUTCOME"] == "${{ steps.verify.outcome }}"

    def test_a_coverage_refusal_survives_the_fallback(self) -> None:
        """F28: a coverage-gate FAIL/BLOCKED keeps its reason and separated verdicts."""
        gh = MockGH()
        verified = inspect(gh, gh.download, repo=REPO, run_id=RUN_ID, attempt=ATTEMPT, sha=A)
        assert verified["state"] == "OBSERVED_PASS"
        for verdict in ("FAIL", "BLOCKED"):
            with self.subTest(verdict=verdict):
                report = {
                    **verified,
                    "state": verdict,
                    "reason": f"required coverage not verified (weekly: {verdict})",
                    "required_coverage_verdict": verdict,
                    # F28: inspect clears the counted-case verdict on a non-PASS, so the
                    # fallback keeps this receipt instead of rewriting it.
                    "weekly_verdict": None,
                    "weekly_backend": None,
                    "weekly_version": None,
                    "weekly_model": None,
                }
                kept = self.fallback(json.dumps(report), outcome="success")
                assert kept == report
                assert kept["reason"] == f"required coverage not verified (weekly: {verdict})"
                assert kept["required_coverage_verdict"] == verdict
                assert kept["full_cadence_contract"] == "NOT_AUTHORIZED"

    def test_verifier_exit_code_distinguishes_negative_verdict_from_crash(self) -> None:
        """A completed FAIL/BLOCKED observation is green; an exception is red."""
        argv = [
            "ci_weekly_proof",
            "--run-id",
            str(RUN_ID),
            "--attempt",
            str(ATTEMPT),
            "--sha",
            A,
            "--out",
            "unused-proof.json",
        ]
        env = {
            "GITHUB_TOKEN": "synthetic-test-token",
            "GITHUB_REPOSITORY": REPO,
            "GITHUB_STEP_SUMMARY": "",
        }
        for state in ("FAIL", "BLOCKED"):
            with (
                patch.dict(os.environ, env),
                patch.object(sys, "argv", argv),
                patch("scripts.ci_weekly_proof.GitHub"),
                patch("scripts.ci_weekly_proof.inspect", return_value={"state": state}),
                patch("scripts.ci_weekly_proof.write_proof_atomic") as writer,
            ):
                assert ci_weekly_proof.main() == 0
                writer.assert_called_once()

        with (
            patch.dict(os.environ, env),
            patch.object(sys, "argv", argv),
            patch("scripts.ci_weekly_proof.GitHub"),
            patch("scripts.ci_weekly_proof.inspect", side_effect=RuntimeError("broken")),
            patch("scripts.ci_weekly_proof.write_proof_atomic") as writer,
        ):
            with pytest.raises(RuntimeError, match="broken"):
                ci_weekly_proof.main()
            writer.assert_not_called()

    def test_caught_api_failure_stays_red_with_a_sanitized_blocked_receipt(self) -> None:
        """F2: inspect() catches API errors, but Workflow Health must see red."""
        gh = MockGH()
        argv = [
            "ci_weekly_proof",
            "--run-id",
            str(RUN_ID),
            "--attempt",
            str(ATTEMPT),
            "--sha",
            A,
            "--out",
            "unused-proof.json",
        ]
        env = {
            "GITHUB_TOKEN": "synthetic-test-token",
            "GITHUB_REPOSITORY": REPO,
            "GITHUB_STEP_SUMMARY": "",
        }
        with (
            patch.dict(os.environ, env),
            patch.object(sys, "argv", argv),
            patch("scripts.ci_weekly_proof.GitHub", return_value=gh),
            patch.object(gh, "call", side_effect=OSError("private API detail")),
            patch("scripts.ci_weekly_proof.write_proof_atomic") as writer,
        ):
            assert ci_weekly_proof.main() == 1
            writer.assert_called_once()
            proof = writer.call_args.args[1]
            assert proof["state"] == "BLOCKED"
            assert proof["reason"] == "authenticated evidence unavailable (OSError)"
            assert "_observer_error" not in proof
            assert "private API detail" not in json.dumps(proof)

    def test_unavailable_lists_and_invalid_zip_are_observer_failures(self) -> None:
        """Missing source evidence is BLOCKED; broken API/ZIP parsing is red."""
        for failure in ("jobs", "artifacts", "zip"):
            gh = MockGH()
            if failure == "zip":
                gh.archives[2] = b"not a ZIP"
                gh.artifacts[1]["digest"] = "sha256:" + hashlib.sha256(gh.archives[2]).hexdigest()
                report = inspect(gh, gh.download, repo=REPO, run_id=RUN_ID, attempt=ATTEMPT, sha=A)
            else:
                original_pages = gh.pages

                def unavailable(
                    path: str,
                    *,
                    key: str,
                    limit: int,
                    _failure: str = failure,
                    _original_pages: Any = original_pages,
                ) -> Any:
                    return None if key == _failure else _original_pages(path, key=key, limit=limit)

                with patch.object(gh, "pages", side_effect=unavailable):
                    report = inspect(
                        gh, gh.download, repo=REPO, run_id=RUN_ID, attempt=ATTEMPT, sha=A
                    )
            with self.subTest(failure=failure):
                assert report["state"] == "BLOCKED"
                assert report["_observer_error"] is True
                assert report["weekly_checkpoint"] == "NOT_AUTHORIZED"

    def test_invalid_receipt_removed_if_fallback_publication_fails(self) -> None:
        """An ENOSPC/rename failure cannot upload an invalid old proof (F2)."""
        workflow = (
            Path(__file__).resolve().parents[2] / ".github" / "workflows" / "weekly-proof.yml"
        ).read_text(encoding="utf-8")
        assert "id: fallback" in workflow
        assert "steps.fallback.outcome == 'success'" in workflow
        code = textwrap.dedent(
            workflow.split("python3 -I - <<'PY'\n", 1)[1].split("\n          PY", 1)[0]
        )
        assert "os.replace(temporary, target)" in code
        code = code.replace(
            "os.replace(temporary, target)", 'raise OSError("simulated rename failure")'
        )
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "weekly-proof-result" / "proof.json"
            dest.parent.mkdir(parents=True)
            dest.write_text('{"invalid": true}', encoding="utf-8")
            env = {
                **os.environ,
                "RUNNER_TEMP": tmp,
                "SOURCE_RUN_ID": str(RUN_ID),
                "SOURCE_ATTEMPT": str(ATTEMPT),
                "SOURCE_SHA": A,
                "VERIFY_OUTCOME": "failure",
            }
            completed = subprocess.run(
                [sys.executable, "-I", "-c", code], check=False, env=env, capture_output=True
            )
            assert completed.returncode != 0
            assert not dest.exists()
            assert not list(dest.parent.glob(".proof.json.*"))

    def test_atomic_publication_fsyncs_parent_directory(self) -> None:
        """After rename, the POSIX directory entry must also be fsynced (F3)."""
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "proof.json"
            with patch("scripts.ci_weekly_proof.os.fsync", wraps=os.fsync) as fsync:
                write_proof_atomic(target, {"state": "BLOCKED"})
            assert fsync.call_count == (2 if os.name == "posix" else 1)
            assert json.loads(target.read_text(encoding="utf-8")) == {"state": "BLOCKED"}


if __name__ == "__main__":
    unittest.main()
