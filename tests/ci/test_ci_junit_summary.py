"""Advisory JUnit count output stays bounded and cannot fabricate a pass."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import ci_junit_summary


class JunitSummaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / "pytest.xml"
        self.output = self.root / "out"

    def run_summary(self) -> int:
        with patch.dict(
            os.environ,
            {
                "PYTEST_JUNIT_XML": str(self.path),
                "GITHUB_OUTPUT": str(self.output),
            },
        ):
            return ci_junit_summary.main()

    def test_valid_counts_and_no_case_details(self) -> None:
        self.path.write_text(
            '<testsuite><testcase name="secret_case"/>'
            '<testcase name="bad"><failure/></testcase>'
            '<testcase name="skip"><skipped/></testcase></testsuite>',
            encoding="utf-8",
        )
        result = ci_junit_summary.summary(self.path)
        assert result == dict(tests=3, passed=1, failed=1, skipped=1, flaky=0)
        assert self.run_summary() == 0
        content = self.output.read_text(encoding="utf-8")
        assert "secret_case" not in content
        assert json.loads(content.removeprefix("json=")) == result

    def test_missing_malformed_and_empty_reports(self) -> None:
        assert ci_junit_summary.summary(self.path) is None
        assert self.run_summary() == 0
        assert not self.output.exists()
        self.path.write_text("<testsuite", encoding="utf-8")
        assert ci_junit_summary.summary(self.path) is None
        assert self.run_summary() == 0
        assert not self.output.exists()
        self.path.write_text('<testsuite tests="0"/>', encoding="utf-8")
        assert ci_junit_summary.summary(self.path) == dict(
            tests=0, passed=0, failed=0, skipped=0, flaky=0
        )

    def test_output_write_failure_does_not_change_test_gate(self) -> None:
        self.path.write_text('<testsuite><testcase name="good"/></testsuite>', encoding="utf-8")
        with patch.dict(
            os.environ,
            {
                "PYTEST_JUNIT_XML": str(self.path),
                "GITHUB_OUTPUT": str(self.root / "missing" / "out"),
            },
        ):
            assert ci_junit_summary.main() == 0


if __name__ == "__main__":
    unittest.main()
