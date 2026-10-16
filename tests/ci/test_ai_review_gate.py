"""Offline acceptance: bounded data, validation, no approval or status permissions."""

from __future__ import annotations

from typing import Any

import pytest

from scripts import ci_ai_review as review


def test_redacts_obvious_credentials() -> None:
    assert "supersecretpassword" not in review.redact("api_key=supersecretpassword")


def test_reject_hallucinated_path() -> None:
    with pytest.raises(ValueError, match="unsupported path"):
        review.validate_review(
            {
                "summary": "x",
                "findings": [
                    {
                        "severity": "high",
                        "confidence": 0.9,
                        "file": "not-in-diff.py",
                        "line": 1,
                        "issue": "bug",
                        "evidence": "why",
                        "suggestion": "fix",
                    }
                ],
            },
            {"src/demo.py"},
        )


def test_low_confidence_does_not_become_a_finding() -> None:
    summary, findings = review.validate_review(
        {
            "summary": "possible issue",
            "findings": [
                {
                    "severity": "low",
                    "confidence": 0.2,
                    "file": "src/demo.py",
                    "line": 1,
                    "issue": "speculation",
                    "evidence": "weak",
                    "suggestion": "investigate",
                }
            ],
        },
        {"src/demo.py"},
    )
    assert summary == "possible issue"
    assert findings == []


def test_no_findings_is_not_claimed_as_certification() -> None:
    comment = review.format_comment("a" * 40, "reviewed", [])
    assert "does NOT certify correctness" in comment
    assert "advisory only" in comment
    assert review.MARKER in comment


@pytest.mark.parametrize(
    "invalid",
    [
        {},
        {"findings": "text"},
        {"findings": [None]},
        {"findings": [{"file": "x", "severity": "critical"}]},
    ],
)
def test_invalid_model_payload_rejected(invalid: Any) -> None:
    with pytest.raises(ValueError, match=r"invalid|unsupported"):
        review.validate_review(invalid, {"x"})


def test_oversize_diff_skipped_without_model_call(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_request(url: str, token: str, method: str = "GET", body: Any = None) -> Any:
        return [{"filename": "src/demo.py", "patch": "x" * (review.MAX_CHARS + 1)}]

    monkeypatch.setattr(review, "request_json", fake_request)
    data, why = review.collect_patches("ThinkFlowLab/PPMA", 1, "token")
    assert data == []
    assert why
    assert "exceeds" in why


def test_unpatchable_file_is_not_reported_as_reviewed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        review, "request_json", lambda *args, **kwargs: [{"filename": "logo.png", "patch": None}]
    )
    data, why = review.collect_patches("ThinkFlowLab/PPMA", 1, "token")
    assert data == []
    assert why
    assert "unpatchable" in why


def test_comment_upsert_is_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []

    def fake_request(url: str, token: str, method: str = "GET", body: Any = None) -> Any:
        calls.append((method, url))
        if method == "GET":
            return [
                {"id": 17, "user": {"login": "github-actions[bot]"}, "body": review.MARKER + " old"}
            ]
        return {"id": 17}

    monkeypatch.setattr(review, "request_json", fake_request)
    review.publish("ThinkFlowLab/PPMA", 275, "token", review.MARKER + " new")
    assert [method for method, _ in calls] == ["GET", "PATCH"]
    assert calls[-1][1].endswith("/issues/comments/17")
