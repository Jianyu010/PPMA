"""Strict zero-network refusals for the #1284 read-only release inventory."""

from __future__ import annotations

import http.client
import json
import socket
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any
from unittest.mock import patch

from scripts.ci_cadence import candidate_manifest
from scripts.ci_cadence_release_audit import inspect, summary

A, B = "a" * 40, "b" * 40
PINS = {
    key: "c" * 64
    for key in (
        "fixtures",
        "scenarios",
        "dependencies",
        "backend",
        "model",
        "judge",
        "test_spec_revision",
    )
}
CUTOFF = "2026-11-03T15:00:00+00:00"


def _manifest() -> str:
    value = candidate_manifest(sha=B, cutoff_at=CUTOFF, pins=PINS)
    assert value is not None
    return value


MANIFEST = _manifest()


class FakeGitHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.weekly: list[dict[str, Any]] = [
            {
                "ref": "refs/tags/weekly-2026-10-29",
                "object": {"type": "commit", "sha": A},
            }
        ]
        self.candidates: list[dict[str, Any]] = []
        self.pointer: str | None = None
        self.pointer_reads = 0
        self.weekly_reads = 0
        self.tag: dict[str, Any] = {
            "tag": "biweekly-candidate-2026-11-03",
            "object": {"type": "commit", "sha": B},
            "message": MANIFEST + "\n",
        }

    def call(self, method: str, path: str) -> Any:
        assert method == "GET", "an audit must not create, update or delete refs"
        self.calls.append((method, path))
        if path == "/git/ref/tags/latest-weekly-pass":
            self.pointer_reads += 1
            if self.pointer is None:
                raise urllib.error.HTTPError(path, 404, "Not Found", Message(), None)
            return {
                "ref": "refs/tags/latest-weekly-pass",
                "object": {"type": "commit", "sha": self.pointer},
            }
        if path == "/git/matching-refs/tags/weekly-":
            self.weekly_reads += 1
            return self.weekly
        if path == "/git/matching-refs/tags/biweekly-candidate-":
            return self.candidates
        if path == "/git/ref/tags/biweekly-candidate-2026-11-03":
            return self.candidates[0]
        if path == "/git/tags/" + ("d" * 40):
            return self.tag
        if path == "/git/tags/" + ("e" * 40):
            return {
                "tag": "weekly-2026-10-29",
                "object": {"type": "commit", "sha": A},
            }
        raise AssertionError(f"unexpected API path: {path}")

    def frozen(self) -> None:
        self.candidates = [
            {
                "ref": "refs/tags/biweekly-candidate-2026-11-03",
                "object": {"type": "tag", "sha": "d" * 40},
            }
        ]


def source() -> dict[str, Any]:
    return {"latest_proven_nightly": {"state": "PASS", "sha": A, "run_id": 17, "attempt": 2}}


def test_actual_weekly_ref_is_recorded_but_never_claimed_as_full_pass() -> None:
    gh = FakeGitHub()
    with patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden")):
        report = inspect(gh, source())
    assert report["weekly_checkpoint"]["tag"] == "weekly-2026-10-29"
    assert report["weekly_checkpoint"]["sha"] == A
    assert report["weekly_checkpoint"]["state"] == "RECORDED_UNVERIFIED"
    assert report["biweekly_candidate"]["state"] == "BLOCKED"
    assert report["latest_weekly_pointer"]["state"] == "BLOCKED"
    assert "absence and CAS progress unverified" in report["latest_weekly_pointer"]["reason"]
    assert report["stable_release"]["state"] == "BLOCKED"
    assert "No stable tag is written or approved" in summary(report)


def test_canonical_frozen_candidate_is_still_not_release_authorization() -> None:
    gh = FakeGitHub()
    gh.frozen()
    with patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden")):
        report = inspect(gh, source())
    assert report["biweekly_candidate"]["sha"] == B
    assert len(report["biweekly_candidate"]["manifest_sha256"]) == 64
    assert report["biweekly_candidate"]["state"] == "RECORDED_UNVERIFIED"
    assert report["stable_release"]["state"] == "BLOCKED"
    assert all(method == "GET" for method, _ in gh.calls)


def test_invalid_newer_weekly_tag_cannot_fall_back_to_older_green() -> None:
    gh = FakeGitHub()
    gh.weekly.append(
        {
            "ref": "refs/tags/weekly-2026-13-01",
            "object": {"type": "commit", "sha": B},
        }
    )
    assert inspect(gh, source())["weekly_checkpoint"]["state"] == "BLOCKED"


