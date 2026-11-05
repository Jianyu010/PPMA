"""Zero-network tests for bounded per-attempt inference observations (#1287)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.scenarios.observed_usage import observed_inference_usage


def _status(tmp_path: Path, value: object) -> None:
    (tmp_path / "status.json").write_text(json.dumps(value), encoding="utf-8")


def test_allowlisted_counters_preserve_unknown_cache(tmp_path: Path) -> None:
    _status(
        tmp_path,
        {
            "private_prompt": "do-not-publish-this",
            "inference": {
                "live": {
                    "calls": 2,
                    "input_tokens": 123,
                    "output_tokens": 45,
                    "cache_read_tokens": 21,
                    "cache_write_tokens": 0,
                    "cache_unreported": {"read": 0, "write": 2},
                },
                "classes": {
                    "interactive": {"asks": 2, "cost_usd": 0.012},
                    "background": {"asks": 0, "cost_usd": None},
                },
            },
        },
    )
    observed = observed_inference_usage(tmp_path)
    assert observed == {
        "source": "status_inference_live",
        "model_calls": 2,
        "input_tokens": 123,
        "output_tokens": 45,
        "cache_read_tokens": 21,
        "cache_write_tokens": None,
        "cost_usd": 0.012,
        # Provider latencies stay explicit unknowns when unobserved (#2052).
        "first_answer_seconds": None,
        "complete_seconds": None,
    }
    assert "do-not-publish-this" not in json.dumps(observed)


def test_unknown_provider_cost_and_cache_remain_null(tmp_path: Path) -> None:
    _status(
        tmp_path,
        {
            "inference": {
                "live": {
                    "calls": 2,
                    "input_tokens": 123,
                    "output_tokens": 45,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                    "cache_unreported": {"read": 1, "write": 0},
                },
                "classes": {
                    "interactive": {"asks": 1, "cost_usd": 0.02},
                    "background": {"asks": 1, "cost_usd": None},
                },
            }
        },
    )
    observed = observed_inference_usage(tmp_path)
    assert observed is not None
    assert observed["cache_read_tokens"] is None
    assert observed["cache_write_tokens"] == 0
    assert observed["cost_usd"] is None


def test_missing_or_invalid_provider_counters_are_not_zero(tmp_path: Path) -> None:
    assert observed_inference_usage(tmp_path) is None
    _status(tmp_path, {"inference": {"live": {"calls": 0, "input_tokens": 1}}})
    assert observed_inference_usage(tmp_path) is None
    _status(
        tmp_path,
        {"inference": {"live": {"calls": True, "input_tokens": 1, "output_tokens": 1}}},
    )
    assert observed_inference_usage(tmp_path) is None
    (tmp_path / "status.json").write_text("{", encoding="utf-8")
    assert observed_inference_usage(tmp_path) is None


def test_a_cost_beyond_float_range_is_an_unknown_not_a_crash(tmp_path: Path) -> None:
    """#1287 F1: a huge int overflows `math.isfinite`; it must stay an unknown cost."""
    _status(
        tmp_path,
        {
            "inference": {
                "live": {
                    "calls": 1,
                    "input_tokens": 1,
                    "output_tokens": 1,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                    "cache_unreported": {"read": 0, "write": 0},
                },
                "classes": {"interactive": {"asks": 1, "cost_usd": 10**400}},
            }
        },
    )
    observed = observed_inference_usage(tmp_path)
    assert observed is not None
    assert observed["cost_usd"] is None


def test_symlinked_status_is_never_read(tmp_path: Path) -> None:
    secret = tmp_path / "private.json"
    secret.write_text(
        json.dumps({"inference": {"live": {"calls": 1, "input_tokens": 1, "output_tokens": 1}}}),
        encoding="utf-8",
    )
    try:
        (tmp_path / "status.json").symlink_to(secret)
    except (OSError, NotImplementedError):
        return
    assert observed_inference_usage(tmp_path) is None


def _live_status(**live: object) -> dict[str, object]:
    values: dict[str, object] = {
        "calls": 1,
        "input_tokens": 10,
        "output_tokens": 5,
    }
    values.update(live)
    return {"inference": {"live": values, "classes": {"interactive": {"asks": 0}}}}


def test_provider_latencies_are_observed_when_reported(tmp_path: Path) -> None:
    _status(
        tmp_path,
        _live_status(first_token_seconds=0.42, complete_seconds=3.25),
    )
    observed = observed_inference_usage(tmp_path)
    assert observed is not None
    assert observed["first_answer_seconds"] == 0.42
    assert observed["complete_seconds"] == 3.25


@pytest.mark.parametrize(
    "value",
    [None, True, "fast", -1.0, float("nan"), float("inf"), 90_000.0, 10**400],
)
def test_malformed_provider_latency_stays_an_explicit_unknown(
    tmp_path: Path, value: object
) -> None:
    """Absent, non-finite or out-of-range provider timing is unknown, never zero."""
    _status(tmp_path, _live_status(first_token_seconds=value, complete_seconds=0.5))
    observed = observed_inference_usage(tmp_path)
    assert observed is not None
    assert observed["first_answer_seconds"] is None
    assert observed["complete_seconds"] == 0.5
