"""#1288: the release-matrix verdict is published as evidence and never as a permission."""

from __future__ import annotations

import json
import socket
from datetime import date
from pathlib import Path
from typing import Any, cast

import pytest

from scripts import ci_cadence, ci_release, ci_release_report
from scripts import ci_release_matrix as matrix

SHA = "a" * 40
DIGEST = "sha256:" + "b" * 64
FROZEN = ci_release.Frozen("biweekly-candidate-2026-10-27", SHA, DIGEST, date(2026, 10, 27))
BIWEEKLY = {
    "ref": "biweekly-candidate-2026-11-03",
    "sha": SHA,
    "day": "2026-11-03",
    "manifest_sha256": DIGEST,
}
WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "release-ppma.yml"


class _Release:
    def __init__(self, frozen: ci_release.Frozen | None, *, error: Exception | None = None) -> None:
        self._frozen = frozen
        self._error = error

    def frozen_candidate(self) -> ci_release.Frozen | None:
        if self._error is not None:
            raise self._error
        return self._frozen


def _build(rel: _Release, *, run_id: str = "42", attempt: str = "1", head_sha: str = SHA) -> Any:
    return ci_release_report.build_report(
        cast(ci_release.Release, rel),
        repository="Jianyu010/PPMA",
        run_id=run_id,
        attempt=attempt,
        head_sha=head_sha,
    )


def test_a_pass_verdict_still_never_authorizes_a_release(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ci_release, "collected_evidence", lambda _f, *, report_sink: ([], None))
    monkeypatch.setattr(
        ci_release,
        "evidence_decision",
        lambda frozen, _evidence: ci_cadence.Decision("PASS", "all rows pass", frozen.sha),
    )
    document = _build(_Release(FROZEN))
    assert document["verdict"]["state"] == "PASS"
    assert document["report_only"] is True
    assert document["release_allowed"] is False
    assert document["candidate"] == {
        "ref": FROZEN.ref,
        "sha": SHA,
        "day": "2026-10-27",
        "manifest_sha256": DIGEST,
    }
    assert document["run"] == {"id": "42", "attempt": "1", "head_sha": SHA}


def test_the_matrix_report_reaches_the_artifact_but_stays_advisory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def collect(_frozen: ci_release.Frozen, *, report_sink: Any) -> Any:
        report_sink(matrix.Report(SHA, "r1", "b" * 64, "PASS", "rows pass"))
        return [], None

    monkeypatch.setattr(ci_release, "collected_evidence", collect)
    monkeypatch.setattr(
        ci_release,
        "evidence_decision",
        lambda frozen, _evidence: ci_cadence.Decision("PASS", "all rows pass", frozen.sha),
    )
    document = _build(_Release(FROZEN))
    assert document["matrix"]["candidate_sha"] == SHA
    assert document["matrix"]["release_allowed"] is False
    assert document["matrix"]["verdict"]["state"] == "PASS"


@pytest.mark.parametrize(
    ("run_id", "attempt", "head_sha"),
    [("", "1", SHA), ("0", "1", SHA), ("42", "", SHA), ("42", "1", "not-a-sha")],
)
def test_an_invalid_run_identity_is_blocked_before_the_api(
    run_id: str, attempt: str, head_sha: str
) -> None:
    document = _build(
        _Release(FROZEN, error=AssertionError("the API must not be reached")),
        run_id=run_id,
        attempt=attempt,
        head_sha=head_sha,
    )
    assert document["verdict"]["state"] == "BLOCKED"
    assert document["release_allowed"] is False
    assert document["biweekly_weekly_checkpoint"]["state"] == "BLOCKED"


def test_no_frozen_candidate_is_blocked_not_invented() -> None:
    document = _build(_Release(None))
    assert document["verdict"]["state"] == "BLOCKED"
    assert document["candidate"] is None
    assert document["matrix"] is None
    assert document["biweekly_weekly_checkpoint"]["state"] == "NOT_DUE"


def test_an_unreadable_candidate_is_blocked_with_its_error_class() -> None:
    document = _build(_Release(None, error=ValueError("tag is absent")))
    assert document["verdict"]["state"] == "BLOCKED"
    assert "ValueError" in document["verdict"]["reason"]
    assert document["biweekly_weekly_checkpoint"]["state"] == "BLOCKED"