def test_invalid_newest_weekly_object_never_looks_like_proof() -> None:
    gh = FakeGitHub()
    gh.weekly.append(
        {
            "ref": "refs/tags/weekly-2026-10-30",
            "object": {"type": "tree", "sha": B},
        }
    )
    assert inspect(gh, source())["weekly_checkpoint"]["state"] == "BLOCKED"


def test_annotated_weekly_ref_is_dereferenced_without_promotion() -> None:
    gh = FakeGitHub()
    gh.weekly[0]["object"] = {"type": "tag", "sha": "e" * 40}
    report = inspect(gh, source())
    assert report["weekly_checkpoint"]["sha"] == A
    assert report["weekly_checkpoint"]["state"] == "RECORDED_UNVERIFIED"
    assert ("GET", "/git/tags/" + "e" * 40) in gh.calls


def test_future_weekly_ref_cannot_hide_a_completed_checkpoint() -> None:
    gh = FakeGitHub()
    gh.weekly.append(
        {
            "ref": "refs/tags/weekly-2099-01-01",
            "object": {"type": "commit", "sha": B},
        }
    )
    assert inspect(gh, source())["weekly_checkpoint"]["state"] == "BLOCKED"


def test_more_than_thirty_returned_weekly_refs_are_all_considered() -> None:
    # The Git matching-refs API returns the matching array, not a paginated
    # list; process every returned item rather than stopping after 30.
    gh = FakeGitHub()
    gh.weekly = [
        {
            "ref": f"refs/tags/weekly-2026-09-{day:02d}",
            "object": {"type": "commit", "sha": A},
        }
        for day in range(1, 31)
    ]
    gh.weekly.append({"ref": "refs/tags/weekly-2026-10-01", "object": {"type": "commit", "sha": B}})
    report = inspect(gh, source())
    assert report["weekly_checkpoint"]["tag"] == "weekly-2026-10-01"
    assert report["weekly_checkpoint"]["sha"] == B


def test_forged_candidate_manifest_and_wrong_sha_fail_closed() -> None:
    gh = FakeGitHub()
    gh.frozen()
    gh.tag["message"] = json.dumps({"sha": A, "cutoff": CUTOFF, "pins": PINS})
    assert inspect(gh, source())["biweekly_candidate"]["state"] == "BLOCKED"
    gh.tag["message"] = MANIFEST + "\n"
    gh.tag["object"]["sha"] = A
    assert inspect(gh, source())["biweekly_candidate"]["state"] == "BLOCKED"


def test_no_refs_and_no_nightly_are_not_green() -> None:
    gh = FakeGitHub()
    gh.weekly = []
    report = inspect(gh, {"latest_proven_nightly": {"state": "PASS", "sha": "short"}})
    assert all(
        report[key]["state"] == "BLOCKED"
        for key in (
            "latest_proven_nightly",
            "weekly_checkpoint",
            "latest_weekly_pointer",
            "biweekly_candidate",
            "stable_release",
        )
    )


def test_api_outage_never_promotes_and_never_leaks_exception_text() -> None:
    gh = FakeGitHub()

    def broken(method: str, path: str) -> Any:
        raise OSError("Authorization: Bearer private-token")

    gh.call = broken  # type: ignore[method-assign]
    report = inspect(gh, source())
    assert report["weekly_checkpoint"]["state"] == "BLOCKED"
    assert report["biweekly_candidate"]["state"] == "BLOCKED"
    assert "private-token" not in summary(report)
    assert "private-token" not in json.dumps(report)


def test_matching_alias_is_observation_only_not_a_cas_or_release_pass() -> None:
    gh = FakeGitHub()
    gh.pointer = A
    with patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden")):
        report = inspect(gh, source())
    assert report["latest_weekly_pointer"]["state"] == "RECORDED_UNVERIFIED"
    assert report["latest_weekly_pointer"]["sha"] == A
    assert gh.pointer_reads == 2
    assert report["stable_release"]["state"] == "BLOCKED"
    assert all(method == "GET" for method, _ in gh.calls)
    assert "Mutable Weekly alias" in summary(report)


