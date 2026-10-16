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
