"""The nightly culprit bisect (scripts/ci_bisect.py, #2063)."""

from __future__ import annotations

import argparse
import io
import json
import subprocess
import urllib.error
import zipfile
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]  # dev toolchain provides PyYAML.

from scripts import ci_bisect
from scripts.ci_bisect import (
    MAX_PROBES,
    TITLE_PREFIX,
    Case,
    GitHub,
    bisect,
    bisect_night,
    classify,
    comment_body,
    failing_nodes,
    redact,
    run_case,
)

ENV = {"GITHUB_RUN_ID": "9", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": "c3"}
CHECK = {"check": {"result": "failure"}}


def junit(*failed: str, path: str = "tests/x/test_y.py") -> bytes:
    """A pytest JUnit report whose named cases failed."""
    cases = "".join(
        f'<testcase classname="tests.x.test_y.TestY" name="{name}" file="{path}">'
        '<failure message="boom"/></testcase>'
        for name in failed
    )
    return f"<testsuite>{cases}</testsuite>".encode()


def zip_bytes(files: dict[str, bytes]) -> bytes:
    """An artifact archive with ``files`` under their names."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, payload in files.items():
            archive.writestr(name, payload)
    return buffer.getvalue()


class FakeGitHub(GitHub):
    """Records calls; serves issues, commits, artifacts and blobs from the test's fixtures."""

    def __init__(
        self,
        *,
        issues: list[dict[str, Any]] | None = None,
        comments: dict[int, list[str]] | None = None,
        parents: dict[str, list[str]] | None = None,
        green: str | None = None,
        artifacts: list[dict[str, Any]] | None = None,
        blobs: dict[str, bytes] | None = None,
        pulls: list[int] | None = None,
    ) -> None:
        super().__init__("o/r", "t")
        self.issues = issues or []
        self.comments_map = comments or {}
        self.parents = parents or {}
        self.green = green
        self.artifacts = artifacts or []
        self.blobs = blobs or {}
        self.pulls = pulls or []
        self.calls: list[tuple[str, str, Any]] = []

    def call(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path, body))
        parts = path.split("/")
        if method == "GET" and path.startswith("/issues"):
            if "/comments" in path:
                number = int(parts[2])
                return [{"body": text} for text in self.comments_map.get(number, [])]
            return self.issues
        if method == "GET" and path.startswith("/actions/workflows/"):
            return {"workflow_runs": [{"head_sha": self.green}] if self.green else []}
        if method == "GET" and "/artifacts" in path:
            return {"artifacts": self.artifacts}
        if method == "GET" and path.endswith("/pulls"):
            return [{"number": number} for number in self.pulls]
        if method == "GET" and path.startswith("/commits/"):
            return {"parents": [{"sha": sha} for sha in self.parents.get(parts[2], [])]}
        if method == "POST" and path.endswith("/comments"):
            self.comments_map.setdefault(int(parts[2]), []).append(str((body or {}).get("body")))
            return {"id": 1}
        if method == "POST":
            return {"number": 42}
        return None

    def bytes_at(self, url: str) -> bytes:
        return self.blobs[url]

    def writes(self) -> list[tuple[str, str, Any]]:
        return [call for call in self.calls if call[0] != "GET"]


def artifact(name: str, files: dict[str, bytes]) -> tuple[dict[str, Any], dict[str, bytes]]:
    """An artifact listing entry and the blob its download URL serves."""
    url = f"https://x/{name}"
    entry = {
        "name": name,
        "expired": False,
        "created_at": "2026-10-30T00:00:00Z",
        "archive_download_url": url,
    }
    return entry, {url: zip_bytes(files)}


def red_night(**overrides: Any) -> FakeGitHub:
    """A night whose check failed, with the issue, range and artifact the bisect needs."""
    entry, blobs = artifact("ut-junit-9-1", {"ppma-pytest-9-1.xml": junit("test_a")})
    defaults: dict[str, Any] = {
        "issues": [{"number": 5, "title": TITLE_PREFIX + "2026-10-30): check", "body": ""}],
        "parents": {"c3": ["c2"], "c2": ["c1"], "c1": ["c0"]},
        "green": "c0",
        "artifacts": [entry],
        "blobs": blobs,
        "pulls": [7],
    }
    defaults.update(overrides)
    return FakeGitHub(**defaults)


# --- the range and the search -----------------------------------------------------------------


