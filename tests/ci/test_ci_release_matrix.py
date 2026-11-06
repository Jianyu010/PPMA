"""Strict zero-network tests for the report-only #1288 release matrix."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import yaml  # type: ignore[import-untyped]

from scripts.ci_release_matrix import (
    REPORT_SCHEMA,
    _load_json,
    contains_secret,
    evaluate,
    main,
    parse_manifest,
)
from tests.scenarios.manual import load_manual_cases, load_signoff, signoff_state

ROOT = Path(__file__).resolve().parents[2]
MANIFEST_PATH = ROOT / "docs/specs/release-matrix-v1.json"
DEMO = ROOT / "docs/specs/release-matrix-demo"
DEMO_SHA = "deadbeef" * 5
DEMO_FROZEN = "2026-11-02T00:00:00Z"
SIGNOFF_REL = "signoffs/core-confidence/semester-long-trace/windows-openai-compat.yaml"
SHA = "a" * 40
OTHER = "b" * 40
DIGEST = "d" * 64
CASE = "core-confidence/semester-long-trace"
FROZEN = datetime.fromisoformat("2026-11-01T00:00:00+00:00")
POLICY = {"status": "proposed", "issue": 1288, "decided_by": 1283}
RECEIPT_KEYS = frozenset(
    {
        # The keys `scripts/ci_e2e_evidence.py::_write_receipt` writes, so the demonstration cannot
        # drift into a receipt #988 would never produce.
        "schema",
        "issue",
        "route",
        "result",
        "reason",
        "tested_sha",
        "acceptance_fingerprint",
        "source_digest",
        "dependency_refs",
        "runner",
        "workflow_url",
        "budget",
        "exit_code",
        "assertions",
        "check_digest",
        "artifact_files",
        "artifact_digest",
        "issue_acceptance_verified",
        "capabilities",
        "created_at",
    }
)


def e2e_row(**changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": "linux-offline-check",
        "platform": "linux",
        "backend": "fake",
        "required": True,
        "native_display": False,
        "evidence": {"kind": "e2e-receipt", "route": "offline-check"},
        "executor": {"session": "headless"},
        "timeout_seconds": 3600,
        "max_calls": 0,
    }
    row.update(changes)
    return row


def manual_row(**changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": "windows-semester-trace",
        "platform": "windows",
        "backend": "openai-compat",
        "required": True,
        "native_display": True,
        "evidence": {"kind": "manual-signoff", "case": CASE, "case_hash": DIGEST},
        "executor": {"session": "interactive-desktop"},
        "timeout_seconds": 10800,
        "max_calls": 300,
        "agent": "openai",
        "model": "DeepSeek-V4.1-Flash-1017",
    }
    row.update(changes)
    return row


def mac_row(**changes: Any) -> dict[str, Any]:
    row = manual_row(
        id="macos-semester-trace",
        platform="macos",
        required=False,
        evidence={"kind": "manual-signoff", "case": CASE, "case_hash": DIGEST},
    )
    row.update(changes)
    return row


def matrix(*rows: dict[str, Any], **changes: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "schema": "ppma-release-matrix-v1",
        "revision": "v1",
        "policy": dict(POLICY),
    }
    document["rows"] = list(rows) or [e2e_row(), manual_row()]
    document.update(changes)
    return document


def capability(**changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "schema": "ppma-executor-capability-v1",
        "platform": "linux",
        "session": "headless",
        "display": False,
        "method": "no x11 or wayland session in the environment",
        "probed_at": "2026-11-02T09:00:00+00:00",
    }
    body.update(changes)
    return body


def receipt(**changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "schema": "ppma-e2e-evidence-v1",
        "issue": 1288,
        "route": "offline-check",
        "result": "PASS",
        "reason": "make check passed",
        "tested_sha": SHA,
        "runner": {
            "name": "ppma-gate",
            "os": "linux",
            "arch": "X64",
            "environment": "self-hosted",
            "expected_labels": ["self-hosted", "ppma-gate"],
        },
        "budget": {"max_calls": 0, "timeout_seconds": 3600, "retries": 0},
        "artifact_digest": DIGEST,
        "capabilities": capability(),
    }
    body.update(changes)
    return body


def signoff(**changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "case": CASE,
        "case_hash": DIGEST,
        "candidate_sha": SHA,
        "tester": "@tester",
        "platform": {"os": "windows", "version": "11", "build": "ppma 0.1.2.dev37"},
        "backend": "openai-compat",
        "agent": "openai",
        "model": "DeepSeek-V4.1-Flash-1017",
        "verdict": "PASS",
        "checked": [1, 2, 3],
        "notes": "a week of a semester",
        "recording": "trace-cassette.zip",
        "signed_at": "2026-11-03T15:20:00Z",
    }
    body.update(changes)
    return body


def judge(
    document: Any,
    *,
    receipts: Any = (),
    signoffs: Any = (),
    sha: str = SHA,
    frozen_at: datetime | None = None,
) -> Any:
    """Evaluate offline; any attempt to open a socket fails the test."""
    with patch.object(socket.socket, "connect", side_effect=AssertionError("network")):
        return evaluate(
            manifest=document,
            receipts=receipts,
            signoffs=signoffs,
            candidate_sha=sha,
            frozen_at=frozen_at,
        )


def statuses(report: Any) -> dict[str, str]:
    return {row.id: row.status for row in report.rows}


def demo_digest(value: Any) -> str:
    """The #988 canonical digest (``ci_e2e_evidence._canonical``): demo evidence must recompute."""
    text = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def run_cli(*args: str) -> tuple[int, str]:
    output = io.StringIO()
    with redirect_stdout(output):
        code = main(list(args))
    return code, output.getvalue()


