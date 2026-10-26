"""#1291: manual checklists, their case_hash and stale sign-offs, all offline."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]

from tests.scenarios.manual import (
    ManualCase,
    Signoff,
    Verdict,
    evaluate_signoffs,
    load_manual_cases,
    load_signoff,
    manual_case_hash,
    parse_manual_case,
    required_platform,
    signoff_state,
)
from tests.scenarios.schema import Scenario, ValidationProblem, load_reservoir

SHA = "a" * 40
OTHER_SHA = "b" * 40
HASH = "c" * 64
OTHER_HASH = "d" * 64

BODY = """## Goal
Prove the synthetic trace stays honest.

## Setup
Install the candidate on a synthetic data directory.

## Steps
1. Ask one ambiguous question.

## Pass when
- [ ] The answer names its basis.

## Fail when
- A confident command contradicts the world.
"""


def _scenario(
    tmp_path: Path,
    *,
    goal: str = "A synthetic long trace stays honest",
    floor: str = "manual",
    activated_at: date | None = None,
) -> Path:
    root = tmp_path / "reservoir"
    case_dir = root / "core-demo" / "cases" / "long-trace"
    case_dir.mkdir(parents=True, exist_ok=True)
    meta: dict[str, object] = {
        "id": "core-demo",
        "title": "Demo",
        "goal": goal,
        "family": "core",
        "owner": "@tester",
        "floor": floor,
        "floor_reason": "manual checklist only",
    }
    if activated_at is not None:
        meta["activated_at"] = activated_at
    (root / "core-demo" / "scenario.yaml").write_text(
        yaml.safe_dump(meta),
        encoding="utf-8",
    )
    return root


def _case_md(**changes: object) -> str:
    meta = {
        "id": "long-trace",
        "title": "A week by hand",
        "tier": "manual",
        "differs_by": "state",
        "platforms": ["windows", "macos"],
        "backends": ["openai-compat"],
        "estimate_minutes": 90,
    }
    meta.update(changes)
    return "---\n" + str(yaml.safe_dump(meta)) + "---\n" + BODY


def _write_case(root: Path, text: str, *, directory: str = "long-trace") -> Path:
    path = root / "core-demo" / "cases" / directory / "case.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _write_automated_case(root: Path, case_id: str) -> Path:
    """One Linux `any`-backend case.yaml, enough for the sibling and three-case rules."""
    path = root / "core-demo" / "cases" / case_id / "case.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(
            {
                "id": case_id,
                "title": "A scripted sibling",
                "tier": "biweekly",
                "status": "active",
                "differs_by": "route",
                "platforms": ["linux"],
                "backends": ["any"],
                "budget": {"calls": 1, "minutes": 1},
                "setup": {},
                "steps": [{"request": "Synthetic request"}],
                "predicates": [{"ledger": {"kind": "event", "type": "user.request", "count": 1}}],
            }
        ),
        encoding="utf-8",
    )
    return path


def _scenario_model(goal: str = "A synthetic long trace stays honest") -> Scenario:
    return Scenario.model_validate(
        {
            "id": "core-demo",
            "title": "Demo",
            "goal": goal,
            "family": "core",
            "owner": "@tester",
            "floor": "manual",
            "floor_reason": "manual checklist only",
        }
    )


def _signoff(**changes: object) -> Signoff:
    meta: dict[str, object] = {
        "case": "core-demo/long-trace",
        "case_hash": HASH,
        "candidate_sha": SHA,
        "tester": "@tester",
        "platform": {"os": "windows", "version": "11", "build": "ppma 0.1.2.dev37"},
        "backend": "openai-compat",
        "agent": "openai",
        "model": "pinned-model",
        "verdict": "PASS",
        "checked": [1],
        "notes": "",
        "recording": "recording.zip",
        "signed_at": "2026-11-03T15:20:00Z",
    }
    meta.update(changes)
    return Signoff.model_validate({**meta, "signed_at": datetime(2026, 11, 3)})


def _case(tmp_path: Path) -> ManualCase:
    root = _scenario(tmp_path)
    path = _write_case(root, _case_md())
    return parse_manual_case(path)[0]


def test_parse_accepts_the_spec_checklist(tmp_path: Path) -> None:
    root = _scenario(tmp_path)
    case, body = parse_manual_case(_write_case(root, _case_md()))
    assert case.id == "long-trace"
    assert case.tier == "manual"
    assert case.estimate_minutes == 90
    assert "## Pass when" in body


def test_parse_rejects_a_missing_section_or_unknown_field(tmp_path: Path) -> None:
    root = _scenario(tmp_path)
    path = _write_case(root, _case_md().replace("## Fail when", "## Notes"))
    with pytest.raises(ValidationProblem, match="lacks sections"):
        parse_manual_case(path)
    unknown = _write_case(root, _case_md(severity="high"))
    with pytest.raises(ValidationProblem):
        parse_manual_case(unknown)


def test_parse_accepts_a_crlf_checklist(tmp_path: Path) -> None:
    """A Windows tester's editor saves CRLF; the headings must not carry the `\\r` (F5)."""
    root = _scenario(tmp_path)
    path = _write_case(root, _case_md().replace("\n", "\r\n"))
    case, body = parse_manual_case(path)
    assert case.id == "long-trace"
    assert "## Pass when" in body


