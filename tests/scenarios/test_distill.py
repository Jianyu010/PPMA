"""#1291: distilling a synthetic recording into a probation case draft, offline."""

from __future__ import annotations

import json
import shutil
import zipfile
from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]

from tests.scenarios import __main__ as cli
from tests.scenarios.distill import distill, write_draft
from tests.scenarios.schema import Case, ValidationProblem, load_reservoir


def _message(**fields: object) -> dict[str, object]:
    base: dict[str, object] = {
        "id": "01HZZZZZZZZZZZZZZZZZZZZZZZ",
        "kind": "event",
        "type": "user.request",
        "space": "me",
        "source": "ppma",
        "payload": {"text": "Summarise the synthetic week"},
        "occurred_at": "2026-10-26T10:00:00Z",
    }
    base.update(fields)
    return base


def _export(path: Path, messages: list[dict[str, object]]) -> Path:
    rows = [
        {"seq": number, "recorded_at": "2026-10-26T10:00:00Z", "message": message}
        for number, message in enumerate(messages, start=1)
    ]
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"export_version": 1}))
        archive.writestr(
            "ledger/events.jsonl", "".join(json.dumps(row) + "\n" for row in rows) + "\n"
        )
    return path


def _recording(tmp_path: Path) -> Path:
    return _export(
        tmp_path / "export.zip",
        [
            _message(),
            _message(),
            _message(
                kind="event",
                type="fake.note",
                source="fake_app",
                payload={"text": "synthetic"},
            ),
            _message(kind="command", type="command.outcome", source="ppma", payload={}),
            _message(type="ui.opened", source="ppma", payload={}),
        ],
    )


def test_distill_turns_requests_and_app_events_into_steps(tmp_path: Path) -> None:
    draft = distill(
        _recording(tmp_path), case_id="long-trace", scenario="core-demo", synthetic=True
    )
    case = Case.model_validate(draft)
    assert case.status == "probation"
    assert case.implementation == "automated"
    assert case.steps == [
        {"request": "Summarise the synthetic week"},
        {"event": {"app": "fake_app", "type": "fake.note", "payload": {"text": "synthetic"}}},
    ]
    assert case.predicates == [{"ledger": {"kind": "event", "type": "fake.note", "count": ">=1"}}]
    assert draft["tier"] == "weekly"


def test_a_request_only_recording_gets_a_request_predicate(tmp_path: Path) -> None:
    recording = _export(tmp_path / "export.zip", [_message()])
    draft = distill(recording, case_id="trace", scenario="core-demo", synthetic=True)
    assert Case.model_validate(draft).predicates == [
        {"ledger": {"kind": "event", "type": "user.request", "count": ">=1"}}
    ]


def test_non_synthetic_recordings_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ValidationProblem, match="--synthetic"):
        distill(_recording(tmp_path), case_id="trace", scenario="core-demo", synthetic=False)


def test_an_empty_recording_is_refused(tmp_path: Path) -> None:
    recording = _export(tmp_path / "export.zip", [_message(kind="command")])
    with pytest.raises(ValidationProblem, match="no user requests"):
        distill(recording, case_id="trace", scenario="core-demo", synthetic=True)


def test_broken_exports_fail_closed(tmp_path: Path) -> None:
    broken = tmp_path / "broken.zip"
    broken.write_bytes(b"not a zip")
    with pytest.raises(ValidationProblem, match="unreadable export"):
        distill(broken, case_id="trace", scenario="core-demo", synthetic=True)
    without_ledger = tmp_path / "empty.zip"
    with zipfile.ZipFile(without_ledger, "w") as archive:
        archive.writestr("manifest.json", "{}")
    with pytest.raises(ValidationProblem, match=r"no ledger/events\.jsonl"):
        distill(without_ledger, case_id="trace", scenario="core-demo", synthetic=True)


def test_write_draft_is_schema_valid_and_refuses_to_overwrite(tmp_path: Path) -> None:
    draft = distill(
        _recording(tmp_path), case_id="long-trace", scenario="core-demo", synthetic=True
    )
    out = tmp_path / "cases" / "long-trace" / "case.yaml"
    write_draft(draft, out)
    assert Case.model_validate(yaml.safe_load(out.read_text(encoding="utf-8")))
    with pytest.raises(ValidationProblem, match="overwrite"):
        write_draft(draft, out)


def test_a_distilled_draft_is_accepted_by_the_reservoir(tmp_path: Path) -> None:
    # The reservoir sits where the checked-in one does, so an entrypoint resolves as it does there.
    root = tmp_path / "tests" / "scenarios"
    scenario_dir = root / "core-demo"
    scenario_dir.mkdir(parents=True)
    (scenario_dir / "scenario.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "core-demo",
                "title": "Demo",
                "goal": "A distilled draft stays inert until its author sharpens it",
                "family": "core",
                "owner": "@tester",
                "floor": "weekly",
                "floor_reason": "one weekly regression is the floor",
            }
        ),
        encoding="utf-8",
    )
    # `check` also validates the #2095 impact map, so the temp reservoir needs one.
    (root / "impact.yaml").write_text(
        yaml.safe_dump(
            {"version": 1, "entries": [{"paths": ["src/ppma/core/*"], "scenarios": ["core-demo"]}]}
        ),
        encoding="utf-8",
    )
    # `check` also validates the #2039 coverage manifest.
    (root / "coverage.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "capabilities": [
                    {
                        "id": "core-demo-capability",
                        "title": "Demo capability",
                        "description": "Synthetic coverage for distilled draft test",
                        "cadence": "weekly",
                        "proof_kind": ["fake"],
                        "rows": [{"platform": "linux", "backend": "fake"}],
                        "in_suite": ["tests/scenarios/test_distill.py"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    draft = distill(
        _recording(tmp_path), case_id="long-trace", scenario="core-demo", synthetic=True
    )
    write_draft(draft, scenario_dir / "cases" / "long-trace" / "case.yaml")
    # The reservoir resolves an entrypoint against the tree above the scenario tree, as the
    # checked-in one resolves against the repository root.
    entrypoint = root / "fake_entrypoint.py"
    shutil.copy(Path(__file__).with_name("fake_entrypoint.py"), entrypoint)
    entries = load_reservoir(root)
    assert [
        (scenario.id, case.id, case.status, case.implementation)
        for scenario, cases in entries
        for case, _ in cases
    ] == [("core-demo", "long-trace", "probation", "automated")]
    assert cli.main(["check", "--root", str(root)]) == 0


def test_cli_distill_requires_consent_and_writes_a_draft(tmp_path: Path) -> None:
    recording = _recording(tmp_path)
    out = tmp_path / "cases" / "long-trace" / "case.yaml"
    with pytest.raises(SystemExit):
        cli.main(
            [
                "distill",
                str(recording),
                "--scenario",
                "core-demo",
                "--case-id",
                "long-trace",
                "--out",
                str(out),
            ]
        )
    assert (
        cli.main(
            [
                "distill",
                str(recording),
                "--scenario",
                "core-demo",
                "--case-id",
                "long-trace",
                "--synthetic",
                "--out",
                str(out),
            ]
        )
        == 0
    )
    assert Case.model_validate(yaml.safe_load(out.read_text(encoding="utf-8")))