class ManifestTests(unittest.TestCase):
    def test_v2_requires_current_windows_install_and_controls_signoff(self) -> None:
        document = json.loads(
            (ROOT / "docs/specs/release-matrix-v2.json").read_text(encoding="utf-8")
        )
        rows, reason = parse_manifest(document)
        assert reason == ""
        row = next(row for row in rows if row.id == "windows-install-and-controls")
        assert row.required
        assert row.platform == "windows"
        hashes = {f"{s.id}/{c.id}": h for s, c, h in load_manual_cases(ROOT / "tests/scenarios")}
        for manual in (r for r in rows if r.evidence_kind == "manual-signoff"):
            assert manual.case in hashes
            assert manual.case_hash == hashes[str(manual.case)]
            scenario, case = str(manual.case).split("/")
            path = ROOT / "tests/scenarios" / scenario / "cases" / case / "case.md"
            body = path.read_text(encoding="utf-8").split("## Pass when\n", 1)[1]
            pass_section = body.split("\n## ", 1)[0]
            assert manual.required_checks == sum(
                line.startswith("- [ ] ") for line in pass_section.splitlines()
            )
        assert row.case == "core-confidence/desktop-install-and-controls"
        assert row.case_hash == hashes[row.case]
        report = judge(document, frozen_at=FROZEN)
        assert statuses(report)[row.id] == "BLOCKED"
        assert report.payload()["release_allowed"] is False

        evidence = signoff(case=row.case, case_hash=row.case_hash, checked=[1, 2, 3, 4, 5, 6])
        assert statuses(judge(document, signoffs=[evidence], frozen_at=FROZEN))[row.id] == "PASS"
        for checked in ([1, 2, 3], [1, 2, 3, 4, 5, 5], [1, 2, 3, 4, 5, 7]):
            evidence["checked"] = checked
            assert (
                statuses(judge(document, signoffs=[evidence], frozen_at=FROZEN))[row.id]
                == "BLOCKED"
            )
        evidence["checked"] = [1, 2, 3, 4, 5, 6]
        evidence["candidate_sha"] = OTHER
        assert statuses(judge(document, signoffs=[evidence], frozen_at=FROZEN))[row.id] == "STALE"
        evidence["candidate_sha"] = SHA
        evidence["case_hash"] = "e" * 64
        assert statuses(judge(document, signoffs=[evidence], frozen_at=FROZEN))[row.id] == "STALE"

        desktop = next(r for r in document["rows"] if r["id"] == row.id)
        del desktop["evidence"]["required_checks"]
        assert not parse_manifest(document)[0]

    def test_v2_binds_the_2055_biweekly_manual_rows(self) -> None:
        """#2055: every new biweekly checklist gets an actual required Windows row (D10)."""
        document = json.loads(
            (ROOT / "docs/specs/release-matrix-v2.json").read_text(encoding="utf-8")
        )
        rows, reason = parse_manifest(document)
        assert reason == ""
        expected = {
            "windows-native-questions-notifications": (
                "core-confidence/native-questions-notifications-focus",
                6,
            ),
            "windows-chat-mission-publication": ("core-confidence/chat-mission-publication", 3),
            "windows-new-user-zh-planning": ("trace-long-use/new-user-zh-planning", 5),
            "windows-education-cross-app-week": ("trace-long-use/education-cross-app-week", 5),
        }
        for row_id, (case, checks) in expected.items():
            row = next(r for r in rows if r.id == row_id)
            assert row.required
            assert row.platform == "windows"
            assert row.case == case
            assert row.required_checks == checks
            report = judge(document, frozen_at=FROZEN)
            assert statuses(report)[row_id] == "BLOCKED"
            macos_id = row_id.replace("windows-", "macos-", 1)
            macos_row = next(r for r in rows if r.id == macos_id)
            assert not macos_row.required

    def test_the_checked_in_manifest_is_valid(self) -> None:
        document = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        rows, reason = parse_manifest(document)
        assert reason == ""
        assert [row.id for row in rows] == [
            "linux-offline-check",
            "linux-synthetic-soak",
            "windows-semester-trace",
            "macos-semester-trace",
            "windows-install-and-controls",
            "macos-install-and-controls",
            "windows-native-questions-notifications",
            "macos-native-questions-notifications",
            "windows-chat-mission-publication",
            "macos-chat-mission-publication",
            "windows-new-user-zh-planning",
            "macos-new-user-zh-planning",
            "windows-education-cross-app-week",
            "macos-education-cross-app-week",
        ]
        assert [row.id for row in rows if row.required and row.platform == "windows"] == [
            "windows-semester-trace",
            "windows-install-and-controls",
            "windows-native-questions-notifications",
            "windows-chat-mission-publication",
            "windows-new-user-zh-planning",
            "windows-education-cross-app-week",
        ]

    def test_the_checked_in_manifest_matches_the_manual_case_it_names(self) -> None:
        """Editing the checklist must move the row, not silently reuse an old sign-off."""
        document = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        loaded = {
            f"{scenario.id}/{case.id}": digest
            for scenario, case, digest in load_manual_cases(ROOT / "tests/scenarios")
        }
        rows, _ = parse_manifest(document)
        manual = [row for row in rows if row.evidence_kind == "manual-signoff"]
        assert manual, "the matrix declares no manual row"
        for row in manual:
            assert row.case in loaded, f"{row.case} is not a checked-in manual case"
            assert row.case_hash == loaded[str(row.case)]

    def test_a_well_formed_manifest_parses(self) -> None:
        rows, reason = parse_manifest(matrix())
        assert reason == ""
        assert [row.id for row in rows] == ["linux-offline-check", "windows-semester-trace"]
        assert rows[0].route == "offline-check"
        assert rows[1].case_hash == DIGEST

    def test_bad_manifests_are_refused_with_their_reason(self) -> None:
        cases: dict[str, Any] = {
            "not a mapping": ["rows"],
            "unknown top-level key": matrix(extra=True),
            "wrong schema": matrix(schema="ppma-release-matrix-v2"),
            "bad revision": matrix(revision="1"),
            "policy not proposed": matrix(policy={**POLICY, "status": "approved"}),
            "policy names another issue": matrix(policy={**POLICY, "issue": 1284}),
            "no rows": matrix(rows=[]),
            "unknown row key": matrix(e2e_row(distribution="source"), manual_row()),
            "missing row key": matrix({k: v for k, v in e2e_row().items() if k != "id"}),
            "duplicate row id": matrix(e2e_row(), manual_row(id="linux-offline-check")),
            "unknown platform": matrix(e2e_row(platform="solaris"), manual_row()),
            "unknown backend": matrix(e2e_row(backend="openrouter"), manual_row()),
            "required and native are not booleans": matrix(e2e_row(required="yes"), manual_row()),
            "macos row cannot be required": matrix(e2e_row(), manual_row(), mac_row(required=True)),
            "linux row cannot claim a desktop": matrix(e2e_row(native_display=True), manual_row()),
            "native row needs a desktop session": matrix(
                e2e_row(), manual_row(executor={"session": "headless"})
            ),
            "manual row needs a desktop session": matrix(
                e2e_row(), manual_row(native_display=False, executor={"session": "headless"})
            ),
            "unknown session": matrix(e2e_row(), manual_row(executor={"session": "ssh"})),
            "executor needs exactly session": matrix(
                e2e_row(), manual_row(executor={"session": "interactive-desktop", "os": "w"})
            ),
            "timeout out of bounds": matrix(e2e_row(timeout_seconds=0), manual_row()),
            "timeout is not an integer": matrix(e2e_row(timeout_seconds=True), manual_row()),
            "calls out of bounds": matrix(e2e_row(max_calls=99_999), manual_row()),
            "fake row spends nothing": matrix(e2e_row(max_calls=5), manual_row()),
            "live row needs an agent": matrix(e2e_row(), manual_row(agent=None)),
            "live row needs a model": matrix(e2e_row(), manual_row(model=None)),
            "unknown evidence kind": matrix(e2e_row(evidence={"kind": "screenshot"}), manual_row()),
            # A hand-edited manifest may put a list or object where a string belongs; each of these
            # was a `TypeError` crash before the string guards (#1288 F2).
            "platform is a list": matrix(e2e_row(platform=["linux"]), manual_row()),
            "backend is a mapping": matrix(e2e_row(backend={}), manual_row()),
            "session is a list": matrix(e2e_row(), manual_row(executor={"session": []})),
            "evidence kind is a list": matrix(e2e_row(evidence={"kind": []}), manual_row()),
            "route is a list": matrix(
                e2e_row(evidence={"kind": "e2e-receipt", "route": []}), manual_row()
            ),
            "e2e row names extra keys": matrix(
                e2e_row(evidence={"kind": "e2e-receipt", "route": "offline-check", "case": CASE}),
                manual_row(),
            ),
            "unknown route": matrix(
                e2e_row(evidence={"kind": "e2e-receipt", "route": "live-suite"}), manual_row()
            ),
            "route on another platform": matrix(
                e2e_row(evidence={"kind": "e2e-receipt", "route": "windows-native"}),
                manual_row(),
            ),
            "headless route cannot prove a desktop row": matrix(
                e2e_row(
                    backend="openai-compat",
                    agent="openai",
                    model="DeepSeek-V4.1-Flash-1017",
                    max_calls=300,
                    executor={"session": "interactive-desktop"},
                ),
                manual_row(),
            ),
            "manual row needs a case hash": matrix(
                e2e_row(), manual_row(evidence={"kind": "manual-signoff", "case": CASE})
            ),
            "manual case id is scenario/case": matrix(
                e2e_row(),
                manual_row(
                    evidence={"kind": "manual-signoff", "case": "trace", "case_hash": DIGEST}
                ),
            ),
            "manual case hash is a sha-256": matrix(
                e2e_row(),
                manual_row(evidence={"kind": "manual-signoff", "case": CASE, "case_hash": "abc"}),
            ),
            "no required windows row": matrix(e2e_row(), mac_row()),
            "no required row at all": matrix(e2e_row(required=False), mac_row()),
        }
        for name, document in cases.items():
            with self.subTest(case=name):
                rows, reason = parse_manifest(document)
                assert rows == ()
                assert reason, name