def test_stale_alias_cannot_be_reported_as_latest_weekly() -> None:
    gh = FakeGitHub()
    gh.pointer = B
    report = inspect(gh, source())
    assert report["latest_weekly_pointer"]["state"] == "STALE"
    assert report["latest_weekly_pointer"]["sha"] == B
    assert report["weekly_checkpoint"]["sha"] == A
    assert report["stable_release"]["state"] == "BLOCKED"


def test_malformed_alias_ref_fails_closed_without_leaking_remote_text() -> None:
    gh = FakeGitHub()

    def malformed(method: str, path: str) -> Any:
        if path == "/git/ref/tags/latest-weekly-pass":
            return {"ref": "refs/tags/other", "object": {"type": "commit", "sha": A}}
        return FakeGitHub.call(gh, method, path)

    gh.call = malformed  # type: ignore[method-assign]
    report = inspect(gh, source())
    assert report["latest_weekly_pointer"]["state"] == "BLOCKED"
    assert "other" not in json.dumps(report)


def test_alias_changing_between_reads_blocks_observation() -> None:
    gh = FakeGitHub()
    gh.pointer = A

    def racing(method: str, path: str) -> Any:
        if path == "/git/ref/tags/latest-weekly-pass" and gh.pointer_reads == 1:
            gh.pointer = B
        return FakeGitHub.call(gh, method, path)

    gh.call = racing  # type: ignore[method-assign]
    report = inspect(gh, source())
    assert report["latest_weekly_pointer"]["state"] == "BLOCKED"
    assert report["latest_weekly_pointer"]["reason"] == "Weekly pointer changed during inventory"
    assert report["weekly_checkpoint"]["state"] == "RECORDED_UNVERIFIED"
    assert gh.pointer_reads == 2


def test_weekly_rollover_during_alias_inventory_blocks_stale_snapshot() -> None:
    gh = FakeGitHub()
    gh.pointer = A

    def racing(method: str, path: str) -> Any:
        if path == "/git/matching-refs/tags/weekly-" and gh.weekly_reads == 1:
            gh.weekly.append(
                {
                    "ref": "refs/tags/weekly-2026-10-30",
                    "object": {"type": "commit", "sha": B},
                }
            )
        return FakeGitHub.call(gh, method, path)

    gh.call = racing  # type: ignore[method-assign]
    with patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden")):
        report = inspect(gh, source())
    assert report["weekly_checkpoint"]["state"] == "BLOCKED"
    assert "sha" not in report["weekly_checkpoint"]
    assert "changed during inventory" in report["weekly_checkpoint"]["reason"]
    assert report["latest_weekly_pointer"]["state"] == "BLOCKED"
    assert gh.weekly_reads == 2
    assert all(method == "GET" for method, _ in gh.calls)


def test_checkpoint_appearing_during_alias_inventory_is_not_reported_missing() -> None:
    gh = FakeGitHub()
    gh.weekly = []

    def racing(method: str, path: str) -> Any:
        if path == "/git/matching-refs/tags/weekly-" and gh.weekly_reads == 1:
            gh.weekly.append(
                {
                    "ref": "refs/tags/weekly-2026-10-30",
                    "object": {"type": "commit", "sha": B},
                }
            )
        return FakeGitHub.call(gh, method, path)

    gh.call = racing  # type: ignore[method-assign]
    report = inspect(gh, source())
    assert report["weekly_checkpoint"]["state"] == "BLOCKED"
    assert "no recorded Weekly checkpoint" not in report["weekly_checkpoint"]["reason"]
    assert report["latest_weekly_pointer"]["state"] == "BLOCKED"
    assert gh.weekly_reads == 2


def test_older_weekly_tag_change_blocks_full_namespace_snapshot() -> None:
    """F4: a non-newest tag change must invalidate the full inventory digest."""
    gh = FakeGitHub()
    gh.pointer = A
    gh.weekly.insert(
        0,
        {"ref": "refs/tags/weekly-2026-10-28", "object": {"type": "commit", "sha": A}},
    )

    def racing(method: str, path: str) -> Any:
        if path == "/git/matching-refs/tags/weekly-" and gh.weekly_reads == 1:
            gh.weekly[0]["object"]["sha"] = B
        return FakeGitHub.call(gh, method, path)

    gh.call = racing  # type: ignore[method-assign]
    with patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden")):
        report = inspect(gh, source())
    assert report["weekly_checkpoint"]["state"] == "BLOCKED"
    assert "sha" not in report["weekly_checkpoint"]
    assert "changed during inventory" in report["weekly_checkpoint"]["reason"]
    assert report["latest_weekly_pointer"]["state"] == "BLOCKED"
    assert gh.weekly_reads == 2
    assert all(method == "GET" for method, _ in gh.calls)


