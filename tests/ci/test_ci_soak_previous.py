"""The cross-runner previous soak report comes from Actions, not only this runner (#563)."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

from scripts import ci_soak_previous
from scripts.ci_soak_previous import fetch_previous, main

REPORT = {
    "run": {"agent": "openai", "agent_model": "m"},
    "metrics": {"model_calls": 1},
}


def _zip(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def _artifact(
    artifact_id: int,
    created: str,
    *,
    name: str | None = None,
    branch: str = "main",
    expired: bool = False,
    run: int | None = None,
) -> dict[str, Any]:
    return {
        "id": artifact_id,
        "name": name or f"soak-{artifact_id}-1",
        "created_at": created,
        "expired": expired,
        "workflow_run": {"head_branch": branch, "id": run or artifact_id},
    }


class Fake:
    def __init__(self, artifacts: list[dict[str, Any]]) -> None:
        self.artifacts = artifacts

    def pages(self, path: str, key: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        assert path == "/actions/artifacts?per_page=100"
        assert key == "artifacts"
        return self.artifacts


def test_the_newest_matching_report_is_copied_for_the_next_night(tmp_path: Path) -> None:
    older = _zip({"soak-20261024T000000000000Z.json": json.dumps(REPORT)})
    newer = _zip({"soak-20261025T000000000000Z.json": json.dumps(REPORT)})
    read: list[int] = []

    def download(artifact_id: int) -> bytes:
        read.append(artifact_id)
        return {1: older, 2: newer}[artifact_id]

    copied, message = fetch_previous(
        Fake(
            [
                _artifact(1, "2026-10-24T00:00:00Z"),
                _artifact(2, "2026-10-25T00:00:00Z"),
            ]
        ),
        download,
        tmp_path,
        agent="openai",
        model="m",
    )
    assert copied is True
    assert read == [2]  # newest first, and the newest match ends the search
    assert message == f"soak previous: {tmp_path / 'soak-20261025T000000000000Z.json'} (artifact 2)"
    saved = json.loads((tmp_path / "soak-20261025T000000000000Z.json").read_text())
    assert saved == REPORT


def test_an_older_matching_report_is_used_when_the_newest_artifacts_do_not_match(
    tmp_path: Path,
) -> None:
    matching = _zip({"soak-20261022T000000000000Z.json": json.dumps(REPORT)})
    other_model = {
        "run": {"agent": "openai", "agent_model": "other"},
        "metrics": {},
    }
    blobs = {
        1: matching,
        2: _zip({"soak-20261024T000000000000Z.json": json.dumps(other_model)}),
        3: b"not a zip",
    }

    def download(artifact_id: int) -> bytes:
        return blobs[artifact_id]

    copied, message = fetch_previous(
        Fake(
            [
                _artifact(1, "2026-10-22T00:00:00Z"),
                _artifact(2, "2026-10-24T00:00:00Z"),
                _artifact(3, "2026-10-25T00:00:00Z"),
                _artifact(4, "2026-10-26T00:00:00Z", expired=True),
                _artifact(5, "2026-10-26T01:00:00Z", branch="feature"),
            ]
        ),
        download,
        tmp_path,
        agent="openai",
        model="m",
    )
    assert copied is True
    assert message.endswith("(artifact 1)")
    assert (tmp_path / "soak-20261022T000000000000Z.json").is_file()


def test_an_archive_without_a_matching_report_is_not_written(tmp_path: Path) -> None:
    archive = _zip(
        {
            # The cassette carries a matching ``run`` too: only the report's exact name counts.
            "soak-20261025T000000000000Z.cassette.json": json.dumps(REPORT),
            "../soak-20261025T000000000000Z.json": json.dumps(REPORT),
            "soak-20261025T000000000000Z.json": "not json",
        }
    )
    copied, message = fetch_previous(
        Fake([_artifact(1, "2026-10-25T00:00:00Z")]),
        lambda _: archive,
        tmp_path,
        agent="openai",
        model="m",
    )
    assert copied is False
    assert message == "soak previous: no unexpired matching report artifact on main"
    assert list(tmp_path.iterdir()) == []


def test_an_existing_report_is_kept_and_a_traversal_name_never_escapes(tmp_path: Path) -> None:
    target = tmp_path / "soak-20261025T000000000000Z.json"
    target.write_text("local", encoding="utf-8")
    archive = _zip(
        {
            "../../soak-20261025T000000000000Z.json": json.dumps(REPORT),
            "soak-20261025T000000000000Z.json": json.dumps(REPORT),
        }
    )
    fetch_previous(
        Fake([_artifact(1, "2026-10-25T00:00:00Z")]),
        lambda _: archive,
        tmp_path,
        agent="openai",
        model="m",
    )
    assert target.read_text(encoding="utf-8") == "local"
    assert sorted(path.name for path in tmp_path.iterdir()) == [target.name]


def test_the_cli_warns_without_a_token(monkeypatch: Any, capsys: Any, tmp_path: Path) -> None:
    """F3: the soft fallbacks must reach the run summary as warnings, never only a log line."""
    for name in ("GH_TOKEN", "GITHUB_TOKEN", "GITHUB_REPOSITORY"):
        monkeypatch.delenv(name, raising=False)
    assert main(["--out", str(tmp_path), "--agent", "openai", "--model", "m"]) == 0
    assert capsys.readouterr().out.startswith("::warning::")


def test_a_miss_is_annotated_and_exits_zero(monkeypatch: Any, capsys: Any, tmp_path: Path) -> None:
    monkeypatch.setenv("GH_TOKEN", "t")
    monkeypatch.setattr(ci_soak_previous, "GitHub", lambda repo, token: object())
    message = "soak previous: no unexpired matching report artifact on main"
    monkeypatch.setattr(ci_soak_previous, "fetch_previous", lambda *a, **k: (False, message))
    assert main(["--out", str(tmp_path), "--repo", "o/r", "--agent", "openai", "--model", "m"]) == 0
    assert f"::warning::{message}" in capsys.readouterr().out


def test_an_api_failure_is_annotated_and_exits_zero(
    monkeypatch: Any, capsys: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("GH_TOKEN", "t")
    monkeypatch.setattr(ci_soak_previous, "GitHub", lambda repo, token: object())

    def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("api")

    monkeypatch.setattr(ci_soak_previous, "fetch_previous", boom)
    assert main(["--out", str(tmp_path), "--repo", "o/r", "--agent", "openai", "--model", "m"]) == 0
    out = capsys.readouterr().out
    assert "::warning::soak previous: unavailable (RuntimeError)" in out


def test_a_rerun_does_not_compare_with_its_own_earlier_attempt(tmp_path: Path) -> None:
    """F4: the re-run's own attempt 1 is newer than last night and must be skipped."""
    previous = _zip({"soak-20261024T000000000000Z.json": json.dumps(REPORT)})
    own_attempt = _zip({"soak-20261025T000000000000Z.json": json.dumps(REPORT)})
    blobs = {1: previous, 2: own_attempt}
    copied, message = fetch_previous(
        Fake(
            [
                _artifact(1, "2026-10-24T00:00:00Z"),
                _artifact(2, "2026-10-25T00:00:00Z", run=77),
            ]
        ),
        lambda artifact: blobs[artifact],
        tmp_path,
        agent="openai",
        model="m",
        run_id=77,
    )
    assert copied is True
    assert message.endswith("(artifact 1)")
    assert (tmp_path / "soak-20261024T000000000000Z.json").is_file()