def test_the_first_parent_chain_is_oldest_first() -> None:
    gh = FakeGitHub(parents={"c3": ["c2"], "c2": ["c1"], "c1": ["c0"]})
    assert gh.first_parent("c3", "c0") == ["c0", "c1", "c2", "c3"]


def test_a_range_that_does_not_connect_is_not_bisected() -> None:
    gh = FakeGitHub(parents={"c3": ["c2"], "c2": ["other"]})
    assert gh.first_parent("c3", "c0") == []


def test_the_bisect_names_the_first_bad_commit() -> None:
    chain = [f"c{index:02d}" for index in range(33)]
    verdict = bisect(chain, lambda sha: int(sha[1:]) < 20)
    assert verdict.state == "culprit"
    assert verdict.sha == chain[20]
    assert len(verdict.probes) <= MAX_PROBES
    # The commits around the culprit and the endpoints were probed, in first-parent order.
    probed = [probe.sha for probe in verdict.probes]
    assert probed[0] == chain[-1]  # the red endpoint first
    assert probed[1] == chain[0]  # then the last green
    assert chain[19] in probed
    assert chain[20] in probed


def test_the_probe_budget_is_hard_capped_at_eight() -> None:
    chain = [f"c{index:03d}" for index in range(100)]
    verdict = bisect(chain, lambda sha: int(sha[1:]) < 99)
    assert (verdict.state, verdict.reason) == ("not_bisectable", "budget_exhausted")
    assert len(verdict.probes) == MAX_PROBES


def test_a_case_that_passes_at_the_red_commit_is_not_reproducible() -> None:
    verdict = bisect(["a", "b", "c"], lambda sha: True)
    assert "passes at the red commit" in verdict.reason


def test_a_case_that_fails_at_the_last_green_is_not_reproducible() -> None:
    verdict = bisect(["a", "b", "c"], lambda sha: False)
    assert "already fails at the last green" in verdict.reason


def test_one_commit_is_not_a_range() -> None:
    verdict = bisect(["a"], lambda sha: False)
    assert verdict.reason == "no commit between the last green and the red"
    assert verdict.probes == ()


# --- what is replayable -----------------------------------------------------------------------


def test_a_green_night_is_not_bisected() -> None:
    gh = FakeGitHub()
    assert classify({"check": {"result": "success"}}, gh, "9") == "the night is green"
    assert gh.calls == []


def test_a_cancelled_night_is_not_judged() -> None:
    gh = FakeGitHub()
    assert "not judged" in str(classify({"check": {"result": "cancelled"}}, gh, "9"))


def test_a_live_failure_is_live_only() -> None:
    gh = FakeGitHub()
    needs = {"check": {"result": "success"}, "live": {"result": "failure"}}
    assert str(classify(needs, gh, "9")).startswith("live-only:")


def test_a_check_failure_names_its_failing_nodes() -> None:
    entry, blobs = artifact("ut-junit-9-1", {"ppma-pytest-9-1.xml": junit("test_a", "test_b")})
    gh = FakeGitHub(artifacts=[entry], blobs=blobs)
    case = classify(CHECK, gh, "9")
    assert isinstance(case, Case)
    assert case.kind == "pytest"
    assert case.nodes == (
        "tests/x/test_y.py::TestY::test_a",
        "tests/x/test_y.py::TestY::test_b",
    )


def test_a_check_failure_without_a_report_is_not_bisectable() -> None:
    assert "pytest report was not published" in str(classify(CHECK, FakeGitHub(), "9"))


def test_a_missions_failure_replays_its_case_with_missions_on() -> None:
    report = {"cases": [{"case": "meal/night", "verdict": "FAIL"}], "passed": False}
    entry, blobs = artifact(
        "missions-9-1-fake",
        {"run.json": json.dumps(report).encode(), "night/junit.xml": junit("test_night")},
    )
    gh = FakeGitHub(artifacts=[entry], blobs=blobs)
    needs = {"check": {"result": "success"}, "missions-fake": {"result": "failure"}}
    case = classify(needs, gh, "9")
    assert isinstance(case, Case)
    assert (case.kind, case.label) == ("pytest", "meal/night")
    assert ("PPMA_MISSIONS", "on") in case.env
    assert case.nodes == ("tests/x/test_y.py::TestY::test_night",)


