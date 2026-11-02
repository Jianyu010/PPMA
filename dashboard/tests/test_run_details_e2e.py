"""Exact-run proof artifacts survive selective GitHub Actions retries (#1293)."""

import unittest

from gsb.config import Config
from gsb.ppma_e2e import GUI_PROOF_STEPS
from gsb.project import run_details


SHA = "a" * 40


class SelectiveRerunProofTests(unittest.TestCase):
    def test_collector_retains_bound_proof_but_not_earlier_generic_test_results(self):
        row = {"id": 580, "sha": SHA, "attempt": 2,
               "url": "https://github.com/o/r/actions/runs/580",
               "started_at": "2026-11-02T01:03:00Z"}
        evidence = [
            {"id": 1, "name": f"gui-report-{SHA}-1-580", "size_in_bytes": 4096,
             "created_at": "2026-11-02T00:10:00Z"},
            {"id": 2, "name": "live-app-e2e-580-1", "size_in_bytes": 512,
             "created_at": "2026-11-02T00:06:16Z"},
            {"id": 3, "name": "live-580-1", "size_in_bytes": 512,
             "created_at": "2026-11-02T00:19:00Z"},
        ]
        for artifact in evidence:
            artifact["workflow_run"] = {"id": 580, "head_sha": SHA}

        class Source:
            def paginate(self, path, **kwargs):
                if path.endswith("/jobs"):
                    return [{"name": "GUI controls (fake, report-only) / report",
                             "status": "completed", "conclusion": "success",
                             "started_at": "2026-11-02T00:06:20Z",
                             "completed_at": "2026-11-02T00:10:05Z",
                             "steps": [{"name": name, "conclusion": "success"}
                                       for name in GUI_PROOF_STEPS]}]
                return evidence

        run_details(Source(), Config(repo="o/r"), row)
        self.assertEqual({artifact["name"] for artifact in row["artifacts"]},
                         {f"gui-report-{SHA}-1-580", "live-app-e2e-580-1"})
        self.assertEqual(row["jobs"][0]["started_at"], "2026-11-02T00:06:20Z")


if __name__ == "__main__":
    unittest.main()