def test_parse_rejects_duplicate_keys_and_missing_front_matter(tmp_path: Path) -> None:
    root = _scenario(tmp_path)
    duplicate = _write_case(root, "---\nid: long-trace\nid: other\n---\n" + BODY)
    with pytest.raises(ValidationProblem):
        parse_manual_case(duplicate)
    plain = _write_case(root, BODY)
    with pytest.raises(ValidationProblem, match="front matter"):
        parse_manual_case(plain)


def test_case_hash_ignores_admin_fields_and_tracks_meaning(tmp_path: Path) -> None:
    root = _scenario(tmp_path)
    base = _case(tmp_path)
    scenario = _scenario_model()
    digest = manual_case_hash(scenario, base, BODY, [], root)
    renamed = base.model_copy(update={"title": "Another title", "status": "active"})
    assert manual_case_hash(scenario, renamed, BODY, [], root) == digest
    assert manual_case_hash(scenario, base, BODY.replace("honest", "dishonest"), [], root) != digest
    renamed_scenario = _scenario_model(goal="A different scenario meaning")
    assert manual_case_hash(renamed_scenario, base, BODY, [], root) != digest


def test_load_manual_cases_returns_a_digest_and_rejects_identity_drift(
    tmp_path: Path,
) -> None:
    root = _scenario(tmp_path)
    _write_case(root, _case_md())
    loaded = load_manual_cases(root)
    assert [(scenario.id, case.id) for scenario, case, _ in loaded] == [("core-demo", "long-trace")]
    _write_case(root, _case_md(), directory="elsewhere")
    with pytest.raises(ValidationProblem, match="mismatched"):
        load_manual_cases(root)


def test_a_manual_case_cannot_shadow_an_automated_one(tmp_path: Path) -> None:
    root = _scenario(tmp_path)
    _write_case(root, _case_md())
    (root / "core-demo" / "cases" / "long-trace" / "case.yaml").write_text(
        "id: long-trace\n", encoding="utf-8"
    )
    with pytest.raises(ValidationProblem, match="duplicate/mismatched"):
        load_manual_cases(root)


def test_signoff_is_stale_for_another_sha_hash_row_or_pin() -> None:
    signoff = _signoff()
    current = dict(
        case_id="core-demo/long-trace",
        case_hash=HASH,
        candidate_sha=SHA,
        backend="openai-compat",
        agent="openai",
        model="pinned-model",
    )
    assert signoff_state(signoff, **current) == "CURRENT"
    for stale in (
        {"candidate_sha": OTHER_SHA},
        {"case_hash": OTHER_HASH},
        {"backend": "jiuwenswarm"},
        {"agent": "claude-code"},
        {"model": "another-model"},
        {"case_id": "core-demo/other"},
    ):
        assert signoff_state(signoff, **{**current, **stale}) == "STALE"


def test_load_signoff_reads_iso_timestamps(tmp_path: Path) -> None:
    path = tmp_path / "signoff.yaml"
    path.write_text(yaml.safe_dump(_signoff().model_dump(mode="json")), encoding="utf-8")
    assert load_signoff(path).signed_at.year == 2026


def test_windows_rows_are_required_and_macos_optional() -> None:
    assert required_platform("windows") is True
    assert required_platform("macos") is False


def _evaluate(case: ManualCase, signoffs: list[Signoff]) -> Verdict:
    return evaluate_signoffs(
        case,
        HASH,
        case_id="core-demo/long-trace",
        candidate_sha=SHA,
        agent="openai",
        model="pinned-model",
        signoffs=signoffs,
    )


def test_missing_required_row_blocks(tmp_path: Path) -> None:
    case = _case(tmp_path)
    verdict = _evaluate(case, [])
    assert verdict.state == "BLOCKED"
    assert {row.platform for row in verdict.rows if row.required} == {"windows"}


