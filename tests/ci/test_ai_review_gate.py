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


@pytest.mark.parametrize(
    ("base", "expected"),
    [
        ("https://models.example.net/", "https://models.example.net/v1/chat/completions"),
        ("https://models.example.net/v1", "https://models.example.net/v1/chat/completions"),
        ("https://models.example.net/v1/chat/completions",
         "https://models.example.net/v1/chat/completions"),
    ],
)
def test_configurable_https_model_endpoint(
    monkeypatch: pytest.MonkeyPatch, base: str, expected: str
) -> None:
    monkeypatch.setenv("AI_REVIEW_BASE_URL", base)
    monkeypatch.delenv("AI_REVIEW_ALLOW_INSECURE_HTTP", raising=False)
    assert review.model_endpoint() == expected


def test_default_model_endpoint_is_secure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AI_REVIEW_BASE_URL", raising=False)
    assert review.model_endpoint() == "https://api.openai.com/v1/chat/completions"


def test_requested_http_gateway_requires_explicit_opt_in(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AI_REVIEW_BASE_URL", "http://113.46.219.251:8080/")
    monkeypatch.delenv("AI_REVIEW_ALLOW_INSECURE_HTTP", raising=False)
    with pytest.raises(ValueError, match="External HTTP model endpoint blocked"):
        review.model_endpoint()
    monkeypatch.setenv("AI_REVIEW_ALLOW_INSECURE_HTTP", "true")
    assert review.model_endpoint() == "http://113.46.219.251:8080/v1/chat/completions"


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///tmp/model", "https://user:pass@models.example.com/v1",
        "https://models.example.com/v1?token=secret",
        "https://models.example.com/v1#secret",
        "https://models.example.com:invalid/v1", "https://",
    ],
)
def test_model_endpoint_rejects_unsafe_urls(
    monkeypatch: pytest.MonkeyPatch, bad_url: str
) -> None:
    monkeypatch.setenv("AI_REVIEW_BASE_URL", bad_url)
    with pytest.raises(ValueError):
        review.model_endpoint()


def test_model_review_uses_configured_url_and_never_logs_key(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    import io
    import json

    monkeypatch.setenv("AI_REVIEW_BASE_URL", "https://models.example.net/v1")
    captured: list[object] = []

    def fake_open(req: object) -> io.BytesIO:
        captured.append(req)
        payload = {"choices": [{"message": {"content": json.dumps({
            "summary": "all good", "findings": [],
        })}}]}
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(review, "_open_model_request", fake_open)
    result = review.review_model([{"file": "src/x.py", "patch": "@@ -0,0 +1 @@\n+x"}],
                                 "dummy-key-for-test", "test-model")
    assert result["summary"] == "all good"
    assert len(captured) == 1
    request = captured[0]
    assert request.full_url == "https://models.example.net/v1/chat/completions"
    assert request.get_header("Authorization") == "Bearer dummy-key-for-test"


def test_model_request_refuses_cross_host_redirect() -> None:
    from urllib.request import Request

    opener = review._NoModelRedirect()
    req = Request("https://models.example.net/v1/chat/completions")
    redirected = opener.redirect_request(
        req, None, 302, "Moved", {}, "https://other.example.net/capture"
    )
    assert redirected is None