class EvidenceTests(unittest.TestCase):
    def test_a_complete_candidate_passes_report_only(self) -> None:
        document = matrix(e2e_row(), manual_row(), mac_row())
        report = judge(
            document,
            receipts=[receipt()],
            signoffs=[signoff()],
            frozen_at=FROZEN,
        )
        assert report.verdict == "PASS"
        assert statuses(report) == {
            "linux-offline-check": "PASS",
            "windows-semester-trace": "PASS",
            "macos-semester-trace": "BLOCKED",
        }
        body = report.payload()
        assert body["schema"] == REPORT_SCHEMA
        assert body["report_only"] is True
        assert body["release_allowed"] is False
        assert body["verdict"]["state"] == "PASS"
        assert body["manifest"]["digest"] is not None
        assert report.unmatched == ()

    def test_a_headless_linux_substitute_never_qualifies_a_windows_row(self) -> None:
        report = judge(
            matrix(manual_row()),
            signoffs=[signoff(platform={"os": "linux", "version": "24.04", "build": "ppma"})],
        )
        assert statuses(report) == {"windows-semester-trace": "BLOCKED"}
        assert report.verdict == "BLOCKED"
        assert "missing" in report.reason

    def test_an_absent_optional_macos_row_is_reported_and_never_blocks(self) -> None:
        report = judge(
            matrix(e2e_row(), manual_row(), mac_row()), receipts=[receipt()], signoffs=[signoff()]
        )
        assert statuses(report)["macos-semester-trace"] == "BLOCKED"
        assert report.verdict == "PASS"

    def test_a_failing_optional_macos_row_is_reported_and_never_blocks(self) -> None:
        mac = signoff(platform={"os": "macos", "version": "16.1", "build": "ppma"}, verdict="FAIL")
        report = judge(
            matrix(e2e_row(), manual_row(), mac_row()),
            receipts=[receipt()],
            signoffs=[signoff(), mac],
        )
        assert statuses(report)["macos-semester-trace"] == "FAIL"
        assert report.verdict == "PASS"

    def test_evidence_for_another_sha_case_or_pin_is_stale(self) -> None:
        cases: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]] = {
            "receipt sha": ([receipt(tested_sha=OTHER)], [signoff()]),
            "sign-off sha": ([receipt()], [signoff(candidate_sha=OTHER)]),
            "case hash": ([receipt()], [signoff(case_hash="e" * 64)]),
            "backend": ([receipt()], [signoff(backend="claude-code")]),
            "agent": ([receipt()], [signoff(agent="claude-code")]),
            "model": ([receipt()], [signoff(model="another-model")]),
        }
        for name, (receipts, signoffs) in cases.items():
            with self.subTest(case=name):
                report = judge(
                    matrix(e2e_row(), manual_row()), receipts=receipts, signoffs=signoffs
                )
                assert (
                    statuses(report)[
                        "linux-offline-check" if "receipt" in name else "windows-semester-trace"
                    ]
                    == "STALE"
                )

    def test_a_sign_off_before_the_freeze_is_stale(self) -> None:
        frozen = datetime.fromisoformat("2026-11-10T00:00:00+00:00")
        report = judge(matrix(manual_row()), signoffs=[signoff()], frozen_at=frozen)
        assert statuses(report) == {"windows-semester-trace": "STALE"}
        assert report.verdict == "STALE"

    def test_a_sign_off_after_the_freeze_passes(self) -> None:
        report = judge(matrix(manual_row()), signoffs=[signoff()], frozen_at=FROZEN)
        assert report.verdict == "PASS"

    def test_an_uncomparable_freeze_and_stamp_are_blocked(self) -> None:
        naive = datetime(2026, 10, 1)
        report = judge(matrix(manual_row()), signoffs=[signoff()], frozen_at=naive)
        assert statuses(report) == {"windows-semester-trace": "BLOCKED"}

    def test_a_sign_off_without_a_tester_or_boxes_is_blocked(self) -> None:
        cases: dict[str, dict[str, Any]] = {
            "no tester": signoff(tester=None),
            "not a handle": signoff(tester="a person"),
            "no boxes": signoff(checked=[]),
            "no recording": signoff(recording=""),
            "no stamp": signoff(signed_at="yesterday"),
            "unknown verdict": signoff(verdict="PARTIAL"),
        }
        for name, body in cases.items():
            with self.subTest(case=name):
                report = judge(matrix(manual_row()), signoffs=[body])
                assert statuses(report) == {"windows-semester-trace": "BLOCKED"}

    def test_a_failing_required_sign_off_fails_the_candidate(self) -> None:
        report = judge(matrix(manual_row()), signoffs=[signoff(verdict="FAIL")])
        assert report.verdict == "FAIL"

    def test_one_pass_never_outvotes_a_failing_sign_off(self) -> None:
        report = judge(matrix(manual_row()), signoffs=[signoff(), signoff(verdict="FAIL")])
        assert statuses(report) == {"windows-semester-trace": "FAIL"}

    def test_a_receipt_spelled_the_way_github_spells_it_proves_the_row(self) -> None:
        """#1284: the first real PASS said ``Linux``; every row says ``linux`` and was BLOCKED."""
        runner = dict(receipt()["runner"])
        for spelling in ("Linux", "linux"):
            with self.subTest(os=spelling):
                report = judge(
                    matrix(e2e_row(), manual_row()),
                    receipts=[receipt(runner={**runner, "os": spelling})],
                    signoffs=[signoff()],
                )
                assert statuses(report)["linux-offline-check"] == "PASS"
        # Normalising the spelling never makes another platform's evidence prove this row.
        report = judge(
            matrix(e2e_row(), manual_row()),
            receipts=[receipt(runner={**runner, "os": "Windows"})],
            signoffs=[signoff()],
        )
        assert statuses(report)["linux-offline-check"] == "BLOCKED"

    def test_one_pass_never_outvotes_a_stale_receipt(self) -> None:
        report = judge(
            matrix(e2e_row(), manual_row()),
            receipts=[receipt(), receipt(tested_sha=OTHER)],
            signoffs=[signoff()],
        )
        assert statuses(report)["linux-offline-check"] == "STALE"
        assert report.verdict == "STALE"

    def test_a_malformed_receipt_is_blocked(self) -> None:
        runner = dict(receipt()["runner"])
        cases: dict[str, dict[str, Any]] = {
            "no digest": receipt(artifact_digest="nope"),
            "no runner": receipt(runner=None),
            "hosted runner": receipt(runner={**runner, "environment": "github-hosted"}),
            "other platform": receipt(runner={**runner, "os": "windows"}),
            "call budget": receipt(budget={"max_calls": 5, "timeout_seconds": 60, "retries": 0}),
            "time budget": receipt(
                budget={"max_calls": 0, "timeout_seconds": 99_999, "retries": 0}
            ),
            "unknown result": receipt(result="GREEN"),
        }
        for name, body in cases.items():
            with self.subTest(case=name):
                report = judge(
                    matrix(e2e_row(), manual_row()), receipts=[body], signoffs=[signoff()]
                )
                assert statuses(report)["linux-offline-check"] == "BLOCKED"

    def test_a_receipt_must_carry_the_probe_for_the_session_its_row_names(self) -> None:
        """#1288: a route name states a capability; only the executor's probe proves it."""
        cases: dict[str, tuple[dict[str, Any], str]] = {
            "no probe": (receipt(capabilities=None), "carries no executor capability probe"),
            "another schema": (
                receipt(capabilities=capability(schema="ppma-executor-capability-v0")),
                "not ppma-executor-capability-v1",
            ),
            "another platform": (
                receipt(capabilities=capability(platform="windows")),
                "ran on 'windows', not linux",
            ),
            "contradictory display": (
                receipt(capabilities=capability(session="interactive-desktop", display=False)),
                "contradicts its own session and display",
            ),
            "missing key": (
                receipt(capabilities={"schema": "ppma-executor-capability-v1"}),
                "omits",
            ),
            "no proof method": (
                receipt(capabilities=capability(method=" ")),
                "does not say how it proved the session",
            ),
            "no timestamp": (
                receipt(capabilities=capability(probed_at="yesterday")),
                "no usable timestamp",
            ),
        }
        for name, (body, reason) in cases.items():
            with self.subTest(case=name):
                report = judge(
                    matrix(e2e_row(), manual_row()), receipts=[body], signoffs=[signoff()]
                )
                assert statuses(report)["linux-offline-check"] == "BLOCKED"
                assert reason in report.rows[0].reason
                assert report.verdict != "PASS"

    def test_a_desktop_capable_executor_still_proves_a_headless_row(self) -> None:
        """#1288 F2: the required session is a minimum, so a stronger executor is not refused."""
        body = receipt(capabilities=capability(session="interactive-desktop", display=True))
        report = judge(matrix(e2e_row(), manual_row()), receipts=[body], signoffs=[signoff()])
        assert statuses(report)["linux-offline-check"] == "PASS"

    def test_a_windows_receipt_proves_its_desktop_row_only_with_a_desktop_probe(self) -> None:
        """A desktop row is green only when the probe found a display on the same platform."""
        window_row = e2e_row(
            id="windows-native-check",
            platform="windows",
            native_display=True,
            evidence={"kind": "e2e-receipt", "route": "windows-native"},
            executor={"session": "interactive-desktop"},
        )
        windows_receipt = receipt(
            route="windows-native",
            runner={**receipt()["runner"], "os": "windows"},
            capabilities=capability(platform="windows"),
        )
        # A headless probe on the same machine never proves a desktop row.
        report = judge(matrix(window_row), receipts=[windows_receipt])
        assert statuses(report)["windows-native-check"] == "BLOCKED"
        assert report.rows[0].reason == (
            "the capability probe proves a headless session, not interactive-desktop"
        )
        desktop = receipt(
            route="windows-native",
            runner={**receipt()["runner"], "os": "windows"},
            capabilities=capability(
                platform="windows", session="interactive-desktop", display=True
            ),
        )
        report = judge(matrix(window_row), receipts=[desktop])
        assert statuses(report)["windows-native-check"] == "PASS"

    def test_an_unknown_key_in_a_probe_is_refused_not_ignored(self) -> None:
        body = receipt(capabilities={**capability(), "trusted": True})
        report = judge(matrix(e2e_row(), manual_row()), receipts=[body], signoffs=[signoff()])
        assert statuses(report)["linux-offline-check"] == "BLOCKED"
        assert report.rows[0].reason == "the capability probe names unknown keys"

    def test_an_absent_receipt_is_not_run_and_never_pass(self) -> None:
        report = judge(matrix(e2e_row(), manual_row()), signoffs=[signoff()])
        assert statuses(report) == {
            "linux-offline-check": "NOT_RUN",
            "windows-semester-trace": "PASS",
        }
        assert report.verdict == "NOT_RUN"

    def test_a_receipt_for_another_route_is_reported_unmatched(self) -> None:
        body = receipt(route="synthetic-soak")
        report = judge(matrix(e2e_row(), manual_row()), receipts=[body], signoffs=[signoff()])
        assert statuses(report)["linux-offline-check"] == "NOT_RUN"
        assert report.unmatched == ("synthetic-soak",)

    def test_unhashable_evidence_values_do_not_crash_the_run(self) -> None:
        report = judge(
            matrix(e2e_row(), manual_row()),
            receipts=[receipt(route=[]), receipt(route={}), receipt(route="x" * 500)],
            signoffs=[signoff(case=[]), signoff(case={})],
        )
        assert report.unmatched == ()
        assert statuses(report)["linux-offline-check"] == "NOT_RUN"

    def test_a_secret_in_unmatched_evidence_is_never_echoed(self) -> None:
        secret = "sk-" + "a" * 32
        report = judge(
            matrix(e2e_row(), manual_row()),
            receipts=[receipt(route="synthetic-soak", reason=secret)],
            signoffs=[signoff()],
        )
        assert report.unmatched == ()
        assert secret not in json.dumps(report.payload())

    def test_a_not_run_receipt_stays_not_run(self) -> None:
        report = judge(
            matrix(e2e_row(), manual_row()),
            receipts=[receipt(result="NOT_RUN")],
            signoffs=[signoff()],
        )
        assert statuses(report)["linux-offline-check"] == "NOT_RUN"
        assert report.verdict == "NOT_RUN"

    def test_a_secret_in_evidence_blocks_the_row_and_is_never_echoed(self) -> None:
        secret = "sk-" + "a" * 32
        report = judge(matrix(manual_row()), signoffs=[signoff(notes=f"key {secret}")])
        assert statuses(report) == {"windows-semester-trace": "BLOCKED"}
        assert secret not in json.dumps(report.payload())

    def test_secret_detection_covers_the_usual_shapes(self) -> None:
        assert contains_secret({"n": "sk-" + "a" * 32})
        assert contains_secret({"n": "ghp_" + "a" * 32})
        assert contains_secret({"n": "Bearer " + "a" * 32})
        assert contains_secret({"api_key": "abcdefghijklmnop"})
        assert not contains_secret({"n": "self-hosted"})
        assert not contains_secret({"model": "DeepSeek-V4.1-Flash-1017"})

    def test_a_bad_candidate_sha_is_blocked(self) -> None:
        for sha in ("", "abc", True, None):
            with self.subTest(sha=sha):
                report = evaluate(
                    manifest=matrix(),
                    receipts=[],
                    signoffs=[],
                    candidate_sha=cast(Any, sha),
                )
                assert report.verdict == "BLOCKED"

    def test_a_bad_manifest_is_blocked_without_crashing(self) -> None:
        documents: tuple[object, ...] = (None, [], {"schema": "ppma-release-matrix-v1"})
        for document in documents:
            with self.subTest(document=document):
                report = judge(document)
                assert report.verdict == "BLOCKED"
                assert report.rows == ()

    def test_the_report_is_deterministic(self) -> None:
        first = judge(matrix(e2e_row(), manual_row()), receipts=[receipt()], signoffs=[signoff()])
        second = judge(matrix(e2e_row(), manual_row()), receipts=[receipt()], signoffs=[signoff()])
        assert json.dumps(first.payload(), sort_keys=True) == json.dumps(
            second.payload(), sort_keys=True
        )


