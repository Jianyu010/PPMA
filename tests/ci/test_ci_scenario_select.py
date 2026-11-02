"""Offline tests for nightly impact selection, anchors and the shadow sample (#2095)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import ci_scenario_select
from tests.scenarios import runner
from tests.scenarios.schema import (
    Case,
    ImpactMap,
    Scenario,
    ValidationProblem,
    case_hash,
    fake_only,
    load_impact,
    load_reservoir,
)

SCENARIO_ROOT = Path(__file__).resolve().parents[1] / "scenarios"
REPO_ROOT = SCENARIO_ROOT.parents[1]
SHA = "0123456789abcdef0123456789abcdef01234567"


def _case(
    case_id: str = "case",
    *,
    tier: str = "nightly",
    status: str = "active",
    backends: list[str] | None = None,
    platforms: list[str] | None = None,
    calls: int = 2,
    anchor: bool = False,
    implementation: str = "automated",
    setup: dict[str, Any] | None = None,
) -> Any:
    return SimpleNamespace(
        id=case_id,
        tier=tier,
        status=status,
        backends=backends if backends is not None else ["openai-compat"],
        platforms=platforms if platforms is not None else ["linux"],
        budget=SimpleNamespace(calls=calls, minutes=1),
        anchor=anchor,
        implementation=implementation,
        entrypoint=None if implementation == "documented" else "tests/scenarios/fake.py::run",
        setup=setup if setup is not None else {"profile": "fresh"},
    )


def _scenario(
    scenario_id: str = "family",
    *,
    floor: str = "weekly",
    status: str = "active",
) -> Any:
    return SimpleNamespace(id=scenario_id, floor=floor, status=status)


def _rows(*cases: tuple[SimpleNamespace, SimpleNamespace]) -> list[tuple[Any, Any, str]]:
    return [(scenario, case, "a" * 64) for scenario, case in cases]


def _mapping(*entries: dict[str, Any]) -> ImpactMap:
    return ImpactMap.model_validate({"version": 1, "entries": list(entries)})


def _plain_mapping() -> ImpactMap:
    """A valid map whose entries select nothing from an empty change set."""
    return _mapping({"paths": ["docs/*"]})


def _select(rows: list[tuple[Any, Any, str]], **overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "tier": "nightly",
        "platform": "linux",
        "backend": "openai-compat",
        "candidate_sha": SHA,
        "max_calls": 300,
        "mapping": _plain_mapping(),
        "mapping_digest": "d" * 64,
    }
    fields.update(overrides)
    return ci_scenario_select.select(rows, **fields)


def test_applicable_rows_applies_tier_platform_backend_and_status() -> None:
    scenario = _scenario()
    nightly = _case("nightly")
    weekly = _case("weekly", tier="weekly")
    gui = _case("gui", backends=["fake"], setup={"profile": "fake", "ui": "web"})
    mac = _case("mac", platforms=["macos"])
    claude = _case("claude", backends=["claude-code"])
    retired = _case("retired", status="retired", tier="weekly")
    entries = [
        (scenario, [(case, "a" * 64) for case in (nightly, weekly, gui, mac, claude, retired)])
    ]
    rows = ci_scenario_select.applicable_rows(
        entries, tier="nightly", platform="linux", backend="openai-compat"
    )
    assert [case.id for _, case, _ in rows] == ["nightly"]
    # A weekly run covers every nightly and weekly case; a retired case never runs.
    weekly_rows = ci_scenario_select.applicable_rows(
        entries, tier="weekly", platform="linux", backend="openai-compat"
    )
    assert [case.id for _, case, _ in weekly_rows] == ["nightly", "weekly"]
    # The GUI group is opt-in: without it a `ui: web` case is never selected.
    with_gui = ci_scenario_select.applicable_rows(
        [(scenario, [(gui, "a" * 64)])],
        tier="nightly",
        platform="linux",
        backend="fake",
        gui=True,
    )
    assert [case.id for _, case, _ in with_gui] == ["gui"]


def test_selection_always_keeps_anchors_floors_and_deterministic_cases() -> None:
    rows = _rows(
        (_scenario("a"), _case("anchor", anchor=True)),
        (_scenario("b", floor="nightly"), _case("floor")),
        (_scenario("c", floor="weekly"), _case("deterministic", backends=["fake"])),
        (_scenario("d", floor="weekly"), _case("droppable")),
    )
    record = _select(rows, sample_fraction=0.0, shadow_fraction=0.0)
    assert record["state"] == "OK"
    assert record["mode"] == "impact"
    assert record["mandatory"]["anchors"] == ["a/anchor"]
    assert record["mandatory"]["floor"] == ["b/floor"]
    assert record["mandatory"]["deterministic"] == ["c/deterministic"]
    assert record["selected"] == ["a/anchor", "b/floor", "c/deterministic"]
    assert record["omitted"] == [{"case": "d/droppable", "reason": record["omitted"][0]["reason"]}]


def test_selection_adds_scenarios_and_cases_the_change_names() -> None:
    rows = _rows(
        (_scenario("mapped"), _case("one")),
        (_scenario("by-case"), _case("two")),
        (_scenario("untouched"), _case("three")),
    )
    mapping = _mapping(
        {"paths": ["src/ppma/missions/*"], "scenarios": ["mapped"]},
        {"paths": ["src/ppma/core/*"], "cases": ["by-case/two"]},
    )
    record = _select(
        rows,
        mapping=mapping,
        changed_paths=["src/ppma/missions/dispatch.py", "src/ppma/core/rules.py"],
        sample_fraction=0.0,
        shadow_fraction=0.0,
    )
    assert record["mandatory"]["impact"] == ["by-case/two", "mapped/one"]
    assert record["selected"] == ["by-case/two", "mapped/one"]
    assert [item["case"] for item in record["omitted"]] == ["untouched/three"]


def test_selection_is_reproducible_and_samples_by_sha() -> None:
    rows = _rows(*[(_scenario(f"s{index}"), _case("c")) for index in range(200)])
    first = _select(rows, sample_fraction=0.5, shadow_fraction=0.0)
    again = _select(rows, sample_fraction=0.5, shadow_fraction=0.0)
    other = _select(rows, candidate_sha="f" * 40, sample_fraction=0.5, shadow_fraction=0.0)
    assert first["selected"] == again["selected"]
    assert 0 < len(first["selected"]) < len(rows)
    assert first["selected"] != other["selected"]


def test_shadow_sample_is_disjoint_from_selection_and_never_fake_only() -> None:
    rows = _rows(
        (_scenario("keeper"), _case("anchor", anchor=True)),
        *[(_scenario(f"s{index}"), _case("live")) for index in range(50)],
        (_scenario("free", floor="weekly"), _case("fake", backends=["fake"])),
    )
    record = _select(rows, sample_fraction=0.0, shadow_fraction=1.0)
    selected = set(record["selected"])
    shadow = set(record["shadow"])
    assert selected == {"keeper/anchor", "free/fake"}
    assert selected.isdisjoint(shadow)
    assert len(shadow) == 50
    # A deterministic case is always selected, never a shadow candidate.
    assert not any(item.endswith("/fake") for item in shadow)


def test_unknown_changed_path_fails_open_to_every_case() -> None:
    rows = _rows((_scenario("a", floor="weekly"), _case("one")), (_scenario("b"), _case("two")))
    record = _select(rows, changed_paths=["unmapped/thing.py"], sample_fraction=0.0)
    assert record["mode"] == "all-fail-open"
    assert record["selected"] == ["a/one", "b/two"]
    assert "unmapped/thing.py" in record["reason"]


def test_missing_or_invalid_mapping_fails_open_to_every_case() -> None:
    rows = _rows((_scenario("a"), _case("one")))
    missing = _select(rows, mapping=None, mapping_digest=None)
    assert missing["mode"] == "all-fail-open"
    assert missing["selected"] == ["a/one"]
    assert missing["reason"] == "impact mapping unavailable"

    invalid = _select(rows, mapping=None, problems=["impact mapping unusable: boom"])
    assert invalid["mode"] == "all-fail-open"
    assert invalid["problems"] == ["impact mapping unusable: boom"]
    assert invalid["reason"] == "impact mapping unusable: boom"


def test_weekly_and_biweekly_ignore_selection() -> None:
    rows = _rows(
        (_scenario("a"), _case("one")),
        (_scenario("b"), _case("two", anchor=True)),
    )
    weekly = _select(rows, tier="weekly", sample_fraction=0.0, shadow_fraction=0.0)
    assert weekly["selected"] == ["a/one", "b/two"]
    assert weekly["shadow"] == []
    assert weekly["mode"] == "all"
    assert "every applicable case" in weekly["reason"]


def test_reserved_calls_over_the_cap_block_the_selection() -> None:
    rows = _rows(
        (_scenario("a"), _case("one", calls=100)),
        (_scenario("b"), _case("two", calls=100)),
    )
    record = _select(rows, max_calls=300)
    assert record["state"] == "BLOCKED"
    assert "the cap is 300" in record["reason"]
    # A fake lane spends no model calls, so the same set is affordable there.
    fake = _select(
        _rows((_scenario("a"), _case("one", calls=100, backends=["fake"]))),
        backend="fake",
        max_calls=0,
    )
    assert fake["state"] == "OK"


def test_no_applicable_rows_blocks_instead_of_running_nothing() -> None:
    record = _select([])
    assert record["state"] == "BLOCKED"
    assert record["reason"] == "no applicable cases"


def test_budget_table_reserves_the_retry() -> None:
    record = _select(_rows((_scenario("a"), _case("one", calls=4))))
    table = record["budget"]["per_case"]
    assert [(item["case"], item["role"], item["reserved_calls"]) for item in table] == [
        ("a/one", "selected", 8)
    ]
    assert record["budget"]["repeats"] == 1
    assert record["budget"]["retry_reserve"] == 1


def test_shadow_reserves_one_attempt_not_the_nightly_retry() -> None:
    # The runner executes a shadow row once with retry=0 and reserves `calls * 1` for it
    # (`reserved_call_ceiling`); the selector must agree or the two receipts contradict.
    rows = _rows(
        (_scenario("core"), _case("anchor", anchor=True, calls=100)),
        *[(_scenario(f"s{index}"), _case("live", calls=10)) for index in range(5)],
    )
    record = _select(rows, sample_fraction=0.0, shadow_fraction=1.0, max_calls=250)
    table = {
        (item["case"], item["role"]): item["reserved_calls"]
        for item in record["budget"]["per_case"]
    }
    assert table[("core/anchor", "selected")] == 200  # repeats 1 + the nightly retry
    assert table[("s0/live", "shadow")] == 10
    # 200 selected calls + 50 shadow calls fit the cap; a two-attempt shadow reserve would not.
    assert record["budget"]["selected_calls"] == 200
    assert record["budget"]["shadow_calls"] == 50
    assert record["budget"]["reserved_calls"] == 250
    assert record["state"] == "OK"


def test_a_documented_or_entrypoint_less_case_is_never_sampled_or_shadowed() -> None:
    # The runner refuses the entire selected set for such a case, so a sample that picked one
    # could only abort the night; it must stay omitted while the executable cases run.
    bare = _case("bare")
    bare.entrypoint = None
    rows = _rows(
        (_scenario("a"), _case("live")),
        (_scenario("b"), _case("docs", implementation="documented")),
        (_scenario("c"), bare),
    )
    record = _select(rows, sample_fraction=1.0, shadow_fraction=1.0)
    assert record["selected"] == ["a/live"]
    assert record["shadow"] == []
    assert [item["case"] for item in record["omitted"]] == ["b/docs", "c/bare"]


def _write_impact(root: Path, text: str) -> Path:
    path = root / "impact.yaml"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def entries() -> list[tuple[SimpleNamespace, list[tuple[SimpleNamespace, str]]]]:
    return [
        (_scenario("mapped"), [(_case("one"), "a" * 64)]),
        (_scenario("retired", status="retired"), [(_case("two"), "b" * 64)]),
    ]


def test_load_impact_accepts_an_unknown_path_entry_and_digests_the_bytes(
    tmp_path: Path, entries: list[tuple[SimpleNamespace, list[tuple[SimpleNamespace, str]]]]
) -> None:
    text = (
        "version: 1\nentries:\n  - paths: [docs/*]\n  - paths: [src/*]\n    cases: [mapped/one]\n"
    )
    path = _write_impact(tmp_path, text)
    mapping, digest = load_impact(tmp_path, entries)  # type: ignore[arg-type]
    assert [entry.scenarios for entry in mapping.entries] == [[], []]
    assert digest == hashlib.sha256(path.read_bytes()).hexdigest()
    # A retired scenario needs no mapping, while `mapped` is covered by its one case entry.
    assert all(not entry.scenarios for entry in mapping.entries)


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("version: 1\nentries:\n  - paths: [docs/*]\n", "scenarios with no impact mapping: mapped"),
        ("version: 1\nentries:\n  - paths: [docs/*]\n    scenarios: [nope]\n", "unknown scenario"),
        ("version: 1\nentries:\n  - paths: [docs/*]\n    cases: [mapped/nope]\n", "unknown case"),
        (
            "version: 1\nentries:\n  - paths: [../etc/passwd]\n    scenarios: [mapped]\n",
            "invalid repository path glob",
        ),
        (
            "version: 1\nentries:\n  - paths: [src\\\\ppma]\n    scenarios: [mapped]\n",
            "invalid repository path glob",
        ),
        ("version: 2\nentries:\n  - paths: [docs/*]\n    scenarios: [mapped]\n", "version"),
        ("version: 1\nentries: []\n", "entries"),
    ],
)
def test_load_impact_rejects_an_unusable_mapping(
    tmp_path: Path,
    entries: list[tuple[SimpleNamespace, list[tuple[SimpleNamespace, str]]]],
    text: str,
    problem: str,
) -> None:
    _write_impact(tmp_path, text)
    with pytest.raises(ValidationProblem, match=problem):
        load_impact(tmp_path, entries)  # type: ignore[arg-type]


def test_load_impact_reports_a_missing_file(
    tmp_path: Path, entries: list[tuple[SimpleNamespace, list[tuple[SimpleNamespace, str]]]]
) -> None:
    with pytest.raises(ValidationProblem, match=r"impact\.yaml"):
        load_impact(tmp_path, entries)  # type: ignore[arg-type]


def test_checked_in_mapping_covers_every_scenario_and_most_anchors() -> None:
    entries = load_reservoir(SCENARIO_ROOT)
    mapping, digest = load_impact(SCENARIO_ROOT, entries)
    assert len(mapping.entries) >= len(entries)
    assert len(digest) == 64
    # An anchor protects a scenario's place in the night, so every scenario the nightly can
    # reach has one. "Reach" is the selector's own slice, not a re-derivation: the rows a
    # nightly selects from (`applicable_rows`, which drops non-active scenarios, retired and
    # quarantined cases, wrong platform, backend and a GUI case with no browser) and the cases
    # the runner can really execute. A weekly-only scenario (#2048's runtime edges) is never
    # in that slice, so it carries no anchor; its protection is the weekly floor.
    rows = ci_scenario_select.applicable_rows(
        entries, tier="nightly", platform="linux", backend="openai-compat", gui=False
    )
    reachable = [
        (scenario, case) for scenario, case, _ in rows if ci_scenario_select._executable(case)
    ]
    anchored = {scenario.id for scenario, case in reachable if case.anchor}
    assert {scenario.id for scenario, _ in reachable} <= anchored


def test_the_checked_in_night_has_something_to_shadow() -> None:
    """The shadow sample only fires on a case that is neither protected nor sampled (#2095).

    Reachability alone is not enough: every case of a nightly-floor scenario and every anchor
    is protected, so a reservoir with only those leaves the 10% shadow pool empty and no night
    can produce a ``selection missed`` finding. The pool member also has to belong to a
    scenario that keeps its place in the night through an anchor of its own.
    """
    entries = load_reservoir(SCENARIO_ROOT)
    rows = ci_scenario_select.applicable_rows(
        entries, tier="nightly", platform="linux", backend="openai-compat", gui=False
    )
    protected = {
        f"{scenario.id}/{case.id}"
        for scenario, case, _ in rows
        if case.anchor or scenario.floor == "nightly" or fake_only(case)
    }
    pool = sorted(
        f"{scenario.id}/{case.id}"
        for scenario, case, _ in rows
        if f"{scenario.id}/{case.id}" not in protected
        and not fake_only(case)
        and ci_scenario_select._executable(case)
    )
    assert pool, "no live nightly case can be shadowed: the shadow sample can never fire"
    anchored = {scenario.id for scenario, case, _ in rows if case.anchor}
    assert {identity.partition("/")[0] for identity in pool} <= anchored


def test_anchor_is_selection_metadata_and_never_changes_case_hash() -> None:
    entries = load_reservoir(SCENARIO_ROOT)
    scenario, case = next(
        (scenario, case)
        for scenario, cases in entries
        for case, _ in cases
        if scenario.id == "core-confidence" and case.id == "ambiguous-request"
    )
    assert case.anchor is True
    assert isinstance(scenario, Scenario)
    assert isinstance(case, Case)
    anchored = case_hash(scenario, case, [], REPO_ROOT)
    plain = case_hash(scenario, case.model_copy(update={"anchor": False}), [], REPO_ROOT)
    assert anchored == plain


class _FakeGitHub:
    def __init__(self) -> None:
        self.issues: list[dict[str, Any]] = []
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def open_finding_issues(self) -> list[dict[str, Any]]:
        return [dict(issue) for issue in self.issues]

    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        self.calls.append((method, path, body))
        if method == "POST" and path == "/issues" and body is not None:
            issue = {"number": len(self.issues) + 1, "title": body["title"]}
            self.issues.append(issue)
            return issue
        return {"id": len(self.calls)}


def test_shadow_findings_file_once_and_comment_afterwards() -> None:
    gh = _FakeGitHub()
    first = ci_scenario_select.file_shadow_findings(
        gh, ["family/missed", "family/missed"], sha=SHA, run_url="https://example.test/run"
    )
    assert first == ["opened #1"]
    created = gh.calls[0]
    assert created[2] is not None
    assert created[2]["title"] == "Selection missed (family/missed)"
    assert "source/nightly" in created[2]["labels"]
    assert ci_scenario_select.FINDING_MARKER in created[2]["body"]

    second = ci_scenario_select.file_shadow_findings(
        gh, ["family/missed"], sha="f" * 40, run_url="https://example.test/run2"
    )
    assert second == ["commented on #1"]
    assert len(gh.issues) == 1
    assert gh.calls[-1][1] == "/issues/1/comments"


def test_shadow_failure_never_decides_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario = _scenario()
    kept = _case("a")
    missed = _case("b")
    monkeypatch.setattr(
        runner,
        "load_reservoir",
        lambda root: [(scenario, [(kept, "a" * 64), (missed, "b" * 64)])],
    )
    monkeypatch.setattr(runner, "load_impact", lambda root, entries: (None, None))
    monkeypatch.setattr(
        runner,
        "select",
        lambda rows, **fields: {
            "state": "OK",
            "reason": "test selection",
            "selected": ["family/a"],
            "shadow": ["family/b"],
        },
    )

    def attempt(**fields: Any) -> dict[str, Any]:
        passed = fields["case"].id == "a"
        observation = {
            "scenario_id": fields["scenario"].id,
            "case_id": fields["case"].id,
            "case_sha256": fields["digest"],
            "implementation": "automated",
            "state": "OBSERVED_PASS" if passed else "FAIL",
            "reason": "declared predicate failed" if not passed else "local assertions only",
            "counts": True,
            "retry": fields["retry"],
        }
        fields["report"]["cases"].append(observation)
        return observation

    monkeypatch.setattr(runner, "_record_attempt", attempt)
    out = tmp_path / "receipt"
    code = runner.run(
        root=tmp_path,
        tier="nightly",
        agent="openai",
        model="synthetic-model",
        backend="openai-compat",
        platform="linux",
        max_calls=30,
        out=out,
        sha="b" * 40,
        impact=True,
    )
    report = json.loads((out / "scenario-execution.json").read_text(encoding="utf-8"))
    assert code == 0
    assert report["shadow_findings"] == ["family/b"]
    assert report["shadow_cases"] == ["family/b"]
    assert report["selection"]["selected"] == ["family/a"]
    shadow_rows = [item for item in report["cases"] if item.get("role") == "shadow"]
    assert [item["case_id"] for item in shadow_rows] == ["b"]


def test_impact_mode_refuses_a_non_nightly_tier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        runner, "load_reservoir", lambda root: [(_scenario(), [(_case(), "a" * 64)])]
    )
    out = tmp_path / "receipt"
    code = runner.run(
        root=tmp_path,
        tier="weekly",
        agent="openai",
        model="synthetic-model",
        backend="openai-compat",
        platform="linux",
        max_calls=30,
        out=out,
        sha="b" * 40,
        impact=True,
    )
    report = json.loads((out / "scenario-execution.json").read_text(encoding="utf-8"))
    assert code == 2
    assert report["reason"] == "impact selection is a nightly-only mode"


def test_cli_selects_from_the_checked_in_tree(tmp_path: Path) -> None:
    out = tmp_path / "selection.json"
    assert ci_scenario_select.main(["--candidate-sha", SHA, "--out", str(out)]) == 0
    record = json.loads(out.read_text(encoding="utf-8"))
    assert record["state"] == "OK"
    assert record["selected"]
    # A documentation change is mapped to no scenario and must not fail open.
    assert (
        ci_scenario_select.main(
            ["--candidate-sha", SHA, "--changed-path", "docs/contract.md", "--out", str(out)]
        )
        == 0
    )
    assert json.loads(out.read_text(encoding="utf-8"))["mode"] == "impact"


def test_cli_blocks_when_the_selection_cannot_fit_the_cap(tmp_path: Path) -> None:
    out = tmp_path / "selection.json"
    code = ci_scenario_select.main(["--candidate-sha", SHA, "--max-calls", "1", "--out", str(out)])
    assert code == 2
    record = json.loads(out.read_text(encoding="utf-8"))
    assert record["state"] == "BLOCKED"
    assert "the cap is 1" in record["reason"]
