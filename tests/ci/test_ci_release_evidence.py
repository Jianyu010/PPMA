"""The #1288 evidence reader: authenticated artifacts only, bound to one frozen candidate."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from datetime import date
from typing import Any
from unittest.mock import patch

from scripts import ci_cadence, ci_release_evidence

SHA = "a" * 40
DIGEST = "b" * 64
OTHER_SHA = "c" * 40
CASE = "core-confidence/semester-long-trace"
CASE_HASH = "81aab4d836fba150f0a53b6987e01204f0f2697b8eebd1e1caeb6af873096f84"
FROZEN_DAY = date(2026, 11, 3)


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
        "tested_sha": SHA,
        "runner": {"os": "linux", "environment": "self-hosted"},
        "budget": {"max_calls": 0, "timeout_seconds": 3600},
        "artifact_digest": DIGEST,
        "capabilities": capability(),
    }
    body.update(changes)
    return body


def signoff(**changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "schema": "ppma-manual-signoff-v1",
        "case": CASE,
        "case_hash": CASE_HASH,
        "candidate_sha": SHA,
        "manifest_sha256": DIGEST,
        "tester": "@owner",
        "signed_at": "2026-11-04T10:00:00+08:00",
        "platform": {"os": "windows", "session": "interactive-desktop"},
        "backend": "openai-compat",
        "agent": "openai",
        "model": "DeepSeek-V4.1-Flash-1017",
        "checked": ["reminder moved", "note written"],
        "recording": "https://example.invalid/run.mp4",
        "verdict": "PASS",
    }
    body.update(changes)
    return body


def manifest(*rows: dict[str, Any]) -> dict[str, Any]:
    declared = list(rows) or [
        {
            "id": "linux-offline-check",
            "platform": "linux",
            "backend": "fake",
            "required": True,
            "native_display": False,
            "evidence": {"kind": "e2e-receipt", "route": "offline-check"},
            "executor": {"session": "headless"},
            "timeout_seconds": 3600,
            "max_calls": 0,
        },
        {
            "id": "windows-semester-trace",
            "platform": "windows",
            "backend": "openai-compat",
            "required": True,
            "native_display": True,
            "evidence": {
                "kind": "manual-signoff",
                "case": CASE,
                "case_hash": CASE_HASH,
            },
            "executor": {"session": "interactive-desktop"},
            "timeout_seconds": 10800,
            "max_calls": 300,
            "agent": "openai",
            "model": "DeepSeek-V4.1-Flash-1017",
        },
    ]
    return {
        "schema": "ppma-release-matrix-v1",
        "revision": "v1",
        "policy": {"status": "proposed", "issue": 1288, "decided_by": 1283},
        "rows": declared,
    }


def archive(
    name: str, document: dict[str, Any], *, digest: str | None = None
) -> tuple[dict[str, Any], bytes]:
    """The API's artifact entry and the archive the reader downloads, hashed as GitHub would."""
    buffer = io.BytesIO()
    suffix = ".yaml" if name.startswith("manual-signoff-") else ".json"
    with zipfile.ZipFile(buffer, "w") as bundle:
        bundle.writestr(f"{name}{suffix}", json.dumps(document))
    payload = buffer.getvalue()
    claimed = digest or hashlib.sha256(payload).hexdigest()
    return (
        {
            "name": name,
            "expired": False,
            "digest": f"sha256:{claimed}",
            "archive_download_url": f"https://api.github.com/artifacts/{name}",
            "workflow_run": {
                "id": 43 if name.startswith("manual-signoff-") else 42,
                "head_branch": "main",
                "head_sha": SHA,
                "repository_id": 1,
                "head_repository_id": 1,
            },
        },
        payload,
    )


def trusted_run(run_id: int, *, signoff_run: bool) -> dict[str, Any]:
    return {
        "id": run_id,
        "run_attempt": 2,
        "head_branch": "main",
        "head_sha": SHA,
        "status": "completed",
        "conclusion": "success",
        "repository": {"id": 1, "full_name": "Jianyu010/PPMA"},
        "head_repository": {"id": 1, "full_name": "Jianyu010/PPMA"},
        "path": (
            ".github/workflows/manual-signoff.yml"
            if signoff_run
            else ".github/workflows/nightly.yml"
        ),
        "event": "workflow_dispatch",
        "actor": {"login": "Jianyu010" if signoff_run else "github-actions[bot]"},
    }


