"""Strict offline regression tests for the versioned scenario reservoir."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]  # dev toolchain provides PyYAML.

from tests.scenarios.__main__ import main
from tests.scenarios.schema import (
    NIGHTLY_FAKE_MINUTE_BUDGET,
    ValidationProblem,
    backend_applies,
    load_reservoir,
)


def _scenario() -> dict[str, Any]:
    return {
        "id": "case-family",
        "title": "Test family",
        "goal": "A concrete goal that can be verified",
        "family": "core",
        "owner": "@owner",
        "status": "active",
        "floor": "nightly",
        "hard_invariants": "default",
    }


def _case() -> dict[str, Any]:
    return {
        "id": "first-case",
        "title": "One concrete path",
        "tier": "nightly",
        "status": "probation",
        "implementation": "documented",
        "differs_by": "state",
        "platforms": ["linux"],
        "backends": ["any"],
        "budget": {"calls": 2, "minutes": 2},
        "setup": {"profile": "fake"},
        "steps": [{"request": "Synthetic request"}],
        "predicates": [{"ledger": {"kind": "decision", "count": ">=1"}}],
        "fixtures": ["fixtures/data.json"],
    }


class ReservoirTests(unittest.TestCase):
    """All validation must finish without opening a socket or starting a model."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "tests" / "scenarios"
        self.scenario_path = self.root / "case-family" / "scenario.yaml"
        self.case_path = self.root / "case-family" / "cases" / "first-case" / "case.yaml"
        self._write(self.scenario_path, _scenario())
        self._write(self.case_path, _case())
        # `check` also validates the checked-in impact map against the reservoir (#2095).
        self._write(
            self.root / "impact.yaml",
            {"version": 1, "entries": [{"paths": ["src/*"], "scenarios": ["case-family"]}]},
        )
        # `check` also validates the checked-in coverage manifest (#2039).
        self._write(
            self.root / "coverage.yaml",
            {
                "version": 1,
                "capabilities": [
                    {
                        "id": "case-family-capability",
                        "title": "Family capability",
                        "description": "Synthetic coverage for reservoir schema tests",
                        "cadence": "weekly",
                        "proof_kind": ["fake"],
                        "rows": [{"platform": "linux", "backend": "fake"}],
                        "in_suite": ["tests/scenarios/test_schema.py"],
                    }
                ],
            },
        )
        fixture = self.case_path.parent / "fixtures" / "data.json"
        fixture.parent.mkdir(parents=True)
        fixture.write_text(json.dumps({"synthetic": True}), encoding="utf-8")

    def _write(self, path: Path, data: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    def _broken_scenario(self, **fields: Any) -> None:
        self._write(self.scenario_path, {**_scenario(), **fields})

    def _broken_case(self, **fields: Any) -> None:
        self._write(self.case_path, {**_case(), **fields})

    def test_valid_and_stable_identity(self) -> None:
        first = load_reservoir(self.root)[0][1][0][1]
        self._broken_case(title="Editorial title", status="active", implementation="documented")
        assert first == load_reservoir(self.root)[0][1][0][1]
        self._broken_case(steps=[{"request": "Another semantic request"}])
        assert first != load_reservoir(self.root)[0][1][0][1]

    def test_unknown_schema_key_rejected(self) -> None:
        self._broken_case(secret_bypass=True)
        with pytest.raises(ValidationProblem):
            load_reservoir(self.root)

    def test_duplicate_yaml_key_rejected(self) -> None:
        with self.case_path.open("a", encoding="utf-8") as stream:
            stream.write("\nid: overwritten\n")
        with pytest.raises(ValidationProblem, match="duplicate YAML key"):
            load_reservoir(self.root)

    def test_bad_ids_rejected(self) -> None:
        self._broken_scenario(id="Case-family")
        with pytest.raises(ValidationProblem):
            load_reservoir(self.root)

    def test_case_directory_mismatch_rejected(self) -> None:
        self._broken_case(id="other-case")
        with pytest.raises(ValidationProblem):
            load_reservoir(self.root)

    def test_missing_predicates_rejected(self) -> None:
        self._broken_case(predicates=[])
        with pytest.raises(ValidationProblem):
            load_reservoir(self.root)

    def test_unknown_step_and_predicate_rejected(self) -> None:
        self._broken_case(steps=[{"silently_ignore": "bad"}])
        with pytest.raises(ValidationProblem):
            load_reservoir(self.root)
        self._broken_case(predicates=[{"automatically_pass": {"value": True}}])
        with pytest.raises(ValidationProblem):
            load_reservoir(self.root)

    def test_import_must_reference_declared_fixture(self) -> None:
        self._broken_case(steps=[{"import": ["/etc/passwd"]}])
        with pytest.raises(ValidationProblem):
            load_reservoir(self.root)

    def test_missing_fixture_rejected(self) -> None:
        self._broken_case(fixtures=["fixtures/absent.json"])
        with pytest.raises(ValidationProblem):
            load_reservoir(self.root)

    def test_fixture_escape_rejected(self) -> None:
        self._broken_case(fixtures=["../../../../../etc/hosts"])
        with pytest.raises(ValidationProblem):
            load_reservoir(self.root)

    def test_invalid_tier_platform_and_backend_rejected(self) -> None:
        for override in (
            {"tier": "daily"},
            {"platforms": ["android"]},
            {"backends": ["gpt-secret"]},
        ):
            with self.subTest(override=override):
                self._broken_case(**override)
                with pytest.raises(ValidationProblem):
                    load_reservoir(self.root)

    def test_no_ambiguous_invariant_classification(self) -> None:
        self._broken_scenario(hard_invariants=["no_errors"])
        with pytest.raises(ValidationProblem):
            load_reservoir(self.root)

    def test_retirement_requires_reason_and_preserves_floor(self) -> None:
        self._broken_case(status="retired")
        with pytest.raises(ValidationProblem):
            load_reservoir(self.root)
        self._broken_case(status="retired", retired_reason="No longer in the product")
        with pytest.raises(ValidationProblem, match="floor"):
            load_reservoir(self.root)

    def test_nightly_budget_includes_retry_reserve(self) -> None:
        self._broken_case(budget={"calls": 151, "minutes": 23})
        with pytest.raises(ValidationProblem, match="nightly budget exceeded"):
            load_reservoir(self.root)

    def test_quarantine_needs_reason_and_finite_window(self) -> None:
        self._broken_case(status="quarantined")
        with pytest.raises(ValidationProblem):
            load_reservoir(self.root)

    def test_no_false_automation_without_entrypoint(self) -> None:
        self._broken_case(implementation="in-suite")
        with pytest.raises(ValidationProblem, match="entrypoint"):
            load_reservoir(self.root)

    def test_entrypoint_must_be_a_checked_in_python_function(self) -> None:
        module = self.root / "case-family" / "cases" / "first-case" / "run.py"
        module.write_text(
            "raise RuntimeError('must not be imported')\ndef run():\n    return None\n",
            encoding="utf-8",
        )
        valid = "tests/scenarios/case-family/cases/first-case/run.py::run"
        self._broken_case(implementation="automated", entrypoint=valid)
        assert load_reservoir(self.root)[0][1]
        for invalid in (
            "tests/scenarios/case-family/cases/missing.py::run",
            "../../../../etc/passwd::run",
            "tests/scenarios/case-family/cases/first-case/run.py",
            "tests/scenarios/case-family/cases/first-case/run.py::",
            "tests/scenarios/case-family/cases/first-case/run.py::run;bad",
            "tests/scenarios/case-family/cases/first-case/run.txt::run",
            "tests/scenarios/case-family/cases/first-case/run.py::misspelled",
        ):
            with self.subTest(invalid=invalid):
                self._broken_case(implementation="automated", entrypoint=invalid)
                with pytest.raises(ValidationProblem, match=r"entrypoint|checked-in"):
                    load_reservoir(self.root)
        module.write_text(
            "class Steps:\n    async def run(self):\n        pass\n", encoding="utf-8"
        )
        self._broken_case(
            implementation="in-suite", entrypoint=valid.replace("::run", "::Steps::run")
        )
        assert load_reservoir(self.root)[0][1]
        self._broken_case(implementation="in-suite", entrypoint=valid.replace("::run", "::Steps"))
        with pytest.raises(ValidationProblem, match="function"):
            load_reservoir(self.root)
        module.write_text("def broken(:\n", encoding="utf-8")
        self._broken_case(implementation="automated", entrypoint=valid)
        with pytest.raises(ValidationProblem, match="source"):
            load_reservoir(self.root)

    def test_duplicate_case_differs_only_by_id_rejected(self) -> None:
        second = self.root / "case-family" / "cases" / "second-case" / "case.yaml"
        self._write(second, {**_case(), "id": "second-case"})
        fixture = second.parent / "fixtures" / "data.json"
        fixture.parent.mkdir(parents=True)
        fixture.write_text(json.dumps({"synthetic": True}), encoding="utf-8")
        with pytest.raises(ValidationProblem, match="same semantic hash"):
            load_reservoir(self.root)
        self._write(second, {**_case(), "id": "second-case", "differs_by": "route"})
        with pytest.raises(ValidationProblem, match="same semantic hash"):
            load_reservoir(self.root)
        renamed = second.parent / "fixtures" / "renamed.json"
        renamed.write_text(fixture.read_text(encoding="utf-8"), encoding="utf-8")
        self._write(second, {**_case(), "id": "second-case", "fixtures": ["fixtures/renamed.json"]})
        with pytest.raises(ValidationProblem, match="same semantic hash"):
            load_reservoir(self.root)

        # A different route/wording/state is a distinct case; its public hash
        # still includes the stable case ID for evidence/record linkage.
        self._write(
            second,
            {**_case(), "id": "second-case", "steps": [{"request": "Another real request"}]},
        )
        cases = load_reservoir(self.root)[0][1]
        assert len(cases) == 2
        assert cases[0][1] != cases[1][1]

    def test_malformed_step_or_predicate_is_validation_error(self) -> None:
        invalid_inputs: tuple[dict[str, Any], ...] = (
            {"steps": [None]},
            {"steps": ["request"]},
            {"steps": [{}]},
            {"predicates": [42]},
            {"predicates": [{"ledger": None}]},
        )
        for override in invalid_inputs:
            with self.subTest(override=override):
                self._broken_case(**override)
                with pytest.raises(ValidationProblem):
                    load_reservoir(self.root)

    def test_catalogue_families_accepted(self) -> None:
        for family in ("desktop", "contract", "runtime", "data", "trace"):
            with self.subTest(family=family):
                self._broken_scenario(family=family)
                assert load_reservoir(self.root)
        self._broken_scenario(family="data + install")
        with pytest.raises(ValidationProblem, match="family"):
            load_reservoir(self.root)

    def test_fake_backend_label(self) -> None:
        self._broken_case(backends=["fake"])
        assert load_reservoir(self.root)
        self._broken_case(backends=["fake", "openai-compat"])
        assert load_reservoir(self.root)
        for invalid in (["any", "fake"], ["fake", "fake"]):
            with self.subTest(backends=invalid):
                self._broken_case(backends=invalid)
                with pytest.raises(ValidationProblem, match="backends"):
                    load_reservoir(self.root)

    def test_any_never_selects_fake(self) -> None:
        assert backend_applies(["any"], "openai-compat")
        assert backend_applies(["any"], "claude-code")
        assert not backend_applies(["any"], "fake")
        assert backend_applies(["fake"], "fake")
        assert backend_applies(["fake", "openai-compat"], "fake")
        assert not backend_applies(["fake"], "openai-compat")

    def test_fake_only_cases_leave_the_live_budget(self) -> None:
        # A fake-only case is not in the live sum; the fake cap is 120 since #2045 (was 45),
        # so three nightly fake cases at the 45-minute per-case bound exceed it (224 doubled).
        self._broken_case(backends=["fake"], budget={"calls": 151, "minutes": 22})
        assert load_reservoir(self.root)
        extras = []
        for index in (2, 3):
            extra = self.root / "case-family" / "cases" / f"nightly-fake-{index}" / "case.yaml"
            extras.append(extra)
            self._write(
                extra,
                {
                    **_case(),
                    "id": f"nightly-fake-{index}",
                    "backends": ["fake"],
                    "budget": {"calls": 1, "minutes": 45},
                    "fixtures": [],
                    "steps": [{"request": f"Another synthetic request {index}"}],
                },
            )
        with pytest.raises(
            ValidationProblem,
            match=f"nightly fake budget exceeded: 224/{NIGHTLY_FAKE_MINUTE_BUDGET}",
        ):
            load_reservoir(self.root)
        for extra in extras:
            extra.unlink()
        # Weekly and biweekly fake cases are bounded by their own job timeouts, not summed.
        second = self.root / "case-family" / "cases" / "weekly-fake" / "case.yaml"
        self._write(
            second,
            {
                **_case(),
                "id": "weekly-fake",
                "tier": "weekly",
                "backends": ["fake"],
                "budget": {"calls": 1, "minutes": 45},
                "fixtures": [],
                "steps": [{"request": "Another synthetic request"}],
            },
        )
        self._broken_case(backends=["fake"], budget={"calls": 1, "minutes": 22})
        assert load_reservoir(self.root)
        second.unlink()
        # A case that also lists a live backend still counts against the live budget.
        self._broken_case(backends=["fake", "openai-compat"], budget={"calls": 151, "minutes": 2})
        with pytest.raises(ValidationProblem, match="nightly budget exceeded"):
            load_reservoir(self.root)

    def test_floor_needs_the_cadence_row(self) -> None:
        self._broken_case(backends=["fake"], tier="weekly")
        self._broken_scenario(floor="weekly", floor_reason="Weekly is enough for this family")
        assert load_reservoir(self.root)
        for override in (
            {"backends": ["fake"], "platforms": ["windows"]},
            {"backends": ["claude-code"]},
            {"backends": ["any"], "platforms": ["macos", "windows"]},
        ):
            with self.subTest(override=override):
                self._broken_case(**override)
                for floor in ("nightly", "weekly"):
                    self._broken_scenario(floor=floor, floor_reason="Cadence row check")
                    with pytest.raises(ValidationProblem, match="floor"):
                        load_reservoir(self.root)
                # Biweekly accepts any supported matrix row.
                self._broken_scenario(floor="biweekly", floor_reason="Cadence row check")
                assert load_reservoir(self.root)

    def test_unhashable_step_values_are_shape_errors(self) -> None:
        """A list or mapping where a name belongs is a shape error, not a ``TypeError``
        escaping ``load_reservoir`` (#1506 F2)."""
        for step in (
            {"restart": {"signal": ["kill"]}},
            {"restart": {"signal": {"name": "kill"}}},
            {"engine": {"set": ["restore"]}},
            {"engine": {"set": {"move": "restore"}}},
        ):
            with self.subTest(step=step):
                self._broken_case(steps=[{"request": "Synthetic request"}, step])
                with pytest.raises(ValidationProblem, match="must be one of"):
                    load_reservoir(self.root)

    def test_unknown_keys_of_mixed_types_are_shape_errors(self) -> None:
        """YAML keys can be numbers or null, so an unknown-key set can mix types: reporting it
        must not raise ``TypeError`` out of ``sorted`` (#1543 F1)."""
        for predicate in (
            {"order": {"before": {"ledger": {}}, "after": {"ledger": {}}, 1: "x", "window": "y"}},
            {"status": {"path": "a", "value": 1, 2: "x", "note": "y"}},
            {"artifact": {"pattern": "x", None: "y", 3: "z"}},
        ):
            with self.subTest(predicate=predicate):
                self._broken_case(predicates=[predicate])
                with pytest.raises(ValidationProblem, match="unknown keys"):
                    load_reservoir(self.root)

    def test_a_saved_state_predicate_is_a_closed_shape(self) -> None:
        """#1293: a `local` read names one allowlisted route and a dotted path into it."""
        self._broken_case(
            predicates=[{"local": {"route": "timezone", "path": "source", "value": "pinned"}}]
        )
        assert load_reservoir(self.root)
        for predicate in (
            {"local": {"route": "/_local/timezone", "path": "source", "value": "pinned"}},
            {"local": {"route": "timezone", "path": "source", "value": ["pinned"]}},
            {"local": {"route": "timezone", "path": "source"}},
            {"local": {"route": "status", "path": "source", "value": "pinned"}},
        ):
            with self.subTest(predicate=predicate):
                self._broken_case(predicates=[predicate])
                with pytest.raises(ValidationProblem):
                    load_reservoir(self.root)

    def test_a_manual_floor_is_not_met_by_an_automated_case(self) -> None:
        """§11.1 item 4: only a manual case meets a manual floor (#1506 F4)."""
        self._broken_scenario(floor="manual", floor_reason="Needs a real Windows desktop")
        with pytest.raises(ValidationProblem, match=r"\['first-case'\] cannot meet a manual floor"):
            load_reservoir(self.root)
        # A retired case leaves no coverage at all, and still names the floor.
        self._broken_case(status="retired", retired_reason="Superseded by a manual checklist")
        with pytest.raises(ValidationProblem, match="meets manual floor"):
            load_reservoir(self.root)

    def test_new_step_shapes(self) -> None:
        valid: tuple[dict[str, Any], ...] = (
            {"restart": True},
            {"restart": {"signal": "term"}},
            {"restart": {"signal": "kill"}},
            {"restart": {"advance": 600}},
            {"engine": {"set": "dead_url"}},
            {"engine": {"set": "restore"}},
            {"engine": {"set": "claude-code"}},
            {"wait": "settled"},
            {"wait": {"seconds": 30}},
            {"wait": {"until": {"status": {"path": "backup.last.ok", "value": True}}}},
            {"wait": {"until": {"ledger": {"kind": "decision"}}, "seconds": 120}},
            # The plans/time row (#2043): a controlled clock, owner pins, the release poll
            # and a mid-case assertion.
            {"clock": {"advance": 30}},
            {"clock": {"set": "2026-11-01T06:00:00+00:00"}},
            {"pin": {"proactivity": 0.0}},
            {"pin": {"proactivity": 1}},
            {"pin": {"zone": "America/New_York"}},
            {
                "pin": {
                    "interruptions": {
                        "quiet_hours": {"start": "22:00", "end": "07:00"},
                        "cap": 3,
                    }
                }
            },
            {"poll": True},
            {"assert": {"status": {"path": "timers.completed", "value": 1}}},
            {"assert": {"ledger": {"kind": "command", "count": "==0"}}},
        )
        for step in valid:
            with self.subTest(step=step):
                self._broken_case(steps=[{"request": "Synthetic request"}, step])
                assert load_reservoir(self.root)
        invalid: tuple[dict[str, Any], ...] = (
            {"restart": False},
            {"restart": {}},
            {"restart": "kill"},
            {"restart": {"signal": "hup"}},
            {"restart": {"signal": "term", "data_dir": "/tmp"}},
            {"restart": {"advance": 0}},
            {"restart": {"advance": 30, "signal": "kill"}},
            {"engine": "dead_url"},
            {"engine": {"set": "gpt-secret"}},
            {"engine": {"set": "restore", "url": "http://x"}},
            {"wait": "forever"},
            {"wait": {"seconds": 0}},
            {"wait": {"seconds": True}},
            {"wait": {"until": {}}},
            {"wait": {"until": {"automatically_pass": {"value": True}}}},
            {"wait": {"until": {"status": {"path": "a..b", "value": 1}}}},
            {"wait": {"until": {"ledger": {"kind": "decision"}}, "seconds": -1}},
            {"wait": {"until": {"ledger": {"kind": "decision"}}, "minutes": 1}},
            {"clock": {"advance": 0}},
            {"clock": {"set": "2026-11-01 06:00"}},
            {"clock": {"set": "2026-11-01T06:00:00"}},
            {"clock": {"advance": 30, "set": "2026-11-01T06:00:00+00:00"}},
            {"clock": {"advance": 30, "jump": 1}},
            {"pin": {}},
            {"pin": {"proactivity": 1.5}},
            {"pin": {"proactivity": True}},
            {"pin": {"zone": ""}},
            {"pin": {"interruptions": {}}},
            {"pin": {"interruptions": {"quiet_hours": {"start": "22:00"}}}},
            {"pin": {"interruptions": {"quiet_hours": {"start": "22:00", "end": "7:00"}}}},
            {"pin": {"interruptions": {"cap": -1}}},
            {"pin": {"proactivity": 0.0, "zone": "UTC"}},
            {"poll": False},
            {"assert": {}},
            {"assert": {"unknown_kind": {}}},
            {"assert": {"ledger": {"kind": "command"}, "status": {"path": "a", "value": 1}}},
        )
        for step in invalid:
            with self.subTest(step=step):
                self._broken_case(steps=[{"request": "Synthetic request"}, step])
                with pytest.raises(ValidationProblem):
                    load_reservoir(self.root)

    def test_answer_and_parallel_steps_are_closed_shapes(self) -> None:
        """#2040: an `answer` names the question and one closing; `parallel` holds only
        postable steps, so a schema-valid case never hides a step no runner can execute."""
        valid: tuple[dict[str, Any], ...] = (
            {"answer": {"match": "Saturday", "option": 1}},
            {"answer": {"match": "Saturday", "option": 0}},
            {"answer": {"match": "Saturday", "dismiss": True}},
            {"parallel": [{"request": "Do the thing."}]},
            {"parallel": [{"request": "one"}, {"request": "two"}]},
            {
                "parallel": [
                    {"event": {"app": "synthetic", "type": "synthetic.note", "payload": {}}},
                    {"answer": {"match": "Saturday", "dismiss": True}},
                ]
            },
        )
        for step in valid:
            with self.subTest(step=step):
                self._broken_case(steps=[{"request": "Synthetic request"}, step])
                assert load_reservoir(self.root)
        invalid: tuple[dict[str, Any], ...] = (
            {"answer": {"match": "Saturday"}},
            {"answer": {"match": "Saturday", "option": 1, "dismiss": True}},
            {"answer": {"match": "Saturday", "option": -1}},
            {"answer": {"match": "Saturday", "option": "first"}},
            {"answer": {"match": "Saturday", "option": True}},
            {"answer": {"match": "Saturday", "dismiss": False}},
            {"answer": {"match": "", "option": 0}},
            {"answer": {"match": 1, "option": 0}},
            {"answer": {"option": 0}},
            {"parallel": []},
            {"parallel": [{"restart": True}]},
            {"parallel": [{"gui": {"action": "click", "role": "button", "name": "x"}}]},
            {"parallel": [{"wait": "settled"}]},
            {"parallel": [{"parallel": [{"request": "x"}]}]},
            {"parallel": [{"request": "x", "event": {"app": "a"}}]},
            {"parallel": ["request"]},
        )
        for step in invalid:
            with self.subTest(step=step):
                self._broken_case(steps=[{"request": "Synthetic request"}, step])
                with pytest.raises(ValidationProblem):
                    load_reservoir(self.root)

    def test_new_predicate_shapes(self) -> None:
        valid: tuple[dict[str, Any], ...] = (
            {"status": {"path": "workers.refusals", "value": 0}},
            {"status": {"path": "backup.last.state", "value": "~^ok$"}},
            {"status": {"path": "engines.main.connected", "value": None}},
            {"artifact": {"pattern": "sk-[A-Za-z0-9]{20,}", "count": 0}},
            {"artifact": {"pattern": "Bearer ", "files": "logs/*.log", "count": "<=0"}},
            {"absent": {"artifact": {"pattern": "ya29\\."}}},
            {"absent": {"status": {"path": "workers.refusals", "value": None}}},
            {
                "order": {
                    "before": {"ledger": {"kind": "decision"}},
                    "after": {"feed": {"kind": "notice"}},
                }
            },
        )
        for predicate in valid:
            with self.subTest(predicate=predicate):
                self._broken_case(predicates=[predicate])
                assert load_reservoir(self.root)
        invalid: tuple[dict[str, Any], ...] = (
            {"status": {"path": "workers.refusals"}},
            {"status": {"path": "/_local/status", "value": 0}},
            {"status": {"path": "a", "value": [1, 2]}},
            {"status": {"path": "a", "value": "~("}},
            {"status": {"path": "a", "value": 0, "count": 1}},
            {"artifact": {"files": "logs/*.log"}},
            {"artifact": {"pattern": "("}},
            {"artifact": {"pattern": "x", "files": "../../etc/*"}},
            {"artifact": {"pattern": "x", "files": "/etc/passwd"}},
            {"artifact": {"pattern": "x", "count": "some"}},
            {"artifact": {"pattern": "x", "count": -1}},
            {"absent": {"status": {"path": "a"}}},
            {"order": {"before": {"artifact": {"pattern": "("}}, "after": {"ledger": {}}}},
        )
        for predicate in invalid:
            with self.subTest(predicate=predicate):
                self._broken_case(predicates=[predicate])
                with pytest.raises(ValidationProblem):
                    load_reservoir(self.root)

    def test_nested_predicate_kinds_are_closed(self) -> None:
        """A wrapper cannot smuggle in an unknown kind or an incomplete structure (#1506 F3)."""
        invalid: tuple[dict[str, Any], ...] = (
            {"absent": {"automatically_pass": {"value": True}}},
            {"absent": {"status": {"path": "a", "value": 1}, "artifact": {"pattern": "x"}}},
            {"absent": {}},
            {"absent": "ya29\\."},
            {"order": {"before": {"ledger": {"kind": "decision"}}}},
            {"order": {"after": {"ledger": {"kind": "decision"}}}},
            {"order": {"before": {"ledger": {}}, "after": {"ledger": {}}, "window": "1m"}},
            {"order": {"before": {}, "after": {"ledger": {}}}},
            {"order": {"before": {"ledger": {}}, "after": {"nope": {}}}},
            {"order": {"before": {"ledger": {}}, "after": ["ledger"]}},
            {
                "order": {
                    "before": {"ledger": {"kind": "decision", "count": "==2"}},
                    "after": {"ledger": {}},
                }
            },
        )
        for predicate in invalid:
            with self.subTest(predicate=predicate):
                self._broken_case(predicates=[predicate])
                with pytest.raises(ValidationProblem):
                    load_reservoir(self.root)
        # The same closure applies inside `wait.until`.
        self._broken_case(
            steps=[
                {"request": "Synthetic request"},
                {"wait": {"until": {"absent": {"automatically_pass": {"value": True}}}}},
            ]
        )
        with pytest.raises(ValidationProblem, match="predicate kind"):
            load_reservoir(self.root)

    def test_index_and_check_are_offline(self) -> None:
        assert main(["check", "--root", str(self.root)]) == 0
        assert main(["index", "--root", str(self.root)]) == 0


if __name__ == "__main__":
    unittest.main()