class CommandLineTests(unittest.TestCase):
    def _run(self, *args: str) -> tuple[int, str]:
        return run_cli(*args)

    def test_the_cli_writes_a_report_only_pass_from_the_nested_layout(self) -> None:
        """Spec §7.3 nests sign-offs by scenario/case: a flat-only reader would find nothing."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "manifest.json").write_text(
                json.dumps(matrix(e2e_row(), manual_row())), encoding="utf-8"
            )
            receipts = root / "receipts" / "offline-check"
            receipts.mkdir(parents=True)
            (receipts / "offline.json").write_text(json.dumps(receipt()), encoding="utf-8")
            signoffs = root / "signoffs" / "core-confidence" / "semester-long-trace"
            signoffs.mkdir(parents=True)
            (signoffs / "windows-openai-compat.yaml").write_text(
                "case: core-confidence/semester-long-trace\n"
                f"case_hash: {DIGEST}\n"
                f"candidate_sha: {SHA}\n"
                "tester: '@tester'\n"
                "platform: {os: windows, version: '11', build: ppma 0.1.2.dev37}\n"
                "backend: openai-compat\n"
                "agent: openai\n"
                "model: DeepSeek-V4.1-Flash-1017\n"
                "verdict: PASS\n"
                "checked: [1, 2, 3]\n"
                "notes: a week of a semester\n"
                "recording: trace-cassette.zip\n"
                "signed_at: 2026-11-03T15:20:00Z\n",
                encoding="utf-8",
            )
            out = root / "report.json"
            code, text = self._run(
                "--manifest",
                str(root / "manifest.json"),
                "--candidate",
                SHA,
                "--receipts",
                str(root / "receipts"),
                "--signoffs",
                str(root / "signoffs"),
                "--frozen-at",
                "2026-11-01T00:00:00Z",
                "--out",
                str(out),
            )
            assert code == 0
            assert "PASS" in text
            assert "report-only; no release is authorized" in text
            report = json.loads(out.read_text(encoding="utf-8"))
            assert report["verdict"]["state"] == "PASS"
            assert report["release_allowed"] is False

    def test_the_cli_refuses_a_bad_freeze_without_failing_the_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "manifest.json").write_text(json.dumps(matrix()), encoding="utf-8")
            code, text = self._run(
                "--manifest",
                str(root / "manifest.json"),
                "--candidate",
                SHA,
                "--frozen-at",
                "yesterday",
            )
            assert code == 0
            assert "BLOCKED" in text

    def test_the_cli_reports_a_missing_manifest_as_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code, text = self._run(
                "--manifest",
                str(Path(tmp) / "absent.json"),
                "--candidate",
                SHA,
            )
            assert code == 0
            assert "BLOCKED" in text


class DemonstrationTests(unittest.TestCase):
    """The #1288 acceptance demonstration: one synthetic candidate, end to end from files."""

    def _run_demo(self, root: Path, out: Path) -> dict[str, Any]:
        code, text = run_cli(
            "--manifest",
            str(MANIFEST_PATH),
            "--candidate",
            DEMO_SHA,
            "--receipts",
            str(root / "receipts"),
            "--signoffs",
            str(root / "signoffs"),
            "--frozen-at",
            DEMO_FROZEN,
            "--out",
            str(out),
        )
        assert code == 0, text
        return cast(dict[str, Any], json.loads(out.read_text(encoding="utf-8")))

    def test_the_checked_in_demo_report_matches_a_fresh_run(self) -> None:
        """A green candidate with an absent optional macOS row: §13 D10 in one report."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "demo"
            shutil.copytree(DEMO, root)
            out = Path(tmp) / "report.json"
            report = self._run_demo(root, out)
            # Same bytes apart from the checkout's line endings (`core.autocrlf` on Windows).
            assert out.read_text(encoding="utf-8").replace("\r\n", "\n") == (
                DEMO / "report.json"
            ).read_text(encoding="utf-8").replace("\r\n", "\n")
        assert report["verdict"] == {
            "state": "PASS",
            "reason": "every required row is PASS on this candidate",
        }
        assert report["report_only"] is True
        assert report["release_allowed"] is False
        rows = {row["id"]: row for row in report["rows"]}
        assert {key: row["status"] for key, row in rows.items()} == {
            "linux-offline-check": "PASS",
            "linux-synthetic-soak": "PASS",
            "windows-semester-trace": "PASS",
            "macos-semester-trace": "BLOCKED",
            "windows-install-and-controls": "PASS",
            "macos-install-and-controls": "BLOCKED",
            "windows-native-questions-notifications": "PASS",
            "macos-native-questions-notifications": "BLOCKED",
            "windows-chat-mission-publication": "PASS",
            "macos-chat-mission-publication": "BLOCKED",
            "windows-new-user-zh-planning": "PASS",
            "macos-new-user-zh-planning": "BLOCKED",
            "windows-education-cross-app-week": "PASS",
            "macos-education-cross-app-week": "BLOCKED",
        }
        assert rows["macos-semester-trace"]["required"] is False
        assert rows["macos-semester-trace"]["reason"] == "the manual sign-off is missing"
        assert report["unmatched_evidence"] == []

    def test_the_demo_evidence_is_real_evidence_in_shape(self) -> None:
        """The demo is synthetic in content only: a #988 receipt and a §6 sign-off in shape."""
        receipts = sorted(DEMO.glob("receipts/**/*.json")) + sorted(
            DEMO.glob("refusals/receipt-*.json")
        )
        assert len(receipts) == 4
        for path in receipts:
            with self.subTest(receipt=path.name):
                document = json.loads(path.read_text(encoding="utf-8"))
                if path.name == "receipt-without-probe.json":
                    # This one deliberately omits the probe, so it is one key short by design.
                    assert set(document) == RECEIPT_KEYS - {"capabilities"}
                else:
                    assert set(document) == RECEIPT_KEYS
                    # #1288: a row's session is only proved by the executor's own probe.
                    capabilities = document["capabilities"]
                    assert capabilities["schema"] == "ppma-executor-capability-v1"
                    assert capabilities["platform"] == document["runner"]["os"]
                    assert capabilities["session"] == "headless"
                assert document["schema"] == "ppma-e2e-evidence-v1"
                assert document["runner"]["environment"] == "self-hosted"
                assert document["artifact_digest"] == demo_digest(document["artifact_files"])
                assert document["check_digest"] == demo_digest(document["assertions"])
                assert not contains_secret(document)
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        row = next(row for row in manifest["rows"] if row["id"] == "windows-semester-trace")
        signoff = load_signoff(DEMO / SIGNOFF_REL)
        assert signoff.tester == "@demo-tester"
        assert signoff.candidate_sha == DEMO_SHA
        assert signoff.checked == [1, 2, 3, 4, 5, 6]
        assert signoff.platform.os == "windows"
        # The demo sign-off also passes the other implementation of the same spec (§6, D10).
        assert (
            signoff_state(
                signoff,
                case_id=row["evidence"]["case"],
                case_hash=row["evidence"]["case_hash"],
                candidate_sha=DEMO_SHA,
                backend=row["backend"],
                agent=row["agent"],
                model=row["model"],
            )
            == "CURRENT"
        )

    def test_every_refusal_fixture_turns_the_demo_candidate_red(self) -> None:
        """Each refusal is shown end to end: the row, the candidate and the audited reason."""
        witnessed = (
            # A second SHA's receipt lands beside the current one and never turns the row green.
            (
                "receipt-another-sha.json",
                "receipts/synthetic-soak/previous.json",
                "linux-synthetic-soak",
                "STALE",
                "another candidate SHA",
            ),
            # #1288: a receipt with no capability probe cannot prove the session its row needs.
            (
                "receipt-without-probe.json",
                "receipts/offline-check/offline-check.json",
                "linux-offline-check",
                "BLOCKED",
                "carries no executor capability probe",
            ),
            (
                "signoff-before-freeze.yaml",
                SIGNOFF_REL,
                "windows-semester-trace",
                "STALE",
                "predates the candidate freeze",
            ),
            (
                "signoff-without-tester.yaml",
                SIGNOFF_REL,
                "windows-semester-trace",
                "BLOCKED",
                "names no tester",
            ),
            (
                "signoff-with-credential.yaml",
                SIGNOFF_REL,
                "windows-semester-trace",
                "BLOCKED",
                "carries a credential",
            ),
        )
        for fixture, target, row_id, status, reason in witnessed:
            with (
                self.subTest(fixture=fixture),
                tempfile.TemporaryDirectory() as tmp,
            ):
                root = Path(tmp) / "demo"
                shutil.copytree(DEMO, root)
                shutil.copyfile(DEMO / "refusals" / fixture, root / target)
                report = self._run_demo(root, Path(tmp) / "report.json")
                rows = {row["id"]: row for row in report["rows"]}
                assert rows[row_id]["status"] == status
                assert reason in rows[row_id]["reason"]
                assert report["verdict"]["state"] == status
                assert report["release_allowed"] is False
                if fixture == "signoff-with-credential.yaml":
                    assert "demonstrationonly" not in json.dumps(report)

    def test_a_manifest_without_windows_or_with_a_linux_route_is_refused(self) -> None:
        refused = {
            "manifest-no-windows-row.json": "no required Windows row is declared",
            "manifest-linux-route-for-windows.json": (
                "windows-offline-check: route offline-check runs on another platform"
            ),
        }
        for fixture, reason in refused.items():
            with self.subTest(fixture=fixture), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "demo"
                shutil.copytree(DEMO, root)
                out = Path(tmp) / "report.json"
                code, text = run_cli(
                    "--manifest",
                    str(DEMO / "refusals" / fixture),
                    "--candidate",
                    DEMO_SHA,
                    "--receipts",
                    str(root / "receipts"),
                    "--signoffs",
                    str(root / "signoffs"),
                    "--frozen-at",
                    DEMO_FROZEN,
                    "--out",
                    str(out),
                )
                assert code == 0, text
                report = json.loads(out.read_text(encoding="utf-8"))
                assert report["verdict"] == {"state": "BLOCKED", "reason": reason}
                assert report["rows"] == []
                assert report["release_allowed"] is False