def test_stale_signoff_counts_as_missing(tmp_path: Path) -> None:
    case = _case(tmp_path)
    verdict = _evaluate(case, [_signoff(candidate_sha=OTHER_SHA)])
    assert verdict.state == "STALE"


def test_current_fail_fails_the_candidate(tmp_path: Path) -> None:
    case = _case(tmp_path)
    verdict = _evaluate(case, [_signoff(verdict="FAIL")])
    assert verdict.state == "FAIL"


def test_all_required_rows_current_pass(tmp_path: Path) -> None:
    case = _case(tmp_path)
    verdict = _evaluate(case, [_signoff()])
    assert verdict.state == "PASS"
    assert any(row.platform == "macos" and not row.required for row in verdict.rows)


def test_optional_macos_rows_never_block(tmp_path: Path) -> None:
    case = _case(tmp_path).model_copy(update={"platforms": ["macos"]})
    verdict = _evaluate(case, [])
    assert verdict.state == "PASS"
    assert all(not row.required for row in verdict.rows)


def test_a_manual_floor_is_met_by_its_checklist(tmp_path: Path) -> None:
    """§11.1 item 4 with #1291: a manual floor needs a case.md, and one checklist is enough."""
    root = _scenario(tmp_path)
    checklist = _write_case(root, _case_md())
    assert [scenario.id for scenario, _ in load_reservoir(root)] == ["core-demo"]
    checklist.unlink()
    with pytest.raises(ValidationProblem, match="no cases"):
        load_reservoir(root)


def test_a_retired_checklist_is_not_floor_coverage(tmp_path: Path) -> None:
    """A retired case.md cannot keep a manual floor green (#1291 review F3)."""
    root = _scenario(tmp_path)
    _write_case(root, _case_md(status="retired", retired_reason="Superseded by a newer trace"))
    with pytest.raises(ValidationProblem, match="no non-retired case meets manual floor"):
        load_reservoir(root)


def test_a_macos_only_checklist_cannot_meet_a_manual_floor(tmp_path: Path) -> None:
    """§11.1 item 4 with D10: only a required row stands in for human coverage."""
    root = _scenario(tmp_path)
    _write_case(root, _case_md(platforms=["macos"]))
    with pytest.raises(ValidationProblem, match="no non-retired case meets manual floor"):
        load_reservoir(root)


def test_a_manual_and_an_automated_case_can_share_a_manual_floor(tmp_path: Path) -> None:
    """The checklist meets the floor; an automated sibling just cannot stand in for it (F2)."""
    root = _scenario(tmp_path)
    _write_case(root, _case_md())
    _write_automated_case(root, "scripted")
    assert [scenario.id for scenario, _ in load_reservoir(root)] == ["core-demo"]


def test_checklists_count_toward_the_three_case_rule(tmp_path: Path) -> None:
    """A checklist is a case, so the 14-day rule counts it (#1291 review F15)."""
    root = _scenario(tmp_path, activated_at=date.today() - timedelta(days=15))
    _write_case(root, _case_md())
    _write_case(root, _case_md(id="mac-only", platforms=["macos"]), directory="mac-only")
    with pytest.raises(ValidationProblem, match="14 days without 3 distinct cases"):
        load_reservoir(root)
    _write_automated_case(root, "scripted")
    assert [scenario.id for scenario, _ in load_reservoir(root)] == ["core-demo"]


def test_a_biweekly_floor_is_met_by_its_checklist(tmp_path: Path) -> None:
    """§11.1 item 4: manual sign-offs are collected at the biweekly, so one meets that floor."""
    root = _scenario(tmp_path, floor="biweekly")
    _write_case(root, _case_md())
    assert [scenario.id for scenario, _ in load_reservoir(root)] == ["core-demo"]


def test_a_fixture_cannot_escape_the_reservoir(tmp_path: Path) -> None:
    """A checklist hashes only its own tree: `../..` and a missing file are rejected (F4)."""
    root = _scenario(tmp_path)
    _write_case(root, _case_md(fixtures=["../../../../outside.json"]))
    (tmp_path / "outside.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValidationProblem, match="leaves the scenario tree"):
        load_manual_cases(root)
    _write_case(root, _case_md(fixtures=["absent.json"]))
    with pytest.raises(ValidationProblem, match="missing fixture"):
        load_manual_cases(root)


def test_the_checked_in_checklist_parses() -> None:
    root = Path(__file__).resolve().parent
    loaded = {(scenario.id, case.id) for scenario, case, _ in load_manual_cases(root)}
    assert ("core-confidence", "semester-long-trace") in loaded
