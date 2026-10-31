"""Offline tests for the Weekly's promotion PR (§11.1)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import ci_scenario_promote as promoter

SHA = "0123456789abcdef0123456789abcdef01234567"
DIGEST = "a" * 64
OTHER = "b" * 64


def _case(
    case_id: str = "case",
    *,
    status: str = "probation",
    backends: list[str] | None = None,
    platforms: list[str] | None = None,
) -> Any:
    return SimpleNamespace(
        id=case_id,
        status=status,
        backends=backends if backends is not None else ["openai-compat"],
        platforms=platforms if platforms is not None else ["linux"],
    )


def _entries(*cases: tuple[Any, Any]) -> list[tuple[Any, list[tuple[Any, str]]]]:
    return [(scenario, [(case, DIGEST)]) for scenario, case in cases]


def _report(
    *,
    tier: str = "weekly",
    backend: str = "openai-compat",
    platform: str = "linux",
    state: str = "PASS",
    candidate: str = SHA,
    cancelled: bool = False,
    verdicts: list[dict[str, Any]] | None = None,
    cases: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "tier": tier,
        "backend": backend,
        "platform": platform,
        "state": state,
        "cancelled": cancelled,
        "candidate_sha": candidate,
        "case_verdicts": verdicts
        if verdicts is not None
        else [{"scenario_id": "family", "case_id": "case", "state": "PASS", "decided": 1}],
        "cases": cases
        if cases is not None
        else [{"scenario_id": "family", "case_id": "case", "case_sha256": DIGEST}],
    }


def _promote(
    case: Any | None = None,
    reports: list[dict[str, Any]] | None = None,
) -> tuple[list[promoter.Promotion], list[promoter.Refusal]]:
    scenario = SimpleNamespace(id="family")
    return promoter.promotable(
        _entries((scenario, case if case is not None else _case())),
        reports if reports is not None else [_report()],
    )


def test_a_green_weekly_promotes_the_case_it_proved() -> None:
    promoted, refused = _promote()
    assert refused == []
    assert [(item.identity, item.backend, item.digest) for item in promoted] == [
        ("family/case", "openai-compat", DIGEST)
    ]
    # The path is what the contents and trees APIs take: repository-relative, never a host path.
    assert promoted[0].path == Path("tests/scenarios/family/cases/case/case.yaml")


def test_an_active_case_is_left_alone() -> None:
    promoted, refused = _promote(_case(status="active"))
    assert (promoted, refused) == ([], [])


@pytest.mark.parametrize("status", ["quarantined", "retired"])
def test_only_probation_is_promoted(status: str) -> None:
    assert _promote(_case(status=status)) == ([], [])


def test_a_row_the_weekly_never_ran_is_refused() -> None:
    promoted, refused = _promote(_case(backends=["claude-code"]))
    assert promoted == []
    assert [item.reason for item in refused] == ["no green Weekly ran its row"]


def test_a_case_outside_the_reports_platform_is_refused() -> None:
    _, refused = _promote(_case(platforms=["windows"]))
    assert [item.reason for item in refused] == ["no green Weekly ran its row"]


def test_a_deterministic_case_needs_the_fake_row() -> None:
    case = _case(backends=["fake"])
    assert _promote(case, [_report()])[1][0].reason == "no green Weekly ran its row"
    promoted, refused = _promote(case, [_report(backend="fake")])
    assert refused == []
    assert promoted[0].backend == "fake"


@pytest.mark.parametrize(
    ("verdicts", "reason"),
    [
        ([], "the Weekly holds no verdict for it"),
        (
            [{"scenario_id": "family", "case_id": "case", "state": "FAIL", "decided": 1}],
            "the Weekly said FAIL",
        ),
        (
            [
                {
                    "scenario_id": "family",
                    "case_id": "case",
                    "state": "PASS",
                    "decided": 1,
                    "hard_invariant_failed": True,
                }
            ],
            "a hard invariant failed under it",
        ),
        (
            [{"scenario_id": "family", "case_id": "case", "state": "PASS", "decided": 0}],
            "the verdict decided no attempt",
        ),
    ],
)
def test_a_verdict_that_is_not_a_clean_pass_is_refused(
    verdicts: list[dict[str, Any]], reason: str
) -> None:
    promoted, refused = _promote(reports=[_report(verdicts=verdicts)])
    assert promoted == []
    assert [item.reason for item in refused] == [reason]


def test_a_case_edited_since_the_run_stays_in_probation() -> None:
    _, refused = _promote(
        reports=[
            _report(cases=[{"scenario_id": "family", "case_id": "case", "case_sha256": OTHER}])
        ]
    )
    assert [item.reason for item in refused] == ["the case changed since the Weekly ran it"]


@pytest.mark.parametrize(
    ("report", "why"),
    [
        (_report(tier="nightly"), "a 'nightly' report is not a Weekly"),
        (_report(candidate="main"), "the report is not bound to a candidate SHA"),
        (_report(cancelled=True), "the run was cancelled, so its rows are not decisions"),
        (
            _report(backend="fake", platform="windows"),
            "a deterministic report must come from the Linux fake lane",
        ),
    ],
)
def test_a_report_that_cannot_prove_anything_promotes_nothing(
    report: dict[str, Any], why: str
) -> None:
    assert promoter.not_green(report) == why
    promoted, refused = _promote(reports=[report])
    assert promoted == []
    assert [item.reason for item in refused] == ["no green Weekly ran its row"]


def test_a_biweekly_green_stands_in_for_the_weekly() -> None:
    assert promoter.not_green(_report(tier="biweekly")) is None
    assert len(_promote(reports=[_report(tier="biweekly")])[0]) == 1


def test_the_first_usable_report_decides() -> None:
    _, refused = _promote(
        reports=[_report(cancelled=True), _report(verdicts=[], cases=[])],
    )
    assert [item.reason for item in refused] == ["the Weekly holds no verdict for it"]


def test_a_report_only_receipt_is_usable_because_the_lane_earned_the_green() -> None:
    # The runner never writes `state: PASS` (its receipt is report-only and stays BLOCKED until a
    # release verifier exists); green is the lane's own success, not a field inside the report.
    report = _report(state="BLOCKED")
    assert promoter.not_green(report) is None
    assert len(_promote(reports=[report])[0]) == 1


def test_the_status_line_is_the_only_byte_that_moves() -> None:
    text = "id: case\nstatus: probation  # seeded\nplatforms: [linux]\n"
    assert promoter.promote_text(text) == "id: case\nstatus: active  # seeded\nplatforms: [linux]\n"


@pytest.mark.parametrize(
    "text",
    [
        "id: case\nplatforms: [linux]\n",  # no status line
        "status: active\n",
        "status: probation\nstatus: probation\n",  # two: never guess which one
    ],
)
def test_a_file_without_exactly_one_probation_line_is_a_refusal(text: str) -> None:
    assert promoter.promote_text(text) is None


def test_the_body_names_every_promoted_case() -> None:
    promoted, _ = _promote()
    text = promoter.body(promoted)
    assert "| `family/case` | `openai-compat` | PASS |" in text
    assert "§11.1" in text


class FakeRepo:
    """A ``Repo`` whose REST calls are recorded instead of made."""

    def __init__(
        self,
        *,
        head: str = "h" * 40,
        files: dict[str, str] | None = None,
        pull: dict[str, Any] | None = None,
    ) -> None:
        self._head, self.files, self.pull = head, files or {}, pull
        self.calls: list[tuple[Any, ...]] = []

    def open_pull(self) -> dict[str, Any] | None:
        return self.pull

    def head(self) -> str:
        return self._head

    def file(self, path: str, ref: str) -> str | None:
        return self.files.get(path)

    def commit(self, parent: str, files: dict[str, str], message: str) -> str:
        self.calls.append(("commit", parent, files))
        return "c" * 40

    def point(self, sha: str) -> None:
        self.calls.append(("point", sha))

    def create_pull(self, text: str) -> int:
        self.calls.append(("create_pull", text))
        return 7

    def update_pull(self, number: int, text: str) -> None:
        self.calls.append(("update_pull", number, text))

    def close_pull(self, number: int) -> None:
        self.calls.append(("close_pull", number))


def _open(repo: FakeRepo, *, dry_run: bool = False) -> str:
    promoted, _ = _promote()
    path = promoted[0].path.as_posix()
    repo.files.setdefault(path, "id: case\nstatus: probation\n")
    return promoter.open_pr(repo, promoted, dry_run=dry_run)


def test_a_promotion_opens_one_pr_on_its_own_branch() -> None:
    repo = FakeRepo()
    assert _open(repo) == "pr: #7 promotes 1 cases"
    ((_, parent, files),) = [call for call in repo.calls if call[0] == "commit"]
    assert parent == "h" * 40
    assert list(files.values()) == ["id: case\nstatus: active\n"]
    assert [call[0] for call in repo.calls] == ["commit", "point", "create_pull"]
    assert "proved these probation cases (§11.1)" in repo.calls[-1][1]


def test_a_second_weekly_updates_the_open_pr_instead_of_opening_another() -> None:
    repo = FakeRepo(pull={"number": 9})
    assert _open(repo) == "pr: #9 promotes 1 cases (updated)"
    assert repo.calls[-1][:2] == ("update_pull", 9)


def test_nothing_to_promote_closes_the_stale_pr() -> None:
    repo = FakeRepo(pull={"number": 9})
    assert promoter.open_pr(repo, []) == "pr: nothing to promote; closed #9"
    assert repo.calls == [("close_pull", 9)]


def test_a_dry_run_writes_nothing() -> None:
    repo = FakeRepo(pull={"number": 9})
    assert _open(repo, dry_run=True) == f"pr: would promote 1 cases on {'h' * 7}"
    assert repo.calls == []


def test_a_case_yaml_that_no_longer_says_probation_is_skipped_not_fatal() -> None:
    # A verified plan and main's head can still race; one case moving must not cost the rest.
    repo = FakeRepo(pull={"number": 9})
    promoted, _ = _promote()
    repo.files[promoted[0].path.as_posix()] = "status: active\n"
    result = promoter.open_pr(repo, promoted)
    assert result == (
        "pr: nothing to promote; closed #9"
        "; skipped 1: family/case has no single `status: probation` line"
    )
    assert repo.calls == [("close_pull", 9)]


def test_a_case_missing_at_head_is_skipped_and_named() -> None:
    repo = FakeRepo()
    promoted, _ = _promote()
    result = promoter.open_pr(repo, promoted)
    assert "skipped 1: family/case missing on main" in result
    assert [call[0] for call in repo.calls] == []


def test_only_the_case_that_still_moves_is_committed() -> None:
    repo = FakeRepo()
    promoted, _ = _promote()
    second = promoter.Promotion(
        scenario="family",
        case="other",
        path=Path("tests/scenarios/family/cases/other/case.yaml"),
        digest=OTHER,
        backend="openai-compat",
    )
    repo.files[promoted[0].path.as_posix()] = "status: active\n"
    repo.files[second.path.as_posix()] = "id: other\nstatus: probation\n"
    result = promoter.open_pr(repo, [promoted[0], second])
    assert result == (
        "pr: #7 promotes 1 cases; skipped 1: family/case has no single `status: probation` line"
    )
    ((_, _, files),) = [call for call in repo.calls if call[0] == "commit"]
    assert list(files) == ["tests/scenarios/family/cases/other/case.yaml"]
    assert "| `family/other` |" in repo.calls[-1][1]
    assert "| `family/case` |" not in repo.calls[-1][1]


def _head(*cases: tuple[Any, str]) -> list[tuple[Any, list[tuple[Any, str]]]]:
    return [(SimpleNamespace(id="family"), [(case, digest) for case, digest in cases])]


def test_only_the_cases_main_still_holds_in_probation_are_promoted() -> None:
    promoted, _ = _promote()
    kept, skipped = promoter.verified(
        promoted, _head((_case(), DIGEST), (_case("retired-one", status="active"), DIGEST))
    )
    assert [item.identity for item in kept] == ["family/case"]
    assert skipped == []


@pytest.mark.parametrize(
    ("head_cases", "reason"),
    [
        ((), "no longer in main"),
        ((("active", DIGEST),), "already active on main"),
        ((("probation", OTHER),), "changed on main since the Weekly ran it"),
    ],
)
def test_a_case_that_moved_on_main_is_left_in_probation(
    head_cases: tuple[tuple[str, str], ...], reason: str
) -> None:
    promoted, _ = _promote()
    head = _head(*[(_case(status=status), digest) for status, digest in head_cases])
    kept, skipped = promoter.verified(promoted, head)
    assert kept == []
    assert [item.reason for item in skipped] == [reason]


def test_the_token_comes_from_the_runners_gh_token_when_no_flag_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Actions does not export GITHUB_TOKEN; the promotion step hands the owner token as GH_TOKEN.
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    assert promoter.token_from_env(None) == ""
    monkeypatch.setenv("GITHUB_TOKEN", "workflow")
    assert promoter.token_from_env("") == "workflow"
    monkeypatch.setenv("GH_TOKEN", "owner")
    assert promoter.token_from_env("") == "owner"
    assert promoter.token_from_env("explicit") == "explicit"


def test_main_reads_every_report_and_writes_the_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = tmp_path / "weekly.json"
    report.write_text(json.dumps(_report()), encoding="utf-8")
    out = tmp_path / "plan.json"
    monkeypatch.setattr(
        promoter,
        "load_reservoir",
        lambda root: _entries((SimpleNamespace(id="family"), _case())),
    )
    assert promoter.main(["plan", "--report", str(report), "--out", str(out)]) == 0
    plan = json.loads(out.read_text(encoding="utf-8"))
    assert plan["promoted"] == [
        {"case": "family/case", "backend": "openai-compat", "digest": DIGEST}
    ]


def test_an_unreadable_report_is_a_usage_error(tmp_path: Path) -> None:
    bad = tmp_path / "nope.json"
    assert promoter.main(["plan", "--report", str(bad)]) == 2
    bad.write_text("[1]", encoding="utf-8")
    assert promoter.main(["plan", "--report", str(bad)]) == 2


def test_pr_needs_an_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    report = tmp_path / "weekly.json"
    report.write_text(json.dumps(_report()), encoding="utf-8")
    monkeypatch.setattr(promoter, "load_reservoir", lambda root: [])
    code = promoter.main(["pr", "--report", str(report), "--repo", "", "--token", ""])
    assert code == 2


def test_pr_without_the_base_tree_promotes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The PR rewrites main's head, so a run that names no base tree cannot verify what it flips.
    report = tmp_path / "weekly.json"
    report.write_text(json.dumps(_report()), encoding="utf-8")
    monkeypatch.setattr(promoter, "load_reservoir", lambda root: [])
    code = promoter.main(["pr", "--report", str(report), "--repo", "o/r", "--token", "t"])
    assert code == 2


def test_pr_verifies_the_base_tree_before_it_flips_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    report = tmp_path / "weekly.json"
    report.write_text(json.dumps(_report()), encoding="utf-8")
    candidate, head = tmp_path / "candidate", tmp_path / "head"

    def load(root: Path) -> list[tuple[Any, list[tuple[Any, str]]]]:
        # The candidate still holds what the run proved; main's head has moved on.
        return (
            _entries((SimpleNamespace(id="family"), _case()))
            if root == candidate
            else _head((_case(), OTHER))
        )

    monkeypatch.setattr(promoter, "load_reservoir", load)
    fake = FakeRepo()
    monkeypatch.setattr(promoter, "Repo", lambda gh: fake)
    code = promoter.main(
        [
            "pr",
            "--report",
            str(report),
            "--root",
            str(candidate),
            "--head-root",
            str(head),
            "--repo",
            "o/r",
            "--token",
            "t",
        ]
    )
    printed = capsys.readouterr()
    assert code == 0
    assert "promotion skipped family/case: changed on main" in printed.err
    assert fake.calls == []
    assert "pr: nothing to promote" in printed.out
