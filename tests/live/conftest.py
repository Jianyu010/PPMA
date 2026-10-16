"""Write sanitized failure evidence without uploading provider replies or pytest locals."""

import json
from pathlib import Path

import pytest

from scripts.quality_evidence import source_identity


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    """Unavailable, assertion failures and setup failures remain explicit failed receipts."""
    if report.nodeid.startswith("tests/live/") and report.failed:
        out = Path(".data/ci/live-e2e.json")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(
                {
                    **source_identity(),
                    "passed": False,
                    "phase": report.when,
                    "failure": "Live acceptance failed; inspect the protected runner output",
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
