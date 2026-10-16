"""Exercise actual advisory orchestration with offline API/model boundaries."""

from typing import Any

import pytest

from scripts import ci_ai_review as review


@pytest.fixture
def enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in {
        "AI_REVIEW_ENABLED": "true",
        "AI_REVIEW_API_KEY": "test-only",
        "GITHUB_REPOSITORY": "ThinkFlowLab/PPMA",
        "PR_NUMBER": "230",
        "GH_TOKEN": "test-only",
        "PR_HEAD_SHA": "a" * 40,
    }.items():
        monkeypatch.setenv(key, value)


@pytest.mark.parametrize("skip", [None, "binary file"])
@pytest.mark.parametrize("stale", [False, True])
def test_current_head_only_is_published(
    enabled: None,
    monkeypatch: pytest.MonkeyPatch,
    skip: str | None,
    stale: bool,
) -> None:
    model: list[bool] = []
    published: list[str] = []
    monkeypatch.setattr(
        review,
        "collect_patches",
        lambda *a: (
            [
                {
                    "file": "src/sample.py",
                    "patch": "+value = 1",
                }
            ],
            skip,
        ),
    )

    def reply(*args: Any) -> dict[str, Any]:
        model.append(True)
        return {"summary": "offline", "findings": []}

    monkeypatch.setattr(review, "review_model", reply)
    monkeypatch.setattr(
        review,
        "request_json",
        lambda *a: {
            "head": {"sha": ("b" if stale else "a") * 40},
        },
    )
    monkeypatch.setattr(review, "publish", lambda repo, number, token, body: published.append(body))
    assert review.main() == 0
    assert bool(model) == (skip is None)
    assert bool(published) == (not stale)
    if published:
        assert "a" * 40 in published[0]
        assert "test-only" not in published[0]


@pytest.mark.parametrize("mode", ["disabled", "missing_key"])
def test_unconfigured_review_never_reads_or_sends_patches(
    enabled: None,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    monkeypatch.setenv("AI_REVIEW_ENABLED" if mode == "disabled" else "AI_REVIEW_API_KEY", "")
    calls: list[bool] = []
    monkeypatch.setattr(review, "collect_patches", lambda *a: calls.append(True))
    assert review.main() == 0
    assert calls == []


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("GITHUB_REPOSITORY", "invalid/repo/escape"),
        ("PR_HEAD_SHA", "not-a-sha"),
    ],
)
def test_invalid_identity_fails_before_network(
    enabled: None,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    value: str,
) -> None:
    monkeypatch.setenv(field, value)
    with pytest.raises(ValueError, match="invalid"):
        review.main()


