"""The model-drift step (scripts/ci_model_drift.py, #2097): one issue per drift, never per night."""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_model_drift as drift

OLD, NEW = "a" * 64, "b" * 64


def _event(**overrides: Any) -> dict[str, Any]:
    event: dict[str, Any] = {
        "name": "gateway-model",
        "old": OLD,
        "new": NEW,
        "from_version": {"field": "system_fingerprint", "value": "fp-a"},
        "to_version": {"field": "system_fingerprint", "value": "fp-b"},
    }
    event.update(overrides)
    return event


def _report(event: dict[str, Any] | None, *, started_at: str = "2026-10-30T02:00:00+00:00") -> Any:
    return {
        "_path": "soak-20261030T020000000000Z.json",
        "run": {"started_at": started_at, "git_head": "c" * 40},
        "model_drift": event,
    }


def test_a_drift_seen_by_two_nights_is_one_event_with_both_nights() -> None:
    found = drift.events([_report(_event()), _report(_event(), started_at="2026-10-31T02:00:00")])
    assert len(found) == 1
    entry = next(iter(found.values()))
    assert [night["started_at"] for night in entry["nights"]] == [
        "2026-10-30T02:00:00+00:00",
        "2026-10-31T02:00:00",
    ]


def test_a_night_without_a_drift_or_with_the_same_fingerprint_files_nothing() -> None:
    assert drift.events([_report(None), _report(_event(new=OLD))]) == {}
    assert drift.events([_report({"name": "m", "old": OLD, "new": None})]) == {}


def test_the_issue_carries_the_evidence_and_never_another_drifts_marker() -> None:
    entry = next(iter(drift.events([_report(_event())]).values()))
    text = drift.body(entry)
    assert f"{drift.MARKER}{drift.drift_key(entry)} -->" in text
    assert OLD in text
    assert NEW in text
    assert "`system_fingerprint` = `fp-b`" in text
    assert "NO_BASELINE" in text
    assert "the gateway, its routing, its quantization or the upstream" in text
    assert drift.title(entry) == "Model drift (gateway-model)"


def test_a_filed_drift_is_not_filed_again() -> None:
    found = drift.events([_report(_event())])
    marker = f"Model drift (gateway-model)\n{drift.MARKER}{drift.drift_key(_event())} -->"
    assert drift.plan(found, [{"title": "Model drift (gateway-model)", "body": marker}]) == []
    assert len(drift.plan(found, [{"title": "Model drift (gateway-model)", "body": ""}])) == 1
    assert len(drift.plan(found, [])) == 1


def _write(directory: Path, name: str, report: dict[str, Any]) -> Path:
    path = directory / name
    path.write_text(json.dumps(report), encoding="utf-8")
    return path


def test_a_dry_run_files_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "soak-1.json", _report(_event()))
    _write(tmp_path, "soak-1.cassette.json", {"model_drift": _event()})

    def never(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a dry run filed an issue")

    monkeypatch.setattr(drift, "GitHub", never)
    assert drift.main(["--report-dir", str(tmp_path), "--dry-run"]) == 0
    assert "model drift: 1" in capsys.readouterr().out


class _FakeGitHub:
    def __init__(self, existing: list[dict[str, Any]] | None = None, *, broken: bool = False):
        self.existing = existing or []
        self.broken = broken
        self.filed: list[dict[str, Any]] = []

    def open_drift_issues(self) -> list[dict[str, Any]]:
        if self.broken:
            raise OSError("api down")
        return self.existing

    def file(self, entry: dict[str, Any]) -> dict[str, Any]:
        self.filed.append(entry)
        return {"number": 42}


def _install(monkeypatch: pytest.MonkeyPatch, fake: _FakeGitHub) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(drift, "GitHub", lambda repo, token: fake)


def test_a_drift_is_filed_once_with_its_label(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(tmp_path, "soak-1.json", _report(_event()))
    fake = _FakeGitHub()
    _install(monkeypatch, fake)
    assert drift.main(["--report", str(path)]) == 0
    assert [entry["title"] for entry in fake.filed] == ["Model drift (gateway-model)"]
    assert drift.main(["--report", str(path)]) == 0, "the second run reads an empty issue list"
    assert len(fake.filed) == 2


def test_an_api_failure_warns_and_never_fails_the_night(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write(tmp_path, "soak-1.json", _report(_event()))
    fake = _FakeGitHub(broken=True)
    _install(monkeypatch, fake)
    assert drift.main(["--report", str(path)]) == 0
    assert "::warning::could not list open issues" in capsys.readouterr().out
    assert fake.filed == []


def test_an_unreadable_report_is_a_warning_not_a_crash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "soak-bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert drift.main(["--report", str(bad), "--dry-run"]) == 0
    assert "could not read" in capsys.readouterr().out


class _Response:
    """The little of an HTTP response ``GitHub.call`` reads."""

    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def read(self) -> bytes:
        return self.payload

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def _headers(request: Any) -> dict[str, str]:
    return {name.lower(): value for name, value in request.header_items()}


def test_the_issue_post_is_json_so_github_reads_the_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[Any] = []

    def fake_urlopen(request: Any, timeout: float = 0) -> _Response:
        seen.append(request)
        return _Response(json.dumps({"number": 7}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    filed = drift.GitHub("o/r", "t").file({"title": "Model drift (x)", "body": "b"})
    assert filed == {"number": 7}
    request = seen[0]
    assert request.method == "POST"
    assert _headers(request)["content-type"] == "application/json"
    assert json.loads(request.data) == {
        "title": "Model drift (x)",
        "body": "b",
        "labels": ["source/nightly", "type/ci"],
    }


def test_a_read_carries_no_content_type(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []

    def fake_urlopen(request: Any, timeout: float = 0) -> _Response:
        seen.append(request)
        return _Response(b"[]")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert drift.GitHub("o/r", "t").open_drift_issues() == []
    assert seen[0].data is None
    assert "content-type" not in _headers(seen[0])
