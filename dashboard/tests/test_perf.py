import io
import json
from datetime import datetime, timezone
from pathlib import Path
import unittest
import zipfile

from gsb.config import Config
from gsb.github import GitHubError
from gsb.perf import collect, parse_artifact

ROOT = Path(__file__).resolve().parents[1]

REPORT = "soak-20261026T170500123456Z.json"


def perf_doc(status="STABLE", metrics=None):
    return {
        "status": status,
        "history_nights": 3,
        "scope": {"agent": "openai", "model": "DeepSeek-V4.1-Flash", "max_calls": 300, "agent_timeout": None},
        "metrics": metrics if metrics is not None else {
            "model_latency_p95_s": {"samples": 3, "baseline_median": 18.0, "current": 21.677, "limit": 23.4, "breached": False},
            "tokens_per_ask": {"samples": 3, "baseline_median": 5810.5, "current": 5675.85, "limit": 7844.175, "breached": False},
            "failed_ask_rate": {"samples": 3, "baseline_median": 0.0, "current": 0.0, "limit": 0.15, "breached": False},
        },
        "breaches": [],
    }


def soak_report():
    return {
        "passed": True,
        "run": {"started_at": "2026-10-26T17:05:00Z", "finished_at": "2026-10-26T17:40:00Z"},
        "metrics": {"asks": 12, "events": 500, "model_calls": 301, "tokens_per_ask": 5675.85,
                    "model_latency_p95_s": 21.677, "model_latency_samples": 300, "failed_ask_rate": 0.0,
                    "prompt": "PRIVATE PROMPT", "answer": "PRIVATE ANSWER", "log": "/tmp/private.log"},
    }