def test_multibatch_review_covers_every_file(
    enabled: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    patches = [
        {"file": f"src/sample_{n}.py", "patch": "@@ -0,0 +1 @@\n+value = 1"}
        for n in range(review.MAX_FILES + 10)
    ]
    sizes: list[int] = []

    def fake_model(parts: list[dict[str, str]], key: str, model: str) -> dict[str, Any]:
        sizes.append(len(parts))
        return {"summary": "reviewed", "findings": []}

    monkeypatch.setattr(review, "review_model", fake_model)
    summary, findings, batches, count = review.review_all(patches, "test", "test")
    assert summary and findings == [] and count == 0
    assert batches == 2
    assert sizes == [review.MAX_FILES, 10]


def test_changed_line_validation_rejects_hallucinated_location(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch = {"file": "src/sample.py", "patch": "@@ -5,0 +6 @@\n+value = 1"}
    monkeypatch.setattr(
        review,
        "review_model",
        lambda *a: {"summary": "x", "findings": [{
            "severity": "high", "confidence": 0.9, "file": "src/sample.py",
            "line": 999, "issue": "bug", "evidence": "wrong line", "suggestion": "fix",
        }]},
    )
    with pytest.raises(ValueError, match="unsupported"):
        review.review_all([patch], "test", "test")
    assert review.changed_lines(patch["patch"]) == {6}


def test_one_failed_model_batch_cannot_claim_complete(
    enabled: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        review, "collect_patches", lambda *a: (
            [{"file": "src/sample.py", "patch": "@@ -0,0 +1 @@\n+value = 1"}], None
        )
    )
    monkeypatch.setattr(
        review, "review_model",
        lambda *a: (_ for _ in ()).throw(ValueError("bad JSON")),
    )
    monkeypatch.setattr(review, "request_json", lambda *a: {"head": {"sha": "a" * 40}})
    comments: list[str] = []
    monkeypatch.setattr(review, "publish", lambda *a: comments.append(a[-1]))
    assert review.main() == 0
    assert "Review incomplete" in comments[0]
    assert "Complete text-diff coverage" not in comments[0]


def test_more_than_comment_budget_is_disclosed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    finding = {
        "severity": "high", "confidence": 0.9, "file": "src/sample.py",
        "line": 1, "issue": "bug", "evidence": "proof", "suggestion": "fix",
    }
    monkeypatch.setattr(
        review, "review_model",
        lambda *a: {"summary": "x", "findings": [finding] * review.MAX_FINDINGS},
    )
    patches = [
        {"file": "src/sample.py", "patch": "@@ -0,0 +1 @@\n+value = 1"}
        for _ in range(review.MAX_FILES + 1)
    ]
    _, findings, batches, count = review.review_all(patches, "test", "test")
    assert batches == 2 and count == 16 and len(findings) == review.MAX_FINDINGS
    comment = review.format_comment("a" * 40, "x", findings, total_findings=count)
    assert "8 additional findings" in comment
    assert "human triage" in comment


def test_changed_file_pagination_uses_all_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_request(url: str, token: str, method: str = "GET", body: Any = None) -> Any:
        page = int(url.split("page=")[-1])
        count = 100 if page == 1 else 15
        start = 0 if page == 1 else 100
        return [
            {"filename": f"src/file_{n}.py", "patch": "@@ -0,0 +1 @@\n+pass"}
            for n in range(start, start + count)
        ]

    monkeypatch.setattr(review, "request_json", fake_request)
    patches, reason = review.collect_patches("ThinkFlowLab/PPMA", 230, "test")
    assert reason is None and len(patches) == 115
    assert len(review.partition_patches(patches)) == 3


def test_comment_upsert_searches_later_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    def fake_request(url: str, token: str, method: str = "GET", body: Any = None) -> Any:
        seen.append(f"{method} {url}")
        if method == "GET" and "page=1" in url:
            return [{"id": n, "user": {"login": "someone"}, "body": "ok"} for n in range(100)]
        if method == "GET":
            return [{"id": 800, "user": {"login": "github-actions[bot]"}, "body": review.MARKER}]
        return {"id": 800}

    monkeypatch.setattr(review, "request_json", fake_request)
    review.publish("ThinkFlowLab/PPMA", 230, "test", "new")
    assert len(seen) == 3
    assert "page=2" in seen[1] and seen[-1].startswith("PATCH ")
    assert not any(item.startswith("POST ") for item in seen)


def test_receipt_is_complete_only_for_every_valid_batch() -> None:
    patch = {"file": "src/sample.py", "patch": "@@ -0,0 +1 @@\n+pass"}
    complete = review.build_receipt("a" * 40, [patch], [], 1, 0)
    assert complete["sha"] == "a" * 40
    assert complete["coverage"] == "complete" and complete["reviewed_files"] == 1
    assert complete["omitted_findings"] == 0
    incomplete = review.build_receipt("a" * 40, [patch], [], skip="invalid model")
    assert incomplete["coverage"] == "incomplete"
    assert incomplete["reviewed_files"] == 0 and incomplete["omitted_findings"] is None


def test_model_overproducing_findings_is_not_silently_truncated() -> None:
    findings = [{
        "severity": "low", "confidence": 0.99, "file": "src/sample.py",
        "line": 1, "issue": "x", "evidence": "y", "suggestion": "z",
    }] * (review.MAX_FINDINGS + 1)
    with pytest.raises(ValueError, match="per-batch findings limit"):
        review.validate_review({"summary": "x", "findings": findings}, {"src/sample.py"})


def test_added_source_line_starting_with_plus_is_not_mistaken_for_diff_header() -> None:
    assert review.changed_lines("@@ -0,0 +1 @@\n+++counter") == {1}
