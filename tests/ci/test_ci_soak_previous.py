"""The cross-runner previous soak report comes from Actions, not only this runner (#563)."""

from __future__ import annotations

import io
import json
import re
import zipfile
import zlib
from pathlib import Path
from typing import Any

from scripts import ci_soak_previous
from scripts.ci_soak_previous import fetch_previous, main


def _report(
    started: str = "2026-10-24T00:00:00Z",
    metrics: dict[str, Any] | None = None,
    passed: bool = True,
    **run: Any,
) -> str:
    """A report ``previous_reports`` would accept: passed, recorded, real model, asks and calls."""
    base = {
        "started_at": started,
        "agent": "openai",
        "agent_model": "m",
        "max_calls": None,
        "agent_timeout": None,
        "inference": "record",
    }
    base.update(run)
    numbers = {"asks": 5, "model_calls": 6}
    numbers.update(metrics or {})
    return json.dumps({"passed": passed, "run": base, "metrics": numbers})


REPORT = _report()


def _zip(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def _run(run_id: int, *, branch: str = "main") -> dict[str, Any]:
    return {"id": run_id, "head_branch": branch, "status": "completed"}


def _artifact(
    artifact_id: int, created: str, *, name: str | None = None, expired: bool = False
) -> dict[str, Any]:
    return {
        "id": artifact_id,
        "name": name or f"soak-{artifact_id}-1",
        "created_at": created,
        "expired": expired,
    }


def _unknown_method(archive: bytes) -> bytes:
    """A stored member whose method says 99, which ``zipfile`` refuses to decompress."""
    data = bytearray(archive)
    assert data[0:4] == b"PK\x03\x04"
    data[8:10] = (99).to_bytes(2, "little")  # the local header's compression method
    central = data.find(b"PK\x01\x02")
    assert central > 0
    data[central + 10 : central + 12] = (99).to_bytes(2, "little")
    return bytes(data)


class Fake:
    """The Actions API: the nightly's runs on ``main``, each with its own artifacts."""

    def __init__(
        self,
        runs: list[dict[str, Any]],
        artifacts: dict[int, list[dict[str, Any]]],
        broken: set[int] | None = None,
    ) -> None:
        self.runs, self.artifacts, self.broken = runs, artifacts, broken or set()
        self.paths: list[str] = []

    def pages(self, path: str, key: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        self.paths.append(path)
        if path.startswith("/actions/workflows/nightly.yml/runs"):
            assert "branch=main" in path
            assert key == "workflow_runs"
            return self.runs
        match = re.fullmatch(r"/actions/runs/(\d+)/artifacts", path)
        assert match, path
        assert key == "artifacts"
        if int(match.group(1)) in self.broken:
            raise OSError("the artifact listing of this run failed")  # an HTTPError is one too
        return self.artifacts.get(int(match.group(1)), [])


def test_the_newest_matching_report_is_copied_for_the_next_night(tmp_path: Path) -> None:
    older = _zip({"soak-20261024T000000000000Z.json": REPORT})
    newer = _zip({"soak-20261025T000000000000Z.json": REPORT})
    read: list[int] = []

    def download(artifact_id: int) -> bytes:
        read.append(artifact_id)
        return {1: older, 2: newer}[artifact_id]

    api = Fake(
        [_run(20), _run(10)],
        {
            20: [_artifact(2, "2026-10-25T00:00:00Z")],
            10: [_artifact(1, "2026-10-24T00:00:00Z")],
        },
    )
    copied, message = fetch_previous(api, download, tmp_path, agent="openai", model="m")
    assert copied is True
    assert read == [2]  # newest run first, and the newest match ends the search
    assert message == f"soak previous: {tmp_path / 'soak-20261025T000000000000Z.json'} (artifact 2)"
    saved = json.loads((tmp_path / "soak-20261025T000000000000Z.json").read_text())
    assert saved == json.loads(REPORT)
    # The search is scoped to the nightly's own runs, and stops at the first match (F6).
    assert api.paths == [
        "/actions/workflows/nightly.yml/runs?branch=main&status=completed",
        "/actions/runs/20/artifacts",
    ]


def test_an_older_matching_report_is_used_when_the_newest_artifacts_do_not_match(
    tmp_path: Path,
) -> None:
    matching = _zip({"soak-20261022T000000000000Z.json": REPORT})
    blobs = {
        1: matching,
        2: _zip({"soak-20261024T000000000000Z.json": _report(agent_model="other")}),
        3: b"not a zip",
    }

    def download(artifact_id: int) -> bytes:
        return blobs[artifact_id]

    api = Fake(
        [_run(30), _run(20, branch="feature"), _run(10)],
        {
            30: [
                _artifact(2, "2026-10-25T00:00:00Z"),  # a report for another model
                _artifact(3, "2026-10-25T01:00:00Z"),  # not a zip at all
                _artifact(4, "2026-10-26T00:00:00Z", expired=True),
            ],
            10: [_artifact(1, "2026-10-22T00:00:00Z")],
        },
    )
    copied, message = fetch_previous(api, download, tmp_path, agent="openai", model="m")
    assert copied is True
    assert message.endswith("(artifact 1)")
    assert (tmp_path / "soak-20261022T000000000000Z.json").is_file()
    # A run on another branch is never even asked for its artifacts.
    assert "/actions/runs/20/artifacts" not in api.paths


def test_a_damaged_member_is_a_skipped_candidate_not_a_crash(tmp_path: Path) -> None:
    """F7: ``zlib.error``/``NotImplementedError`` from a member read is a miss, not an abort."""
    good = _zip({"soak-20261022T000000000000Z.json": REPORT})
    damaged = _unknown_method(_zip({"soak-20261025T000000000000Z.json": REPORT}))
    blobs = {1: good, 2: damaged}
    assert zlib.error in ci_soak_previous._READ_ERRORS
    copied, message = fetch_previous(
        Fake(
            [_run(20), _run(10)],
            {
                20: [_artifact(2, "2026-10-25T00:00:00Z")],
                10: [_artifact(1, "2026-10-22T00:00:00Z")],
            },
        ),
        lambda artifact: blobs[artifact],
        tmp_path,
        agent="openai",
        model="m",
    )
    assert copied is True
    assert message.endswith("(artifact 1)")


def test_the_newest_report_survives_a_failed_listing_of_one_run(tmp_path: Path) -> None:
    """F8: the run whose artifact listing fails costs itself, not the older runs."""
    archive = _zip({"soak-20261024T000000000000Z.json": REPORT})
    api = Fake(
        [_run(20), _run(10)],
        {20: [_artifact(2, "2026-10-25T00:00:00Z")], 10: [_artifact(1, "2026-10-24T00:00:00Z")]},
        broken={20},
    )
    copied, message = fetch_previous(api, lambda _: archive, tmp_path, agent="openai", model="m")
    assert copied is True
    assert message.endswith("(artifact 1)")
    assert "/actions/runs/20/artifacts" in api.paths  # it was tried, then skipped


def test_two_matching_reports_in_one_archive_pick_the_newest(tmp_path: Path) -> None:
    """F9: ``infolist()`` follows upload order, so the name's stamp decides, not the position.

    The older report is written first on purpose (#563 review F10): a first-match scan would then
    return it, and only the newest-name rule passes.
    """
    newer = _report(metrics={"model_calls": 2})
    archive = _zip(
        {
            "soak-20261024T000000000000Z.json": REPORT,
            "soak-20261025T000000000000Z.json": newer,
        }
    )
    copied, message = fetch_previous(
        Fake([_run(20)], {20: [_artifact(1, "2026-10-25T00:00:00Z")]}),
        lambda _: archive,
        tmp_path,
        agent="openai",
        model="m",
    )
    assert copied is True
    assert message.startswith(f"soak previous: {tmp_path / 'soak-20261025T000000000000Z.json'}")
    written = tmp_path / "soak-20261025T000000000000Z.json"
    assert sorted(path.name for path in tmp_path.iterdir()) == [written.name]
    assert json.loads(written.read_text())["metrics"]["model_calls"] == 2  # the newer content


def test_a_failed_or_incomparable_night_does_not_spend_a_history_slot(tmp_path: Path) -> None:
    """F2: only a night ``previous_reports`` would keep counts toward the three-night history."""

    def night(day: str) -> bytes:
        """One admissible night of this night's 300-call budget, keyed by its UTC date."""
        name = f"soak-2026{day.replace('-', '')}T000000000000Z.json"
        return _zip({name: _report(f"2026-{day}T00:00:00Z", max_calls=300)})

    failed = _report("2026-10-25T00:00:00Z", max_calls=300, passed=False)
    replay = _report("2026-10-24T12:00:00Z", inference="replay")
    wider = _report("2026-10-24T00:00:00Z", max_calls=600)
    blobs = {
        1: night("10-23"),
        2: night("10-22"),
        6: night("10-21"),
        3: _zip({"soak-20261025T000000000000Z.json": failed}),
        4: _zip({"soak-20261024T120000000000Z.json": replay}),
        5: _zip({"soak-20261024T000000000000Z.json": wider}),
    }
    api = Fake(
        [_run(60), _run(50), _run(40)],
        {
            60: [_artifact(3, "2026-10-25T00:00:00Z"), _artifact(4, "2026-10-24T12:00:00Z")],
            50: [_artifact(5, "2026-10-24T00:00:00Z"), _artifact(1, "2026-10-23T00:00:00Z")],
            40: [_artifact(2, "2026-10-22T00:00:00Z"), _artifact(6, "2026-10-21T00:00:00Z")],
        },
    )
    copied, message = fetch_previous(
        api,
        lambda artifact: blobs[artifact],
        tmp_path,
        agent="openai",
        model="m",
        max_calls=300,
        history_count=3,
    )
    assert copied is True
    assert message.endswith("; 3 matching reports")
    # Three distinct admissible nights, and the failed/replay/other-budget reports never land.
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "soak-20261021T000000000000Z.json",
        "soak-20261022T000000000000Z.json",
        "soak-20261023T000000000000Z.json",
    ]
    # The search kept walking runs past the newest ones, and stopped once it had three nights.
    assert "/actions/runs/40/artifacts" in api.paths


def test_a_rerun_attempt_of_one_night_counts_once(tmp_path: Path) -> None:
    """F2: a re-run's second artifact is the same UTC night, so it is not a second baseline."""
    attempt_one = _zip(
        {"soak-20261024T000000000000Z.json": _report(started="2026-10-24T00:00:00Z")}
    )
    attempt_two = _zip(
        {"soak-20261024T060000000000Z.json": _report(started="2026-10-24T06:00:00Z")}
    )
    api = Fake(
        [_run(60)],
        {
            60: [
                _artifact(1, "2026-10-24T00:00:00Z"),
                _artifact(2, "2026-10-24T06:00:00Z"),
            ]
        },
    )
    copied, message = fetch_previous(
        api,
        lambda artifact: {1: attempt_one, 2: attempt_two}[artifact],
        tmp_path,
        agent="openai",
        model="m",
        history_count=3,
    )
    # Newest first: the re-run's report is kept and the same night's earlier attempt is skipped.
    assert copied is True
    assert message.endswith("; 1/3 matching reports")
    assert sorted(path.name for path in tmp_path.iterdir()) == ["soak-20261024T060000000000Z.json"]


def test_a_large_cassette_beside_the_report_does_not_count_against_it(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """F11: only report members are read, so the cassette's size cannot block the fetch."""
    monkeypatch.setattr(ci_soak_previous, "MAX_UNCOMPRESSED", 4096)
    archive = _zip(
        {
            "soak-20261025T000000000000Z.json": REPORT,
            "soak-20261025T000000000000Z.cassette.json": "a" * 1_000_000,
        }
    )
    assert len(archive) < 4096  # the archive is small; only the cassette member is large
    copied, message = fetch_previous(
        Fake([_run(20)], {20: [_artifact(1, "2026-10-25T00:00:00Z")]}),
        lambda _: archive,
        tmp_path,
        agent="openai",
        model="m",
    )
    assert copied is True
    assert message.endswith("(artifact 1)")


def test_an_archive_without_a_matching_report_is_not_written(tmp_path: Path) -> None:
    archive = _zip(
        {
            # The cassette carries a matching ``run`` too: only the report's exact name counts.
            "soak-20261025T000000000000Z.cassette.json": REPORT,
            "../soak-20261025T000000000000Z.json": REPORT,
            "soak-20261025T000000000000Z.json": "not json",
        }
    )
    copied, message = fetch_previous(
        Fake([_run(20)], {20: [_artifact(1, "2026-10-25T00:00:00Z")]}),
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
            "../../soak-20261025T000000000000Z.json": REPORT,
            "soak-20261025T000000000000Z.json": REPORT,
        }
    )
    fetch_previous(
        Fake([_run(20)], {20: [_artifact(1, "2026-10-25T00:00:00Z")]}),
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
    previous = _zip({"soak-20261024T000000000000Z.json": REPORT})
    own_attempt = _zip({"soak-20261025T000000000000Z.json": REPORT})
    blobs = {1: previous, 2: own_attempt}
    api = Fake(
        [_run(77), _run(12)],
        {77: [_artifact(2, "2026-10-25T00:00:00Z")], 12: [_artifact(1, "2026-10-24T00:00:00Z")]},
    )
    copied, message = fetch_previous(
        api, lambda artifact: blobs[artifact], tmp_path, agent="openai", model="m", run_id=77
    )
    assert copied is True
    assert message.endswith("(artifact 1)")
    assert (tmp_path / "soak-20261024T000000000000Z.json").is_file()
    # Its own run is skipped without listing its artifacts at all.
    assert "/actions/runs/77/artifacts" not in api.paths