def test_initial_weekly_inventory_failure_is_not_reported_as_rollover() -> None:
    """F5: recovery after a first-read error is not proof of ref movement."""
    gh = FakeGitHub()
    gh.pointer = A

    def transient_failure(method: str, path: str) -> Any:
        if path == "/git/matching-refs/tags/weekly-" and gh.weekly_reads == 0:
            gh.weekly_reads += 1
            raise OSError("Authorization: Bearer private-token")
        return FakeGitHub.call(gh, method, path)

    gh.call = transient_failure  # type: ignore[method-assign]
    with patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden")):
        report = inspect(gh, source())
    assert report["weekly_checkpoint"]["state"] == "BLOCKED"
    assert (
        "initial Weekly checkpoint inventory unavailable" in report["weekly_checkpoint"]["reason"]
    )
    assert "changed during inventory" not in report["weekly_checkpoint"]["reason"]
    assert report["latest_weekly_pointer"]["state"] == "BLOCKED"
    assert gh.weekly_reads == 2
    assert "private-token" not in json.dumps(report)
    assert all(method == "GET" for method, _ in gh.calls)


def test_rollover_with_alias_read_error_blocks_both_observations() -> None:
    """A failed alias GET must not skip the second Weekly inventory (F3)."""
    gh = FakeGitHub()

    def rollover_and_alias_error(method: str, path: str) -> Any:
        if path == "/git/ref/tags/latest-weekly-pass":
            gh.weekly.append(
                {
                    "ref": "refs/tags/weekly-2026-10-30",
                    "object": {"type": "commit", "sha": B},
                }
            )
            raise OSError("Authorization: Bearer private-token")
        return FakeGitHub.call(gh, method, path)

    gh.call = rollover_and_alias_error  # type: ignore[method-assign]
    with patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden")):
        report = inspect(gh, source())
    assert report["weekly_checkpoint"]["state"] == "BLOCKED"
    assert "sha" not in report["weekly_checkpoint"]
    assert report["latest_weekly_pointer"]["state"] == "BLOCKED"
    assert gh.weekly_reads == 2
    assert "private-token" not in json.dumps(report)
    assert all(method == "GET" for method, _ in gh.calls)


def test_transient_pointer_404_never_claims_definite_absence() -> None:
    gh = FakeGitHub()
    gh.pointer = A

    def transient_access_loss(method: str, path: str) -> Any:
        if path == "/git/ref/tags/latest-weekly-pass":
            gh.pointer_reads += 1
            raise urllib.error.HTTPError(path, 404, "Not Found", Message(), None)
        return FakeGitHub.call(gh, method, path)

    gh.call = transient_access_loss  # type: ignore[method-assign]
    report = inspect(gh, source())
    assert report["weekly_checkpoint"]["state"] == "RECORDED_UNVERIFIED"
    assert report["latest_weekly_pointer"]["state"] == "BLOCKED"
    assert "alias absent" not in report["latest_weekly_pointer"]["reason"]
    assert "unverified" in report["latest_weekly_pointer"]["reason"]
    assert gh.pointer_reads == 2
    assert gh.weekly_reads == 2


def test_alias_404_after_repo_access_loss_is_not_claimed_absent() -> None:
    gh = FakeGitHub()

    def access_lost(method: str, path: str) -> Any:
        if path == "/git/matching-refs/tags/weekly-" and gh.weekly_reads == 1:
            raise OSError("Authorization: Bearer private-token")
        return FakeGitHub.call(gh, method, path)

    gh.call = access_lost  # type: ignore[method-assign]
    with patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden")):
        report = inspect(gh, source())
    alias = report["latest_weekly_pointer"]
    assert alias["state"] == "BLOCKED"
    assert "alias absent" not in alias["reason"]
    assert "private-token" not in json.dumps(report)
    assert gh.weekly_reads == 1
    assert all(method == "GET" for method, _ in gh.calls)