def test_main_writes_a_blocked_document_without_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "GITHUB_REPOSITORY"):
        monkeypatch.delenv(name, raising=False)
    out = tmp_path / "report.json"
    assert ci_release_report.main(["--out", str(out)]) == 0
    document = json.loads(out.read_text(encoding="utf-8"))
    assert document["verdict"]["state"] == "BLOCKED"
    assert document["report_only"] is True
    assert document["release_allowed"] is False
    assert document["biweekly_weekly_checkpoint"]["state"] == "BLOCKED"


def test_the_workflow_keeps_the_verdict_without_gating_on_it() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    report = workflow.split("- name: Report the release-matrix verdict", 1)[1].split(
        "- name: Keep the release-matrix verdict", 1
    )[0]
    keep = workflow.split("- name: Keep the release-matrix verdict", 1)[1].split(
        "- name: Publish a merged release", 1
    )[0]
    assert "ci_release_report --out" in report
    assert "continue-on-error: true" in report
    assert "GITHUB_RUN_ATTEMPT: ${{ github.run_attempt }}" in report
    assert "release-matrix-${{ github.sha }}-${{ github.run_id }}-${{ github.run_attempt }}" in keep
    assert "retention-days: 365" in keep
    assert "if-no-files-found: error" in keep
    # The release gate itself is unchanged: publish is not conditioned on this report.
    publish = workflow.split("- name: Publish a merged release", 1)[1].split("run:", 1)[0]
    assert "if:" not in publish


def test_a_full_biweekly_pass_only_defers_its_weekly_checkpoint() -> None:
    """D11: release-week biweekly earns a rollback point, not an immediate ref write."""
    candidate = BIWEEKLY
    report = matrix.Report(
        SHA,
        "r1",
        "b" * 64,
        "PASS",
        "all required rows pass",
        rows=(
            matrix.RowResult("windows-desktop", True, "PASS", "verified"),
            matrix.RowResult("macos-optional", False, "BLOCKED", "optional runner absent"),
        ),
    )
    document = ci_release_report.envelope(
        repository="Jianyu010/PPMA",
        run_id="42",
        attempt="1",
        head_sha=SHA,
        candidate=candidate,
        verdict="PASS",
        reason="complete",
        report=report,
        observed_on=date(2026, 11, 5),
    )
    assert document["biweekly_weekly_checkpoint"] == {
        "state": "AWAITING_TRUSTED_OBSERVER",
        "ref": "weekly-2026-11-03",
        "reason": "post-signoff Actions proof and create-only ref observer not yet installed",
    }
    assert document["report_only"] is True
    assert document["release_allowed"] is False


@pytest.mark.parametrize(
    ("candidate", "verdict", "report", "state"),
    [
        (None, "BLOCKED", None, "BLOCKED"),
        (BIWEEKLY, "BLOCKED", None, "BLOCKED"),
        (BIWEEKLY, "FAIL", None, "BLOCKED"),
        (BIWEEKLY, "PASS", None, "BLOCKED"),
        (
            BIWEEKLY,
            "PASS",
            matrix.Report("c" * 40, "r1", "b" * 64, "PASS", "wrong SHA"),
            "BLOCKED",
        ),
        (
            BIWEEKLY,
            "PASS",
            matrix.Report(SHA, "r1", "b" * 64, "PASS", "no required rows"),
            "BLOCKED",
        ),
        (
            BIWEEKLY,
            "PASS",
            matrix.Report(
                SHA,
                "r1",
                "b" * 64,
                "PASS",
                "bad Windows",
                rows=(matrix.RowResult("windows-desktop", True, "BLOCKED", "no session"),),
            ),
            "BLOCKED",
        ),
        (
            {**BIWEEKLY, "day": "2026-11-04", "ref": "biweekly-candidate-2026-11-04"},
            "PASS",
            None,
            "BLOCKED",
        ),
        (
            {**BIWEEKLY, "day": "2026-11-31", "ref": "biweekly-candidate-2026-11-31"},
            "PASS",
            None,
            "BLOCKED",
        ),
        ({**BIWEEKLY, "sha": "bad"}, "PASS", None, "BLOCKED"),
        ({**BIWEEKLY, "manifest_sha256": "bad"}, "PASS", None, "BLOCKED"),
        ({**BIWEEKLY, "ref": "biweekly-candidate-2026-10-27"}, "PASS", None, "BLOCKED"),
    ],
)
def test_unproven_or_stale_biweekly_never_earns_a_checkpoint(
    candidate: dict[str, str] | None,
    verdict: str,
    report: matrix.Report | None,
    state: str,
) -> None:
    result = ci_release_report.checkpoint_obligation(
        candidate, verdict, report, observed_on=date(2026, 11, 5)
    )
    assert result["state"] == state
    assert result["state"] != "PASS"