def test_a_soak_failure_replays_the_nights_synthetic_cassette() -> None:
    report = {
        "run": {"agent": "openai", "agent_model": "m1"},
        "checks": [{"group": "errors", "name": "error_logs", "ok": False}],
    }
    entry, blobs = artifact(
        "soak-9-1",
        {
            "soak-20261030T010101123456Z.json": json.dumps(report).encode(),
            "soak-20261030T010101123456Z.cassette.json": b'{"synthetic": true}',
        },
    )
    gh = FakeGitHub(artifacts=[entry], blobs=blobs)
    needs = {"check": {"result": "success"}, "soak": {"result": "failure"}}
    case = classify(needs, gh, "9")
    assert isinstance(case, Case)
    assert (case.kind, case.label) == ("soak", "errors/error_logs")
    assert (case.agent, case.model) == ("openai", "m1")
    assert case.cassette == b'{"synthetic": true}'


def test_a_soak_failure_without_a_cassette_is_not_bisectable() -> None:
    report = {"checks": [{"group": "errors", "name": "error_logs", "ok": False}]}
    entry, blobs = artifact(
        "soak-9-1", {"soak-20261030T010101123456Z.json": json.dumps(report).encode()}
    )
    gh = FakeGitHub(artifacts=[entry], blobs=blobs)
    needs = {"check": {"result": "success"}, "soak": {"result": "failure"}}
    assert "cassette was not published" in str(classify(needs, gh, "9"))


def test_the_latest_attempt_wins() -> None:
    first, first_blobs = artifact("soak-9-1", {"who.txt": b"1"})
    second, second_blobs = artifact("soak-9-2", {"who.txt": b"2"})
    gh = FakeGitHub(artifacts=[first, second], blobs={**first_blobs, **second_blobs})
    archive = gh.artifact("9", "soak-9-")
    assert archive is not None
    assert archive.read("who.txt") == b"2"


def test_names_with_no_dots_are_not_nodes() -> None:
    archive = zipfile.ZipFile(
        io.BytesIO(zip_bytes({"junit.xml": b'<testsuite><testcase name="x"/></testsuite>'}))
    )
    assert failing_nodes(archive) == ()


# --- a probe spends nothing ---------------------------------------------------------------------


