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
from tests.scenarios.schema import ValidationProblem, load_reservoir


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

    def test_index_and_check_are_offline(self) -> None:
        assert main(["check", "--root", str(self.root)]) == 0
        assert main(["index", "--root", str(self.root)]) == 0


if __name__ == "__main__":
    unittest.main()