def test_only_explicitly_verified_absence_is_not_due() -> None:
    unknown = ci_release_report.checkpoint_obligation(None, "BLOCKED", None)
    known_absent = ci_release_report.checkpoint_obligation(
        None, "BLOCKED", None, candidate_known=True
    )
    assert unknown["state"] == "BLOCKED"
    assert known_absent["state"] == "NOT_DUE"


@pytest.mark.parametrize(
    ("observed_on", "expected"),
    [
        (None, "BLOCKED"),
        (date(2026, 11, 2), "BLOCKED"),  # Monday: candidate is in the future
        (date(2026, 11, 3), "AWAITING_TRUSTED_OBSERVER"),
        (date(2026, 11, 5), "AWAITING_TRUSTED_OBSERVER"),
        (date(2026, 11, 8), "AWAITING_TRUSTED_OBSERVER"),
        (date(2026, 11, 9), "BLOCKED"),  # following week is stale
        (date(2026, 10, 30), "BLOCKED"),  # previous release week
    ],
)
def test_biweekly_obligation_is_bounded_to_the_observed_release_week(
    observed_on: date | None, expected: str
) -> None:
    report = matrix.Report(
        SHA,
        "r1",
        "b" * 64,
        "PASS",
        "complete",
        rows=(matrix.RowResult("windows-desktop", True, "PASS", "verified"),),
    )
    decision = ci_release_report.checkpoint_obligation(
        BIWEEKLY, "PASS", report, observed_on=observed_on
    )
    assert decision["state"] == expected
    assert decision["state"] != "PASS"
    if expected == "BLOCKED":
        assert decision["ref"] is None


def test_previous_tuesday_candidate_is_stale_even_with_green_matrix() -> None:
    candidate = {
        **BIWEEKLY,
        "day": "2026-10-27",
        "ref": "biweekly-candidate-2026-10-27",
    }
    report = matrix.Report(
        SHA,
        "r1",
        "b" * 64,
        "PASS",
        "complete",
        rows=(matrix.RowResult("windows-desktop", True, "PASS", "verified"),),
    )
    decision = ci_release_report.checkpoint_obligation(
        candidate, "PASS", report, observed_on=date(2026, 11, 5)
    )
    assert decision["state"] == "BLOCKED"
    assert decision["ref"] is None


def test_checkpoint_obligation_never_uses_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbid_network(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("network access forbidden in checkpoint tests")

    monkeypatch.setattr(socket.socket, "connect", forbid_network)
    report = matrix.Report(
        SHA,
        "r1",
        "b" * 64,
        "PASS",
        "complete",
        rows=(matrix.RowResult("windows-desktop", True, "PASS", "verified"),),
    )
    assert (
        ci_release_report.checkpoint_obligation(
            BIWEEKLY, "PASS", report, observed_on=date(2026, 11, 5)
        )["state"]
        == "AWAITING_TRUSTED_OBSERVER"
    )
    assert ci_release_report.checkpoint_obligation(None, "BLOCKED", None)["state"] == "BLOCKED"


def test_unexpected_release_api_failure_cannot_claim_not_due(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "Jianyu010/PPMA")
    monkeypatch.setenv("GITHUB_TOKEN", "fake-offline-token")
    monkeypatch.setattr(
        ci_release_report,
        "GitHub",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("offline simulated failure")),
    )
    out = tmp_path / "release-report.json"
    assert ci_release_report.main(["--out", str(out)]) == 0
    document = json.loads(out.read_text(encoding="utf-8"))
    assert document["verdict"]["state"] == "BLOCKED"
    assert document["biweekly_weekly_checkpoint"]["state"] == "BLOCKED"
    assert document["release_allowed"] is False