def collect(
    *archives: tuple[dict[str, Any], bytes],
    rows: dict[str, Any] | None = None,
    sha: str = SHA,
    digest: str = DIGEST,
    runs: dict[int, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    listed = [entry for entry, _ in archives]
    payloads = {entry["archive_download_url"]: body for entry, body in archives}
    known_runs = (
        runs
        if runs is not None
        else {
            42: trusted_run(42, signoff_run=False),
            43: trusted_run(43, signoff_run=True),
        }
    )
    return ci_release_evidence.collect(
        frozen_sha=sha,
        frozen_digest=digest,
        frozen_day=FROZEN_DAY,
        manifest=rows or manifest(),
        listed=listed,
        fetch=lambda url: payloads[url],
        run_metadata=lambda run_id: known_runs.get(run_id, {}),
    )


def test_authored_artifacts_release_the_candidate() -> None:
    """The whole path: two authenticated artifacts become the rows the release gate accepts."""
    rows, signed = collect(
        archive("e2e-evidence-1288-offline-check-1-1", receipt()),
        archive(f"manual-signoff-{SHA}-windows", signoff()),
    )
    assert signed == {
        "verified": True,
        "sha": SHA,
        "manifest_sha256": DIGEST,
        "result": "PASS",
        # #2100: the pins the owner signed, for the checkpoint manifest to pin without inventing.
        "backend": "openai-compat",
        "agent": "openai",
        "model": "DeepSeek-V4.1-Flash-1017",
    }
    assert {row["id"]: row["result"] for row in rows} == {
        "linux-offline-check": "PASS",
        "windows-semester-trace": "PASS",
    }
    assert all(row["sha"] == SHA and row["manifest_sha256"] == DIGEST for row in rows)
    assert all(row["verified"] is True for row in rows)
    assert all(len(row["artifact_sha256"]) == 64 for row in rows)
    desktop = {row["id"]: row for row in rows}["windows-semester-trace"]
    assert desktop["native_gui_required"] is True
    assert desktop["real_desktop"] is True
    decision = ci_cadence.release_evidence(
        frozen=ci_cadence.Decision("PASS", "frozen", SHA, "biweekly/candidate", DIGEST),
        release_parent_sha=SHA,
        manifest_digest=DIGEST,
        required_rows=rows,
        manual_signoff=signed,
        policy_approved=True,
    )
    assert decision.state == "PASS", decision.reason


def test_a_matching_digest_from_a_pr_workflow_is_not_release_evidence() -> None:
    entry, payload = archive(f"manual-signoff-{SHA}-windows", signoff())
    forged = trusted_run(43, signoff_run=True)
    forged["path"] = ".github/workflows/untrusted-pr.yml"
    forged["event"] = "pull_request"
    assert collect((entry, payload), runs={43: forged}) == ([], None)


def test_a_signoff_uploaded_by_a_non_owner_is_not_release_evidence() -> None:
    entry, payload = archive(f"manual-signoff-{SHA}-windows", signoff())
    forged = trusted_run(43, signoff_run=True)
    forged["actor"] = {"login": "not-owner"}
    assert collect((entry, payload), runs={43: forged}) == ([], None)


def test_artifact_run_identity_mismatch_is_not_release_evidence() -> None:
    entry, payload = archive("e2e-evidence-1288-offline-check-1-1", receipt())
    entry["workflow_run"]["head_sha"] = OTHER_SHA
    assert collect((entry, payload)) == ([], None)
    entry["workflow_run"]["head_sha"] = SHA
    entry["workflow_run"]["repository_id"] = 999
    assert collect((entry, payload)) == ([], None)
    del entry["workflow_run"]
    assert collect((entry, payload)) == ([], None)


def test_json_signoff_with_yaml_suffix_needs_no_pyyaml() -> None:
    document = signoff()
    with patch.dict("sys.modules", {"yaml": None}):
        assert ci_release_evidence._load(json.dumps(document), True) == document
        assert ci_release_evidence._load("verdict: PASS", True) is None


def test_a_tampered_artifact_is_not_evidence() -> None:
    entry, payload = archive(f"manual-signoff-{SHA}-windows", signoff())
    entry["digest"] = "sha256:" + "d" * 64
    assert collect((entry, payload)) == ([], None)


def test_another_candidates_documents_are_dropped() -> None:
    stale = signoff(candidate_sha=OTHER_SHA, manifest_sha256="e" * 64)
    # The name still says our SHA, so only the document's own binding can refuse it.
    assert collect(archive(f"manual-signoff-{SHA}-windows", stale)) == ([], None)


def test_a_duplicate_manifest_digest_does_not_bind() -> None:
    assert collect(archive(f"manual-signoff-{SHA}-windows", signoff(manifest_sha256="e" * 64))) == (
        [],
        None,
    )


def test_a_failure_verdict_wins_over_a_pass() -> None:
    _, signed = collect(
        archive(f"manual-signoff-{SHA}-windows", signoff()),
        archive(f"manual-signoff-{SHA}-macos", signoff(verdict="FAIL")),
    )
    assert signed is not None
    assert signed["result"] == "FAIL"


def test_optional_macos_failure_cannot_block_required_signoff() -> None:
    declared = manifest()
    declared["rows"].append(
        {
            **declared["rows"][1],
            "id": "macos-semester-trace",
            "platform": "macos",
            "required": False,
        }
    )
    optional = signoff(platform={"os": "macos", "session": "interactive-desktop"}, verdict="FAIL")
    rows, signed = collect(
        archive(f"manual-signoff-{SHA}-windows", signoff()),
        archive(f"manual-signoff-{SHA}-macos", optional),
        rows=declared,
    )
    assert signed is not None
    assert signed["result"] == "PASS"
    assert {row["id"] for row in rows} == {
        "linux-offline-check",
        "windows-semester-trace",
    }
    assert {row["id"]: row["result"] for row in rows}["windows-semester-trace"] == "PASS"


def test_optional_only_signoff_cannot_satisfy_required_manual_proof() -> None:
    declared = manifest()
    declared["rows"].append(
        {
            **declared["rows"][1],
            "id": "macos-semester-trace",
            "platform": "macos",
            "required": False,
        }
    )
    optional = signoff(platform={"os": "macos", "session": "interactive-desktop"})
    rows, signed = collect(archive(f"manual-signoff-{SHA}-macos", optional), rows=declared)
    assert signed is None
    # A missing required manual sign-off is BLOCKED, not NOT_RUN (D10).
    assert {row["id"]: row["result"] for row in rows}["windows-semester-trace"] == "BLOCKED"


def test_a_desktop_row_needs_the_session_the_document_claims() -> None:
    """A sign-off silent about its session cannot prove a native-GUI row."""
    unsigned_platform = signoff(platform={"os": "windows"})
    rows, _ = collect(archive(f"manual-signoff-{SHA}-windows", unsigned_platform))
    desktop = {row["id"]: row for row in rows}["windows-semester-trace"]
    assert desktop["real_desktop"] is False


def test_no_authenticated_document_reports_no_evidence() -> None:
    assert collect() == ([], None)


def test_an_invalid_candidate_reports_no_evidence() -> None:
    assert collect(archive(f"manual-signoff-{SHA}-windows", signoff()), sha="not-a-sha") == (
        [],
        None,
    )
    assert collect(archive(f"manual-signoff-{SHA}-windows", signoff()), digest="short") == (
        [],
        None,
    )


def test_the_same_matrix_verdict_is_observable_for_report_only_publication() -> None:
    """#1288: the release job keeps the verdict the gate used, without changing the gate."""
    entry, payload = archive("e2e-evidence-1288-offline-check-1-1", receipt())
    held: list[Any] = []
    rows, signed = ci_release_evidence.collect(
        frozen_sha=SHA,
        frozen_digest=DIGEST,
        frozen_day=FROZEN_DAY,
        manifest=manifest(),
        listed=[entry],
        fetch=lambda _url: payload,
        run_metadata=lambda run_id: trusted_run(42, signoff_run=False) if run_id == 42 else {},
        report_sink=held.append,
    )
    assert rows
    assert signed is None
    assert [report.payload()["release_allowed"] for report in held] == [False]
    assert held[0].payload()["candidate_sha"] == SHA


def test_the_accepted_digests_name_the_trusted_run_and_which_are_receipts() -> None:
    """#2100: the manifest pins a run identity, and only receipts recorded an environment."""
    held: list[dict[str, Any]] = []
    # The receipt's name ends with the run and attempt that uploaded it; the trusted run now
    # reports attempt 2, which came later. The artifact's own attempt is what pins the evidence.
    evidence = archive("e2e-evidence-1288-offline-check-42-1", receipt())
    signoff_entry = archive(f"manual-signoff-{SHA}-windows", signoff())
    ci_release_evidence.collect(
        frozen_sha=SHA,
        frozen_digest=DIGEST,
        frozen_day=FROZEN_DAY,
        manifest=manifest(),
        listed=[evidence[0], signoff_entry[0]],
        fetch=lambda url: {
            evidence[0]["archive_download_url"]: evidence[1],
            signoff_entry[0]["archive_download_url"]: signoff_entry[1],
        }[url],
        run_metadata=lambda run_id: trusted_run(run_id, signoff_run=run_id == 43),
        provenance_sink=held.append,
    )
    assert [(source["run_id"], source["run_attempt"], source["receipt"]) for source in held] == [
        (42, 1, True),
        (43, 2, False),
    ]
    assert all(source["digest"].startswith("sha256:") for source in held)


def test_another_candidates_receipt_is_not_provenance() -> None:
    """#2100: a digests-valid receipt that binds elsewhere cannot pin its Nightly's environment."""
    held: list[dict[str, Any]] = []
    mine = receipt()
    theirs = receipt(tested_sha=OTHER_SHA)
    entry, payload = archive("e2e-evidence-1288-offline-check-42-1", theirs)
    ci_release_evidence.collect(
        frozen_sha=SHA,
        frozen_digest=DIGEST,
        frozen_day=FROZEN_DAY,
        manifest=manifest(),
        listed=[entry],
        fetch=lambda _url: payload,
        run_metadata=lambda run_id: trusted_run(run_id, signoff_run=False),
        provenance_sink=held.append,
    )
    assert mine["tested_sha"] == SHA
    assert held == []


def test_the_sink_is_not_called_when_no_document_authenticates() -> None:
    held: list[Any] = []
    assert ci_release_evidence.collect(
        frozen_sha=SHA,
        frozen_digest=DIGEST,
        frozen_day=FROZEN_DAY,
        manifest=manifest(),
        listed=[],
        fetch=lambda _url: b"",
        report_sink=held.append,
    ) == ([], None)
    assert held == []