def archive(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as handle:
        for name, value in files.items():
            handle.writestr(name, value)
    return buffer.getvalue()


def artifact(ident, name, size=2048, expired=False):
    return {"id": ident, "name": name, "size_in_bytes": size, "expired": expired}


def run(ident, created, *, attempt=1, branch="main", event="schedule", name="Nightly"):
    return {"id": ident, "name": name, "event": event, "branch": branch, "attempt": attempt,
            "created_at": created, "url": f"https://github.com/acme/app/actions/runs/{ident}",
            "sha": "a" * 40, "conclusion": "success"}


class ParseArtifactTests(unittest.TestCase):
    @staticmethod
    def with_metrics(**metrics):
        report = soak_report()
        report["metrics"].update({"asks": 6, "input_tokens": 100, "output_tokens": 10})
        report["metrics"].update(metrics)
        return parse_artifact(archive({"soak-perf.json": json.dumps(perf_doc()),
                                      REPORT: json.dumps(report)}))

    def test_provider_cache_breakdown_is_derived_from_input_and_never_double_counts_write(self):
        parsed = self.with_metrics(cache_read_tokens=60, cache_write_tokens=15,
                                   cache_read_unreported=0, cache_write_unreported=0,
                                   cache_miss_tokens=999, cache_hit_ratio=0.999)
        observed = parsed["observed"]
        self.assertEqual(observed["cache_read_tokens"], 60)
        self.assertEqual(observed["cache_miss_tokens"], 40)
        self.assertEqual(observed["cache_hit_ratio"], 0.6)
        self.assertEqual(observed["cache_write_tokens"], 15)
        self.assertEqual(observed["input_tokens"] + observed["output_tokens"], 110)
        self.assertEqual(parsed["status"], "STABLE", "cache breakdown is not a fourth release gate")

    def test_the_1959_screenshot_aggregate_is_computed_from_its_counters(self):
        # #1959's acceptance: the card in the issue shows 20,096 cached input of 67,280 total
        # input over 16 asks (29.9%). Only the tallied integers are trusted; the ratio and the
        # miss count are re-derived here, so the figure cannot drift with a report's own labels.
        observed = self.with_metrics(asks=16, input_tokens=67280,
                                     cache_read_tokens=20096, cache_read_unreported=0)["observed"]
        self.assertEqual(observed["asks"], 16)
        self.assertEqual(observed["input_tokens"], 67280)
        self.assertEqual(observed["cache_read_tokens"], 20096)
        self.assertEqual(observed["cache_miss_tokens"], 47184)
        self.assertEqual(observed["cache_hit_ratio"], 0.2987)  # rendered as 29.9%

    def test_cache_unknown_partial_and_invalid_are_never_reported_as_misses(self):
        cases = [
            {},  # legacy report: no cache telemetry
            {"cache_read_tokens": 60},  # no coverage counter
            {"cache_read_tokens": 60, "cache_read_unreported": 2},  # partial provider usage
            {"cache_read_tokens": 101, "cache_read_unreported": 0},  # impossible read > input
            {"cache_read_tokens": -5, "cache_read_unreported": 0},
            {"cache_read_tokens": True, "cache_read_unreported": 0},
            {"cache_read_tokens": 0, "cache_read_unreported": "0"},
            {"cache_read_tokens": 0, "cache_read_unreported": 7},  # more missing than asks
        ]
        for values in cases:
            with self.subTest(values=values):
                observed = self.with_metrics(**values)["observed"]
                self.assertNotIn("cache_miss_tokens", observed)
                self.assertNotIn("cache_hit_ratio", observed)

    def test_reported_zero_hits_are_zero_not_unknown(self):
        observed = self.with_metrics(cache_read_tokens=0, cache_read_unreported=0)["observed"]
        self.assertEqual(observed["cache_miss_tokens"], 100)
        self.assertEqual(observed["cache_hit_ratio"], 0.0)

    def test_cache_without_any_input_tokens_has_no_ratio(self):
        observed = self.with_metrics(input_tokens=0, cache_read_tokens=0, cache_read_unreported=0)["observed"]
        self.assertNotIn("cache_hit_ratio", observed)

    def test_assessment_and_measurements(self):
        parsed = parse_artifact(archive({"soak-perf.json": json.dumps(perf_doc()), REPORT: json.dumps(soak_report())}))
        self.assertEqual(parsed["status"], "STABLE")
        self.assertEqual(parsed["scope"]["model"], "DeepSeek-V4.1-Flash")
        self.assertNotIn("agent_timeout", parsed["scope"])
        self.assertEqual(parsed["metrics"]["model_latency_p95_s"]["current"], 21.677)
        self.assertEqual(parsed["observed"]["model_latency_p95_s"], 21.677)
        self.assertEqual(parsed["observed"]["asks"], 12)
        self.assertIs(parsed["report_passed"], True)
        self.assertEqual(parsed["started_at"], "2026-10-26T17:05:00Z")

    def test_prompts_answers_and_logs_never_leave_the_artifact(self):
        parsed = parse_artifact(archive({"soak-perf.json": json.dumps(perf_doc()), REPORT: json.dumps(soak_report())}))
        self.assertNotIn("PRIVATE", json.dumps(parsed))
        self.assertNotIn("/tmp/private.log", json.dumps(parsed))

    def test_legacy_stable_without_a_p95_baseline_is_incomplete(self):
        metrics = perf_doc()["metrics"]
        metrics["model_latency_p95_s"] = {"samples": 0, "status": "INCOMPLETE"}
        parsed = parse_artifact(archive({"soak-perf.json": json.dumps(perf_doc(metrics=metrics)),
                                        REPORT: json.dumps(soak_report())}))
        self.assertEqual(parsed["status"], "INCOMPLETE")
        self.assertEqual(parsed["metrics"]["model_latency_p95_s"]["status"], "INCOMPLETE")
        self.assertEqual(parsed["observed"]["model_latency_p95_s"], 21.677)

    def test_numbers_without_three_prior_nights_are_not_a_baseline(self):
        metrics = perf_doc()["metrics"]
        metrics["model_latency_p95_s"]["samples"] = 1
        parsed = parse_artifact(archive({"soak-perf.json": json.dumps(perf_doc(metrics=metrics))}))
        self.assertEqual(parsed["status"], "INCOMPLETE")
        self.assertEqual(parsed["metrics"]["model_latency_p95_s"]["status"], "INCOMPLETE")

    def test_a_breach_is_a_regression_whatever_the_label_says(self):
        metrics = perf_doc()["metrics"]
        metrics["tokens_per_ask"]["current"] = 9000.0
        metrics["tokens_per_ask"]["breached"] = True
        parsed = parse_artifact(archive({"soak-perf.json": json.dumps(perf_doc(metrics=metrics))}))
        self.assertEqual(parsed["status"], "REGRESSION")
        self.assertEqual(parsed["breaches"], ["tokens_per_ask"])

    def test_a_label_cannot_make_unknown_evidence_green(self):
        parsed = parse_artifact(archive({"soak-perf.json": json.dumps(perf_doc(status="REGRESSION"))}))
        self.assertEqual(parsed["status"], "INCOMPLETE")
        parsed = parse_artifact(archive({"soak-perf.json": json.dumps(perf_doc(status="PASS"))}))
        self.assertEqual(parsed["status"], "INCOMPLETE")

    def test_unusable_numbers_degrade_instead_of_printing(self):
        parsed = parse_artifact(archive({"soak-perf.json": json.dumps(perf_doc(metrics={
            "model_latency_p95_s": {"samples": "3", "baseline_median": "18", "current": None, "limit": 23.4},
            "tokens_per_ask": {"samples": 3, "baseline_median": 100, "current": 90, "limit": 130},
            "failed_ask_rate": {"samples": 3, "baseline_median": 0.1, "current": 42, "limit": 0.2},
        }))}))
        self.assertEqual(parsed["status"], "INCOMPLETE")
        for name in ("model_latency_p95_s", "failed_ask_rate"):
            self.assertEqual(parsed["metrics"][name]["status"], "INCOMPLETE")
            self.assertNotIn("current", parsed["metrics"][name])

    def test_a_non_object_metrics_section_degrades_to_incomplete(self):
        """A shape-drifted artifact costs its measurements, not the whole perf tab (#1738 F5)."""
        parsed = parse_artifact(archive({"soak-perf.json": json.dumps(
            {**perf_doc(), "metrics": [1, 2]})}))
        self.assertEqual(parsed["status"], "INCOMPLETE")
        self.assertEqual(parsed["breaches"], [])
        self.assertTrue(all(row["status"] == "INCOMPLETE" for row in parsed["metrics"].values()))

    def test_missing_or_broken_artifacts_are_errors(self):
        for blob in (b"not a zip", archive({"soak-report.json": "{}"}),
                     archive({"soak-perf.json": "{"}), archive({"soak-perf.json": "[1, 2]"})):
            with self.assertRaises(ValueError):
                parse_artifact(blob)


class CollectTests(unittest.TestCase):
    def setUp(self):
        self.cfg = Config(repo="acme/app")
        self.blob = archive({"soak-perf.json": json.dumps(perf_doc()), REPORT: json.dumps(soak_report())})

    def collect(self, runs, artifacts=None, blobs=None, issues=None):
        artifacts, blobs = artifacts or {}, blobs or {1: self.blob}

        class GH:
            def __init__(self):
                self.downloads = []

            def paginate(self, path, params=None, *, max_pages=5, key=None):
                ident = int(path.split("/actions/runs/")[1].split("/")[0])
                return artifacts.get(ident, [])

            def download_artifact(self, repo, ident, *, max_bytes):
                self.downloads.append(ident)
                if ident not in blobs:
                    raise GitHubError("artifact gone", kind="not_found")
                return blobs[ident]

        gh = GH()
        out = collect(gh, self.cfg, runs, {}, "main", datetime(2026, 10, 27, tzinfo=timezone.utc), issues=issues)
        out["downloads"] = gh.downloads
        return out

    def test_latest_attempt_of_the_default_branch_is_read(self):
        runs = [run(1, "2026-10-26T17:00:00Z", attempt=1), run(1, "2026-10-26T17:00:00Z", attempt=2),
                run(2, "2026-10-25T17:00:00Z"), run(3, "2026-10-24T17:00:00Z", branch="feat/x")]
        out = self.collect(runs, {
            1: [artifact(10, "soak-1-1"), artifact(11, "soak-1-2")],
            2: [],
            3: [artifact(12, "soak-3-1")],
        }, blobs={11: self.blob})
        self.assertEqual(out["downloads"], [11])
        self.assertEqual(out["state"], "STABLE")
        self.assertEqual(out["window"], {"nights": 2, "assessed": 1,
                                         "first": "2026-10-25T17:00:00Z", "last": "2026-10-26T17:00:00Z"})
        self.assertEqual([night["status"] for night in out["nights"]], ["STABLE", "MISSING"])
        self.assertEqual(out["latest"]["attempt"], 2)
        self.assertTrue(out["latest_is_current"])
        self.assertTrue(any("1 次没有性能评估产物" in note for note in out["notes"]))

    def test_the_exact_attempt_wins_over_a_newer_number(self):
        out = self.collect([run(1, "2026-10-26T17:00:00Z", attempt=2)],
                           {1: [artifact(11, "soak-1-2"), artifact(10, "soak-1-1")]}, blobs={11: self.blob})
        self.assertEqual(out["downloads"], [11])

    def test_a_rerun_without_its_own_artifact_reads_unknown(self):
        # Attempt 2 died before uploading; attempt 1's artifact must not stand in for it.
        out = self.collect([run(1, "2026-10-26T17:00:00Z", attempt=2)],
                           {1: [artifact(10, "soak-1-1")]}, blobs={10: self.blob})
        self.assertEqual(out["downloads"], [])
        self.assertEqual(out["state"], "MISSING")
        self.assertIsNone(out["latest"])
        self.assertFalse(out["latest_is_current"])
        self.assertEqual(out["nights"][0]["reason"], "artifact_missing")

    def test_latest_night_without_evidence_never_inherits_older_stable_verdict(self):
        out = self.collect([run(2, "2026-10-27T17:00:00Z"),
                            run(1, "2026-10-26T17:00:00Z")],
                           {1: [artifact(10, "soak-1-1")], 2: []},
                           blobs={10: self.blob})
        self.assertEqual(out["state"], "MISSING")
        self.assertFalse(out["latest_is_current"])
        self.assertEqual(out["latest"]["run_id"], 1)
        self.assertEqual(out["nights"][0]["run_id"], 2)
        self.assertEqual(out["nights"][0]["reason"], "artifact_missing")
        self.assertEqual(out["nights"][1]["status"], "STABLE")
        self.assertIsNone(out["nights"][1]["reason"])

    def test_run_order_not_soak_start_time_decides_the_current_assessment(self):
        # A queued older night can start its soak after a newer run finished; the newer
        # run must still be the current assessment (review #1738 F2).
        late = archive({"soak-perf.json": json.dumps(perf_doc()),
                        REPORT: json.dumps({**soak_report(), "run": {
                            "started_at": "2026-10-28T01:00:00Z",
                            "finished_at": "2026-10-28T01:40:00Z"}})})
        out = self.collect([run(2, "2026-10-27T17:00:00Z"), run(1, "2026-10-26T17:00:00Z")],
                           {1: [artifact(10, "soak-1-1")], 2: [artifact(20, "soak-2-1")]},
                           blobs={10: late, 20: self.blob})
        self.assertEqual(out["latest"]["run_id"], 2)
        self.assertTrue(out["latest_is_current"])
        self.assertEqual([record["run_id"] for record in out["records"]], [2, 1])

    def test_two_runs_created_in_the_same_second_pick_the_same_newest_night(self):
        # GitHub timestamps are second-resolution: ties must break by run id in both
        # `nights` and `records`, or the newest night looks unassessed (#1738 F6).
        out = self.collect([run(1, "2026-10-27T17:00:00Z"), run(2, "2026-10-27T17:00:00Z")],
                           {1: [artifact(10, "soak-1-1")], 2: [artifact(20, "soak-2-1")]},
                           blobs={10: self.blob, 20: self.blob})
        self.assertEqual(out["nights"][0]["run_id"], 2)
        self.assertEqual(out["latest"]["run_id"], 2)
        self.assertTrue(out["latest_is_current"])

    def test_a_corrupt_member_only_costs_its_own_night(self):
        corrupt = self.blob.replace(b'"STABLE"', b'"STABLX"')  # CRC mismatch inside the member
        out = self.collect([run(1, "2026-10-26T17:00:00Z"), run(2, "2026-10-25T17:00:00Z")],
                           {1: [artifact(10, "soak-1-1")], 2: [artifact(20, "soak-2-1")]},
                           blobs={10: corrupt, 20: self.blob})
        self.assertEqual(out["downloads"], [10, 20])
        self.assertTrue(any("1 的性能产物不可读" in note for note in out["notes"]))
        self.assertEqual(out["state"], "MISSING")
        self.assertEqual(out["window"]["assessed"], 1)
        self.assertEqual(out["nights"][0]["reason"], "artifact_unreadable")

    def test_expired_or_oversized_artifacts_are_not_downloaded(self):
        out = self.collect([run(1, "2026-10-26T17:00:00Z"), run(2, "2026-10-25T17:00:00Z")], {
            1: [artifact(10, "soak-1-1", expired=True)],
            2: [artifact(20, "soak-2-1", size=64 * 1024 * 1024)],
        })
        self.assertEqual(out["downloads"], [])
        self.assertEqual(out["state"], "MISSING")
        self.assertEqual([night["reason"] for night in out["nights"]],
                         ["artifact_expired", "artifact_oversized"])
        self.assertTrue(any("已过期" in note for note in out["notes"]))
        self.assertTrue(any("超过" in note for note in out["notes"]))

    def test_a_pre_watchdog_artifact_is_skipped_without_noise(self):
        legacy = archive({REPORT: json.dumps(soak_report())})
        out = self.collect([run(1, "2026-10-26T17:00:00Z")], {1: [artifact(10, "soak-1-1")]}, blobs={10: legacy})
        self.assertEqual(out["state"], "MISSING")
        self.assertEqual(out["nights"][0]["reason"], "pre_watchdog")
        self.assertFalse(any("不可读" in note for note in out["notes"]))

    def test_a_broken_artifact_is_reported(self):
        out = self.collect([run(1, "2026-10-26T17:00:00Z")], {1: [artifact(10, "soak-1-1")]}, blobs={10: b"not a zip"})
        self.assertTrue(any("不可读" in note for note in out["notes"]))

    def test_a_failed_download_is_unknown_not_green(self):
        out = self.collect([run(1, "2026-10-26T17:00:00Z")], {1: [artifact(10, "soak-1-1")]}, blobs={})
        self.assertEqual(out["state"], "MISSING")
        self.assertIsNone(out["latest"])
        self.assertTrue(any("不可读" in note for note in out["notes"]))

    def test_no_nightly_at_all_is_unknown(self):
        out = self.collect([])
        self.assertEqual(out["state"], "MISSING")
        self.assertEqual(out["window"]["nights"], 0)
        self.assertTrue(any("没有 Nightly" in note for note in out["notes"]))

    def test_performance_alerts_come_from_issue_titles(self):
        issues = {"items": [
            {"number": 7, "title": "Nightly model performance regression (DeepSeek, abc)", "state": "open",
             "url": "https://github.com/acme/app/issues/7", "updated_at": "2026-10-26T18:00:00Z"},
            {"number": 8, "title": "Unrelated issue", "state": "open", "updated_at": "2026-10-27T18:00:00Z"},
        ], "closed_recent": [
            {"number": 5, "title": "Nightly model performance regression (DeepSeek, old)", "state": "closed",
             "url": "https://github.com/acme/app/issues/5", "updated_at": "2026-10-20T18:00:00Z"},
        ]}
        out = self.collect([], issues=issues)
        self.assertEqual([alert["number"] for alert in out["alerts"]], [7, 5])
        self.assertNotIn(8, [alert["number"] for alert in out["alerts"]])


class FrontendWiringTests(unittest.TestCase):
    """The panel is useless if the tab is not wired; the page has no build step to catch it."""

    def test_index_has_the_performance_tab_and_section(self):
        html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-tab="perf"', html)
        self.assertIn('id="tab-perf"', html)

    def test_the_tab_is_rendered_and_has_a_skeleton(self):
        script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("safe('perf', () => renderPerf(snap.sections.perf))", script)
        self.assertIn("'tests', 'perf', 'coverage'", script)

    def test_cache_split_is_only_a_card_detail_and_unknown_is_distinct_from_zero(self):
        script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("perfCacheBreakdown(records[0])", script)
        self.assertIn("o.cache_read_unreported > 0 ? 'partial' : 'missing'", script)
        self.assertIn("不视为 0% 命中", script)
        self.assertIn("['缓存写入（输入子集）', written]", script)
        # #1828: a provider that reports no write leaves that count unknown for those asks, so
        # neither "0 token" nor a sum over the reporting asks alone may stand in for a measurement
        # of every ask. The recorded night 40741085397 carries cache_write_tokens=0 with
        # cache_write_unreported=16 over 16 asks, so the row must read 未采集.
        self.assertIn(
            "const writeMeasured = asks > 0 && o.cache_write_tokens != null\n"
            "      && writeUnreported != null && writeUnreported < asks;",
            script,
        )
        self.assertIn("`未采集${writeUnreported > 0 ? `（${n(writeUnreported)} 次未上报）` : ''}`", script)
        self.assertIn("token（部分上报：${n(writeUnreported)} 次未上报）", script)
        self.assertIn("key: 'cache_hit_ratio'", script)
        from gsb.perf import METRICS
        self.assertEqual(METRICS, ("model_latency_p95_s", "tokens_per_ask", "failed_ask_rate"))

    def test_dashboard_has_freshness_scope_and_missing_reason_guardrails(self):
        script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("currentNight?.status || 'MISSING'", script)
        self.assertIn("currentNight.run_id === latest.run_id", script)
        self.assertIn("perfScopeKey(rec.scope) === perfScopeKey(scope)", script)
        self.assertIn("perfReason(night)", script)
        self.assertIn("Token 是调用量代理", script)

    def test_overview_counts_the_unassessed_nights_and_keeps_history_visible(self):
        """`state` is the newest attempt's status, so the overview must say which nights are missing.

        #1738 review F1: the alert used the whole window as "no artifact", and the last assessed
        night's breach disappeared from the attention list.
        """
        script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("perfGaps", script)
        self.assertIn("次没有性能评估产物（最新一次也没有）", script)
        self.assertIn("属于历史观测", script)
        self.assertIn("历史观测 · ", script)
        self.assertIn("MISSING: ['无评估'", script)

    def test_baseline_progress_needs_a_comparable_metric_not_only_three_nights(self):
        """Three nights with an INCOMPLETE row must not read as a satisfied baseline.

        #1738 review F3: `ready` came from `samples` alone, so '已满足夜数' could sit next to
        the '基线不全' badge for the same metric.
        """
        script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("satisfied = nightsMet && row.status === 'OK'", script)
        self.assertIn("夜数已够，但本指标仍不可比", script)

    def test_trend_labels_use_the_same_time_key_as_its_order(self):
        """Records are ordered by the run, so the spark and table must label with it too.

        #1738 review F4: after the F2 fix the points followed `created_at` while the
        tick labels and tooltips still read `started_at`, so the axis could run backwards.
        """
        script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("shortDate(row.rec.created_at || row.rec.started_at)", script)
        self.assertIn("shortDate(r.created_at || r.started_at)", script)


if __name__ == "__main__":
    unittest.main()