WORKFLOW = ROOT / ".github/workflows/cadence-evidence.yml"


class CadenceLaneTests(unittest.TestCase):
    """The Weekly lane publishes the verdict; nothing may read it as permission (#1288)."""

    def setUp(self) -> None:
        self.source = WORKFLOW.read_text(encoding="utf-8")
        self.job = self.source.split("\n  release-matrix:\n", 1)[1]
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)

    def _run_guard(self, report: Any, sha: str = SHA) -> subprocess.CompletedProcess[str]:
        # Exercise the exact embedded workflow guard, not a reimplementation.
        embedded = self.job.split("python3 -I - <<'GUARD'\n", 1)[1].split("\n          GUARD", 1)[0]
        lane = self.root / "release-matrix"
        lane.mkdir(exist_ok=True)
        (lane / "report.json").write_text(json.dumps(report), encoding="utf-8")
        env = {
            "RUNNER_TEMP": str(self.root),
            "CANDIDATE_SHA": sha,
            "GITHUB_STEP_SUMMARY": str(self.root / "summary.md"),
        }
        return subprocess.run(
            [sys.executable, "-I", "-"],
            input=textwrap.dedent(embedded),
            env=env,
            text=True,
            capture_output=True,
            timeout=15,
            check=False,
        )

    def test_the_lane_publishes_the_candidate_report_without_gating(self) -> None:
        assert "continue-on-error: true" in self.job
        # The candidate SHA reaches the reader through the isolated runner, and the runner
        # adds back only the directory the fetched files were written to.
        assert "\"$CANDIDATE_SHA\" <<'RUN'" in self.job
        assert '"--candidate", sys.argv[2]' in self.job
        assert "needs: [audit, candidate-inputs]" in self.job
        # The run identity keeps a re-run of the same candidate from colliding, and a
        # refused report is never published: the upload follows the guard's own outcome.
        assert (
            "name: release-matrix-${{ needs.audit.outputs.sha }}"
            "-${{ github.run_id }}-${{ github.run_attempt }}" in self.job
        )
        assert "if: ${{ always() && steps.guard.outcome == 'success' }}" in self.job
        assert "if-no-files-found: error" in self.job

    def test_no_job_needs_the_evidence_lane(self) -> None:
        jobs = yaml.safe_load(self.source)["jobs"]
        assert "release-matrix" in jobs
        for name, job in jobs.items():
            if name == "release-matrix":
                continue
            needs = job.get("needs", [])
            needs = [needs] if isinstance(needs, str) else needs
            with self.subTest(job=name):
                assert "release-matrix" not in needs

    def test_the_shipped_guard_accepts_the_real_no_evidence_report(self) -> None:
        # The verdict the lane really publishes: v1 has a required manual Windows row, so a
        # missing sign-off is BLOCKED and only the Linux rows are NOT_RUN.
        report = evaluate(
            manifest=_load_json(MANIFEST_PATH),
            receipts=[],
            signoffs=[],
            candidate_sha=SHA,
        )
        assert report.verdict == "BLOCKED"
        result = self._run_guard(report.payload())
        assert result.returncode == 0, result.stderr
        summary = (self.root / "summary.md").read_text(encoding="utf-8")
        assert "Release matrix: BLOCKED (report-only)" in summary
        assert "No release is authorized." in summary

    def test_a_report_that_claims_permission_or_another_candidate_is_refused(self) -> None:
        good = {
            "report_only": True,
            "release_allowed": False,
            "candidate_sha": SHA,
            "verdict": {"state": "BLOCKED", "reason": "no receipt for this candidate"},
        }
        for change in (
            {"release_allowed": True},
            {"report_only": False},
            {"report_only": 1},
            {"candidate_sha": OTHER},
        ):
            with self.subTest(change=change):
                result = self._run_guard({**good, **change})
                assert result.returncode != 0
                assert "::error::" in result.stderr
        assert not (self.root / "summary.md").exists()
