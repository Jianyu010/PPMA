"""The model fingerprint behind a configured name (#2097), offline on fake gateway responses."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from tests.soak import fingerprint
from tests.soak.__main__ import model_fingerprint
from tests.soak.report import build_report, previous_report, summary


def _payload(*, version: str | None = "fp-a", model: str = "gateway-model") -> dict[str, Any]:
    answer = {
        "choices": [{"message": {"role": "assistant", "content": "OK"}}],
        "model": model,
        "usage": {"prompt_tokens": 5, "completion_tokens": 1},
    }
    if version is not None:
        answer["system_fingerprint"] = version
    return answer


def _observations(**overrides: Any) -> list[dict[str, Any]]:
    return [fingerprint.observe(name, _payload(**overrides)) for name, _ in fingerprint.PROBES]


def _document(**overrides: Any) -> dict[str, Any]:
    return fingerprint.document(
        agent="openai",
        model="gateway-model",
        base_url="https://user:secret@models.example/v1?token=abc",
        observations=_observations(**overrides),
    )


def test_a_verified_night_has_a_fingerprint_and_no_answer_text() -> None:
    document = _document()
    assert document["state"] == "verified"
    assert document["reported_model"] == "gateway-model"
    assert document["version"] == {"field": "system_fingerprint", "value": "fp-a"}
    assert len(document["model_fingerprint"]) == 64
    assert document["probe_errors"] == []
    assert [probe["probe"] for probe in document["probes"]] == ["ack", "count", "echo"]
    rendered = json.dumps(document)
    for text in ("Reply with the single word", "OK"):
        assert text not in rendered, "a probe prompt or answer reached the artifact"


def test_the_gateway_url_carries_no_credentials() -> None:
    assert _document()["base_url"] == "https://models.example/v1"
    assert fingerprint.endpoint("http://127.0.0.1:18081/v1/") == "http://127.0.0.1:18081/v1"
    assert fingerprint.endpoint("not a url") == ""
    assert fingerprint.endpoint("https://[::1") == ""


def test_the_same_name_and_fingerprint_are_compared() -> None:
    assert fingerprint.comparison(_document(), _document()) == {
        "state": "COMPARED",
        "reason": "",
    }


def test_a_changed_fingerprint_under_the_same_name_is_drift_once() -> None:
    previous, current = _document(), _document(version="fp-b")
    verdict = fingerprint.comparison(previous, current)
    assert verdict["state"] == "DRIFT"
    event = verdict["event"]
    assert event["name"] == "gateway-model"
    assert (event["old"], event["new"]) == (
        previous["model_fingerprint"],
        current["model_fingerprint"],
    )
    assert fingerprint.drift_title(event) == "Model drift (gateway-model)"
    # The same two fingerprints name the same event on every later night.
    later = fingerprint.comparison(current, _document(version="fp-b"))
    assert later["state"] == "COMPARED"
    assert fingerprint.drift_key(event) != fingerprint.drift_key(
        fingerprint.comparison(current, _document(version="fp-c"))["event"]
    )


def test_a_provider_without_a_version_field_is_unverified_not_compared() -> None:
    document = _document(version=None)
    assert document["state"] == "unverified"
    assert document["model_fingerprint"] is not None
    verdict = fingerprint.comparison(document, document)
    assert verdict["state"] == "NO_BASELINE"
    assert "no model version" in verdict["reason"]
    assert "event" not in verdict


def test_a_gateway_error_is_recorded_and_never_raised() -> None:
    def broken(url: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        raise OSError("connection refused")

    observations = fingerprint.probe_gateway(
        base_url="https://models.example/v1", model="m", api_key=None, transport=broken
    )
    assert [item["error"] for item in observations] == ["OSError"] * 3
    document = fingerprint.document(
        agent="openai", model="m", base_url="https://models.example/v1", observations=observations
    )
    assert document["state"] == "NO_DATA"
    assert document["model_fingerprint"] is None, "an absent fingerprint is not fabricated"
    assert document["probes"] == []
    verdict = fingerprint.comparison(_document(), document)
    assert verdict["state"] == "NO_BASELINE"
    assert "event" not in verdict


def test_a_partial_answer_is_unverified_and_no_answer_at_all_is_no_data() -> None:
    partial = [{"choices": [{"delta": {"content": "OK"}}], "model": "m"}]
    observed = [fingerprint.observe("ack", partial[0])]
    assert observed[0]["error"] == "no answer"
    document = fingerprint.document(
        agent="openai", model="m", base_url="https://models.example/v1", observations=observed
    )
    assert document["state"] == "NO_DATA"
    named = [fingerprint.observe("ack", _payload(version="fp-a"))]
    without_usage = [fingerprint.observe("ack", {"choices": _payload()["choices"]})]
    assert (
        fingerprint.document(agent="openai", model="m", base_url="", observations=named)["state"]
        == "unverified"
    ), "two of three probes are not the whole probe"
    assert (
        fingerprint.document(agent="openai", model="m", base_url="", observations=without_usage)[
            "state"
        ]
        == "unverified"
    ), "an answer with no labels cannot be verified"


def test_the_usage_shape_records_which_fields_the_provider_sends() -> None:
    assert fingerprint.usage_shape({"prompt_tokens": 1, "completion_tokens": 2}) == {
        "input": True,
        "output": True,
        "cache_read": False,
        "cache_write": False,
    }
    assert fingerprint.usage_shape(None)["input"] is False
    cached = {"prompt_tokens": 1, "prompt_tokens_details": {"cached_tokens": 9}}
    assert fingerprint.usage_shape(cached)["cache_read"] is True


def test_an_old_attempt_without_a_fingerprint_is_no_data_not_drift() -> None:
    verdict = fingerprint.comparison(None, _document())
    assert verdict["state"] == "NO_BASELINE"
    assert "previous night" in verdict["reason"]
    assert "event" not in verdict


def _metrics(model_calls: int) -> dict[str, Any]:
    return {
        "wall_seconds": 1.0,
        "model_calls": model_calls,
        "asks": 1,
        "hits": 0,
        "misses": 1,
        "reasks": 0,
        "correction_rate": 0.0,
        "retries": 0,
        "failed_asks": 0,
        "failed_decisions": 0,
        "empty_decisions": 0,
        "asks_per_event": 1.0,
    }


def _report(
    tmp_path: Path,
    *,
    fingerprint_document: Any,
    before: dict[str, Any] | None = None,
    drift_against: Any = None,
) -> Any:
    path = None
    if before is not None:
        path = tmp_path / "soak-previous.json"
        path.write_text(json.dumps(before), encoding="utf-8")
    return build_report(
        run={"agent": "openai", "agent_model": "gateway-model"},
        checks=[],
        metrics=_metrics(10),
        previous=path,
        fingerprint=fingerprint_document,
        drift_against=drift_against,
    )


def _previous(metrics: dict[str, Any], document: Any) -> dict[str, Any]:
    return {"metrics": metrics, "fingerprint": document}


def test_a_new_fingerprint_is_not_compared_with_the_old_baseline(tmp_path: Path) -> None:
    # The baseline is filtered by fingerprint, so the drift night finds none; only the newest
    # night whatever its fingerprint still remembers what the name used to answer with.
    old, new = _document(version="fp-a"), _document(version="fp-b")
    report = _report(tmp_path, fingerprint_document=new, drift_against=old)
    assert report["comparison"]["state"] == "DRIFT"
    assert report["comparison"]["breaches"] == []
    assert report["comparison"]["metrics"] == {}
    assert report["model_drift"]["old"] == old["model_fingerprint"]
    assert report["model_drift"]["new"] == new["model_fingerprint"]
    assert "not compared: model gateway-model changed" in summary(report)


def test_a_drifted_baseline_is_not_compared_even_when_an_old_one_exists(tmp_path: Path) -> None:
    old = _document(version="fp-a")
    report = _report(
        tmp_path,
        fingerprint_document=old,
        before=_previous(_metrics(1), old),
        drift_against=_document(version="fp-b"),
    )
    assert report["comparison"]["state"] == "DRIFT"
    assert report["comparison"]["breaches"] == []
    assert report["previous"] is not None


def test_a_matching_fingerprint_still_compares(tmp_path: Path) -> None:
    document = _document()
    report = _report(
        tmp_path,
        fingerprint_document=document,
        before=_previous(_metrics(1), document),
    )
    assert report["comparison"]["state"] == "COMPARED"
    assert report["comparison"]["breaches"] == ["model_calls"]
    assert report["model_drift"] is None


def test_a_night_without_a_fingerprint_keeps_todays_comparison(tmp_path: Path) -> None:
    report = _report(
        tmp_path,
        fingerprint_document=None,
        before={"metrics": _metrics(1)},
    )
    assert "state" not in report["comparison"]
    assert report["fingerprint"] is None


def test_the_previous_night_is_chosen_by_fingerprint(tmp_path: Path) -> None:
    old = _document(version="fp-a")
    (tmp_path / "soak-20260101T000000000000Z.json").write_text(
        json.dumps({"run": {"agent": "openai", "agent_model": "m"}, "fingerprint": old}),
        encoding="utf-8",
    )
    new = _document(version="fp-b")
    (tmp_path / "soak-20260102T000000000000Z.json").write_text(
        json.dumps({"run": {"agent": "openai", "agent_model": "m"}, "fingerprint": new}),
        encoding="utf-8",
    )
    assert (
        previous_report(
            tmp_path, agent="openai", agent_model="m", fingerprint=old["model_fingerprint"]
        )
        == tmp_path / "soak-20260101T000000000000Z.json"
    )
    assert (
        previous_report(tmp_path, agent="openai", agent_model="m")
        == tmp_path / "soak-20260102T000000000000Z.json"
    )
    assert previous_report(tmp_path, agent="openai", agent_model="m", fingerprint="0" * 64) is None


def _args(**overrides: Any) -> argparse.Namespace:
    base: dict[str, Any] = {
        "agent": "openai",
        "agent_model": "gateway-model",
        "inference": "live",
        "agent_timeout": None,
    }
    base.update(overrides)
    return argparse.Namespace(**base)


def test_no_probe_is_made_where_the_night_calls_no_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PPMA_LLM_BASE_URL", "https://models.example/v1")

    def never(url: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        raise AssertionError("a probe call was made where the night makes no live call")

    for inference, agent in (("replay", "openai"), ("live", "fake")):
        assert model_fingerprint(_args(inference=inference, agent=agent), transport=never) is None
    monkeypatch.delenv("PPMA_LLM_BASE_URL")
    assert model_fingerprint(_args(), transport=never) is None, "no gateway, no fingerprint"


def test_a_record_night_probes_because_the_nightly_runs_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`record` calls the model too (it only writes a cassette), and is what `make soak` runs."""
    monkeypatch.setenv("PPMA_LLM_BASE_URL", "https://models.example/v1")
    seen: list[dict[str, Any]] = []

    def fake(url: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        seen.append(body)
        return _payload()

    document = model_fingerprint(_args(inference="record"), transport=fake)
    assert len(seen) == len(fingerprint.PROBES)
    assert document is not None
    assert document["state"] == "verified"


def test_a_live_night_records_the_fingerprint_without_its_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PPMA_LLM_BASE_URL", "https://models.example/v1")
    monkeypatch.setenv("PPMA_LLM_API_KEY", "sk-secret")
    seen: list[dict[str, Any]] = []

    def fake(url: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        assert url == "https://models.example/v1/chat/completions"
        assert headers["Authorization"] == "Bearer sk-secret"
        assert body["temperature"] == 0
        seen.append(body)
        return _payload()

    document = model_fingerprint(_args(), transport=fake)
    assert len(seen) == len(fingerprint.PROBES)
    assert document is not None
    assert document["state"] == "verified"
    assert "sk-secret" not in json.dumps(document)


def test_a_night_that_recorded_nothing_does_not_hide_a_drift(tmp_path: Path) -> None:
    """The drift is measured against the last night whose probes named the model."""
    old = _document(version="fp-a")
    (tmp_path / "soak-20260101T000000000000Z.json").write_text(
        json.dumps({"run": {"agent": "openai", "agent_model": "m"}, "fingerprint": old}),
        encoding="utf-8",
    )
    blind = {"state": "NO_DATA", "model_fingerprint": None}
    (tmp_path / "soak-20260102T000000000000Z.json").write_text(
        json.dumps({"run": {"agent": "openai", "agent_model": "m"}, "fingerprint": blind}),
        encoding="utf-8",
    )
    assert (
        previous_report(tmp_path, agent="openai", agent_model="m", verified_only=True)
        == tmp_path / "soak-20260101T000000000000Z.json"
    )


def test_a_fingerprint_field_that_is_not_an_object_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "soak-20260101T000000000000Z.json").write_text(
        json.dumps({"run": {"agent": "openai", "agent_model": "m"}, "fingerprint": "x"}),
        encoding="utf-8",
    )
    assert previous_report(tmp_path, agent="openai", agent_model="m", fingerprint="0" * 64) is None
    assert previous_report(tmp_path, fingerprint="0" * 64) is None, "no agent, still filtered"