def test_a_probe_never_sees_live_credentials(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((argv, kwargs["env"]))
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(
        ci_bisect,
        "subprocess",
        SimpleNamespace(
            run=fake_run,
            TimeoutExpired=subprocess.TimeoutExpired,
            STDOUT=subprocess.STDOUT,
        ),
    )
    monkeypatch.setattr(ci_bisect, "fetch_tree", lambda gh, sha, destination: tmp_path)
    monkeypatch.setenv("PPMA_LLM_API_KEY", "sk-live")
    monkeypatch.setenv("PPMA_LLM_BASE_URL", "http://gateway")
    work = tmp_path / "work"
    work.mkdir()
    case = Case("pytest", "node", nodes=("tests/x/test_y.py::TestY::test_a",))
    assert run_case(FakeGitHub(), "a" * 40, case, work, 10, "--locked") is True
    assert [argv[:3] for argv, _ in calls] == [
        ["uv", "sync", "--locked"],
        ["uv", "run", "--locked"],
    ]
    assert "PPMA_LLM_API_KEY" not in calls[0][1]
    assert "PPMA_LLM_BASE_URL" not in calls[0][1]
    assert calls[1][0][-1] == "tests/x/test_y.py::TestY::test_a"


def test_a_soak_probe_replays_and_never_records(tmp_path: Path) -> None:
    case = Case("soak", "errors/error_logs", cassette=b"{}", agent="openai", model="m1")
    argv = case.argv(tmp_path, "--locked")
    inference = argv[argv.index("--inference") : argv.index("--inference") + 2]
    assert inference == ["--inference", "replay"]
    assert "record" not in argv
    assert "live" not in argv
    agent_model = argv[argv.index("--agent-model") : argv.index("--agent-model") + 2]
    assert agent_model == ["--agent-model", "m1"]
    assert (tmp_path / "night.cassette.json").read_bytes() == b"{}"


# --- the comment --------------------------------------------------------------------------------


def test_the_hand_command_probes_node_ids_not_a_case_identity() -> None:
    case = Case("pytest", "meal/night", nodes=("tests/x/test_y.py::TestY::test_night",))
    body = comment_body(
        red="f" * 40,
        green="a" * 40,
        case=case,
        verdict=ci_bisect.Verdict("not_bisectable", reason="budget_exhausted"),
        repo="o/r",
        pulls=[],
        run="9",
        attempt="1",
    )
    assert "tests/x/test_y.py::TestY::test_night" in body
    assert '"meal/night"' not in body.split("### Re-run by hand", 1)[1]


def test_the_comment_names_the_culprit_and_its_pull_request() -> None:
    verdict = ci_bisect.Verdict("culprit", sha="d" * 40)
    body = comment_body(
        red="f" * 40,
        green="a" * 40,
        case=Case("pytest", "tests/x/test_y.py::TestY::test_a"),
        verdict=verdict,
        repo="o/r",
        pulls=[7],
        run="9",
        attempt="1",
    )
    assert f"First bad commit: `{'d' * 40}` (#7)." in body
    assert f"compare/{'a' * 40}..." in body
    assert "tests/x/test_y.py::TestY::test_a" in body
    assert "No live model call was made" in body
    assert "<!-- ppma-nightly-bisect: run=9 attempt=1 sha=" in body


def test_a_secret_or_a_home_path_never_reaches_the_comment() -> None:
    text = redact("token ghp_abcdefghij1234 at /home/alice/ppma and C:\\Users\\alice\\ppma")
    assert "ghp_abcdefghij1234" not in text
    assert "/home/alice" not in text
    assert "<redacted-token>" in text
    assert "<home>" in text


# --- the whole night ---------------------------------------------------------------------------


def _stub_probes(monkeypatch: pytest.MonkeyPatch, failing: str) -> None:
    """Probe answers from the SHA alone: only ``failing`` fails."""
    monkeypatch.setattr(
        ci_bisect,
        "run_case",
        lambda gh, sha, case, work, timeout, lock: sha != failing,
    )


def test_bisect_night_comments_once_with_the_culprit(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_probes(monkeypatch, "c3")
    gh = red_night()
    assert bisect_night(gh, CHECK, ENV, dry_run=False) == "culprit c3; commented on #5"
    ((method, path, body),) = gh.writes()
    assert (method, path) == ("POST", "/issues/5/comments")
    assert "First bad commit: `c3` (#7)." in body["body"]


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.HTTPError("pulls", 403, "Forbidden", Message(), None),
        TimeoutError("the read timed out"),
        ConnectionResetError("the connection was reset"),
    ],
)
def test_a_failed_pull_lookup_still_comments_the_culprit(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """Review F1: a 403, a read timeout or a reset must not lose the comment."""
    _stub_probes(monkeypatch, "c3")
    gh = red_night()

    def call(method: str, path: str, body: Any = None) -> Any:
        if path.endswith("/pulls"):
            raise error
        return FakeGitHub.call(gh, method, path, body)

    monkeypatch.setattr(gh, "call", call)
    assert bisect_night(gh, CHECK, ENV, dry_run=False) == "culprit c3; commented on #5"
    ((_, _, body),) = gh.writes()
    assert "no pull request" in body["body"]


def test_a_probe_is_capped_by_what_the_budget_has_left(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review F2: the budget must bound the probe itself, not only the next probe's start."""
    timeouts: list[float] = []

    def fake(gh: Any, sha: str, case: Any, work: Any, timeout: float, lock: str) -> bool:
        timeouts.append(timeout)
        return sha != "c3"

    monkeypatch.setattr(ci_bisect, "run_case", fake)
    gh = red_night()
    assert bisect_night(gh, CHECK, {**ENV, "BISECT_BUDGET_S": "60"}, dry_run=False).startswith(
        "culprit"
    )
    assert timeouts
    assert max(timeouts) <= 60


def test_the_bisect_budget_fits_inside_its_step() -> None:
    """Review F2: a budget above the step's timeout would be killed before it could comment."""
    root = Path(__file__).resolve().parents[2]
    workflow = yaml.safe_load((root / ".github" / "workflows" / "nightly.yml").read_text())
    steps = workflow["jobs"]["report"]["steps"]
    step = next(s for s in steps if s.get("name") == "Name the culprit merge (never gates)")
    assert step["timeout-minutes"] * 60 >= ci_bisect.DEFAULT_BUDGET_S + 60


def test_a_duplicate_attempt_comments_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_probes(monkeypatch, "c3")
    gh = red_night()
    bisect_night(gh, CHECK, ENV, dry_run=False)
    writes = len(gh.writes())
    assert (
        bisect_night(gh, CHECK, ENV, dry_run=False) == "already bisected for this run and attempt"
    )
    assert len(gh.writes()) == writes


def test_a_dry_run_holds_a_listing_and_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_probes(monkeypatch, "c3")
    gh = red_night()
    assert bisect_night(gh, CHECK, ENV, dry_run=True) == (
        "would bisect 4 commits (c0...c3) for `pytest` `tests/x/test_y.py::TestY::test_a`"
    )
    assert gh.writes() == []


def test_a_red_night_with_no_earlier_green_comments_the_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review F3: a reason must reach the issue, not only the run log."""
    _stub_probes(monkeypatch, "c3")
    gh = red_night(green=None)
    assert bisect_night(gh, CHECK, ENV, dry_run=False) == (
        "not bisectable (no earlier green nightly); commented on #5"
    )
    ((_, _, body),) = gh.writes()
    assert "**Not bisectable**: `no earlier green nightly`." in body["body"]
    assert "there is no earlier green nightly" in body["body"]
    assert "<!-- ppma-nightly-bisect: run=9 attempt=1 sha=c3 -->" in body["body"]


def test_a_range_that_does_not_connect_comments_the_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_probes(monkeypatch, "c3")
    gh = red_night(parents={})
    assert "not a first-parent descendant" in bisect_night(gh, CHECK, ENV, dry_run=False)
    ((_, _, body),) = gh.writes()
    assert "last green `c0`" in body["body"]


def test_a_live_only_night_comments_why_it_cannot_bisect(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_probes(monkeypatch, "c3")
    gh = red_night()
    assert "live-only" in bisect_night(gh, {"live": {"result": "failure"}}, ENV, dry_run=False)
    ((_, _, body),) = gh.writes()
    assert "No commit was probed" in body["body"]


def test_a_reason_is_commented_once(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_probes(monkeypatch, "c3")
    gh = red_night(green=None)
    bisect_night(gh, CHECK, ENV, dry_run=False)
    writes = len(gh.writes())
    assert (
        bisect_night(gh, CHECK, ENV, dry_run=False) == "already bisected for this run and attempt"
    )
    assert len(gh.writes()) == writes


def test_a_red_night_with_no_issue_is_not_bisectable(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_probes(monkeypatch, "c3")
    gh = red_night(issues=[])
    assert bisect_night(gh, CHECK, ENV, dry_run=False) == (
        "not bisectable: no open nightly issue to comment on"
    )


def test_a_hand_dry_run_lists_the_range_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gh = FakeGitHub(parents={"b": ["a"]})
    monkeypatch.setattr(ci_bisect, "GitHub", lambda repo, token: gh)
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    argv = ["--from", "a", "--to", "b", "--case", "tests/x/test_y.py::TestY::test_a", "--dry-run"]
    assert ci_bisect.main(argv) == 0
    assert "would bisect 2 commits" in capsys.readouterr().out
    assert gh.writes() == []


def test_a_hand_soak_case_reads_its_cassette(tmp_path: Path) -> None:
    cassette = tmp_path / "night.cassette.json"
    cassette.write_bytes(b'{"synthetic": true}')
    args = argparse.Namespace(cassette=str(cassette), case="errors/error_logs")
    case = ci_bisect.hand_case(args)
    assert (case.kind, case.label) == ("soak", "errors/error_logs")
    assert case.cassette == b'{"synthetic": true}'


# --- the workflow -------------------------------------------------------------------------------


def test_the_report_job_bisects_after_the_report_and_never_gates() -> None:
    root = Path(__file__).resolve().parents[2]
    workflow = yaml.safe_load((root / ".github" / "workflows" / "nightly.yml").read_text())
    steps = workflow["jobs"]["report"]["steps"]
    names = [step.get("name") for step in steps]
    fetch = next(
        step for step in steps if step.get("name") == "Fetch the bisect script (never gates)"
    )
    bisect_step = next(
        step for step in steps if step.get("name") == "Name the culprit merge (never gates)"
    )
    assert fetch["continue-on-error"] is True
    assert "ci_bisect.py" in fetch["run"]
    assert bisect_step["continue-on-error"] is True
    assert bisect_step["timeout-minutes"] <= 10
    assert '--needs "$NEEDS"' in bisect_step["run"]
    assert bisect_step["env"]["NEEDS"] == "${{ toJSON(needs) }}"
    # Review F1: the culprit comment lists the pulls, so the job must be allowed to read them.
    assert workflow["jobs"]["report"]["permissions"]["pull-requests"] == "read"
    # The report runs first (it files the issue the bisect comments on); the red step stays last.
    assert names.index("Open, update or close the nightly issue") < names.index(
        "Name the culprit merge (never gates)"
    )
    assert names.index("Name the culprit merge (never gates)") < names.index(
        "The report did not finish"
    )