def test_annotated_alias_is_outside_lightweight_cas_contract() -> None:
    gh = FakeGitHub()

    def annotated(method: str, path: str) -> Any:
        if path == "/git/ref/tags/latest-weekly-pass":
            gh.pointer_reads += 1
            return {
                "ref": "refs/tags/latest-weekly-pass",
                "object": {"type": "tag", "sha": "d" * 40},
            }
        return FakeGitHub.call(gh, method, path)

    gh.call = annotated  # type: ignore[method-assign]
    report = inspect(gh, source())
    assert report["latest_weekly_pointer"]["state"] == "BLOCKED"
    assert report["stable_release"]["state"] == "BLOCKED"
    assert all(method == "GET" for method, _ in gh.calls)


def test_truncated_alias_http_response_still_rescans_and_blocks_rollover() -> None:
    """F6: HTTPException must not escape or leave an old checkpoint in the audit."""
    gh = FakeGitHub()
    gh.pointer = A

    def truncated(method: str, path: str) -> Any:
        if path == "/git/ref/tags/latest-weekly-pass":
            gh.weekly.append(
                {
                    "ref": "refs/tags/weekly-2026-10-30",
                    "object": {"type": "commit", "sha": B},
                }
            )
            raise http.client.BadStatusLine("Authorization: Bearer private-token")
        return FakeGitHub.call(gh, method, path)

    gh.call = truncated  # type: ignore[method-assign]
    with patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden")):
        report = inspect(gh, source())
    assert report["weekly_checkpoint"]["state"] == "BLOCKED"
    assert report["latest_weekly_pointer"]["state"] == "BLOCKED"
    assert "changed during inventory" in report["latest_weekly_pointer"]["reason"]
    assert "sha" not in report["weekly_checkpoint"]
    assert gh.weekly_reads == 2
    assert "private-token" not in json.dumps(report)


def test_initial_weekly_http_exception_is_redacted_and_not_called_rollover() -> None:
    """F6/F7: an initial transport failure must remain an initial-read failure."""
    gh = FakeGitHub()
    gh.pointer = A

    def truncated(method: str, path: str) -> Any:
        if path == "/git/matching-refs/tags/weekly-" and gh.weekly_reads == 0:
            gh.weekly_reads += 1
            raise http.client.BadStatusLine("Authorization: Bearer private-token")
        return FakeGitHub.call(gh, method, path)

    gh.call = truncated  # type: ignore[method-assign]
    with patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden")):
        report = inspect(gh, source())
    assert report["weekly_checkpoint"]["state"] == "BLOCKED"
    assert "initial Weekly checkpoint inventory" in report["weekly_checkpoint"]["reason"]
    assert report["latest_weekly_pointer"]["state"] == "BLOCKED"
    assert "initial Weekly checkpoint inventory" in report["latest_weekly_pointer"]["reason"]
    assert "changed during inventory" not in report["latest_weekly_pointer"]["reason"]
    assert "private-token" not in json.dumps(report)
    assert gh.weekly_reads == 2


def test_weekly_rollover_reports_pointer_block_reason_not_alias_failure() -> None:
    """F7: when alias GET succeeds, the cause is the changed Weekly namespace."""
    gh = FakeGitHub()
    gh.pointer = A

    def rollover(method: str, path: str) -> Any:
        if path == "/git/matching-refs/tags/weekly-" and gh.weekly_reads == 1:
            gh.weekly.append(
                {
                    "ref": "refs/tags/weekly-2026-10-30",
                    "object": {"type": "commit", "sha": B},
                }
            )
        return FakeGitHub.call(gh, method, path)

    gh.call = rollover  # type: ignore[method-assign]
    with patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden")):
        report = inspect(gh, source())
    assert report["weekly_checkpoint"]["state"] == "BLOCKED"
    assert report["latest_weekly_pointer"]["state"] == "BLOCKED"
    assert "changed during inventory" in report["latest_weekly_pointer"]["reason"]
    assert "pointer inventory unavailable" not in report["latest_weekly_pointer"]["reason"]
    assert gh.pointer_reads == 2
    assert gh.weekly_reads == 2


def test_workflow_runs_inventory_on_trusted_main_without_ref_write() -> None:
    workflow = (
        Path(__file__).resolve().parents[2] / ".github/workflows/cadence-evidence.yml"
    ).read_text()
    assert "ci_cadence_release_audit.py" in workflow
    assert "--nightly-report" in workflow
    assert "promotion.json" in workflow
    assert "contents: read" in workflow
    inventory = workflow.split(
        "name: Inventory recorded Weekly and frozen candidate refs (read-only)", 1
    )[1].split("- name:", 1)[0]
    assert "continue-on-error: true" in inventory
