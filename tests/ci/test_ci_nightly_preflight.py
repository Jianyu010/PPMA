"""The nightly's cheap-first stage chain: receipts, verdicts and the workflow wiring (#2096)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from scripts.ci_nightly_stage import STAGE, UPSTREAM, main, receipt, summary

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "nightly.yml"
STARTED = datetime(2026, 10, 30, 2, 0, tzinfo=UTC)


def needs(*, check: str = "success", missions: str = "success") -> dict[str, Any]:
    return {"check": {"result": check}, "missions-fake": {"result": missions}}


def test_a_green_preflight_is_pass_and_spends_no_model_call() -> None:
    document = receipt(needs(), started_at=STARTED)
    assert document["stage"] == STAGE
    assert document["state"] == "PASS"
    assert document["spent_calls"] == 0
    assert document["skipped_reason"] == ""
    assert document["results"] == {"check": "success", "missions-fake": "success"}
    assert len(document["artifact_digest"]) == 64
    assert document["started_at"] == "2026-10-30T02:00:00+00:00"


def test_a_failed_check_stops_the_chain_and_names_it() -> None:
    document = receipt(needs(check="failure"), started_at=STARTED)
    assert document["state"] == "BLOCKED"
    assert document["skipped_reason"] == "check failure"


def test_a_stage_that_never_ran_is_not_proven() -> None:
    document = receipt({"check": {"result": "success"}}, started_at=STARTED)
    assert document["state"] == "BLOCKED"
    assert document["results"]["missions-fake"] == "missing"
    assert document["skipped_reason"] == "missions-fake missing"


def test_a_duplicate_night_is_blocked_not_green() -> None:
    document = receipt(
        {"check": {"result": "skipped"}, "missions-fake": {"result": "skipped"}},
        started_at=STARTED,
    )
    assert document["state"] == "BLOCKED"
    assert "check skipped" in document["skipped_reason"]


def test_the_digest_changes_with_the_results() -> None:
    assert (
        receipt(needs(), started_at=STARTED)["artifact_digest"]
        != receipt(needs(missions="failure"), started_at=STARTED)["artifact_digest"]
    )


def test_the_summary_shows_the_chain_and_the_cost() -> None:
    text = summary(receipt(needs(check="failure"), started_at=STARTED))
    assert "preflight: BLOCKED" in text
    assert "| check | failure | 0 |" in text
    assert "Stopped before the live stages: check failure." in text


def test_the_command_writes_the_receipt_and_fails_a_blocked_stage(tmp_path: Path) -> None:
    out = tmp_path / "preflight-stage.json"
    assert main(["--needs", json.dumps(needs()), "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["state"] == "PASS"
    assert main(["--needs", json.dumps(needs(check="failure")), "--out", str(out)]) == 1
    assert json.loads(out.read_text(encoding="utf-8"))["state"] == "BLOCKED"


def _jobs() -> dict[str, Any]:
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    jobs: dict[str, Any] = loaded["jobs"]
    return jobs


def test_preflight_runs_the_deterministic_stages_first() -> None:
    preflight = _jobs()["preflight"]
    assert preflight["needs"] == ["night", "check", "missions-fake"]
    assert set(UPSTREAM) <= set(preflight["needs"])
    assert "always()" in preflight["if"] or "!cancelled()" in preflight["if"]
    assert preflight["runs-on"] == ["self-hosted", "ppma-gate"]
    # It fetches and runs `github.sha`'s script, so it is main-only like its siblings (#2096 F4).
    assert "github.ref == 'refs/heads/main'" in preflight["if"]
    assert "ci_nightly_stage.py" in preflight["steps"][0]["run"]
    record = preflight["steps"][1]
    assert record["id"] == "stage"
    assert "--needs" in record["run"]
    assert "--out" in record["run"]
    assert "preflight-stage.json" in record["run"]
    upload = preflight["steps"][-1]
    assert upload["if"] == "${{ always() }}"
    assert "preflight-stage.json" in upload["with"]["path"]
    assert "summary.md" in upload["with"]["path"]
    # The job gates soak, live and tag: an upload failure is not a stage failure (#2096 review F2).
    assert upload["continue-on-error"] is True
    assert upload["with"]["if-no-files-found"] == "warn"


def test_the_live_stages_require_the_preflight() -> None:
    jobs = _jobs()
    for job in ("soak", "live"):
        assert "preflight" in jobs[job]["needs"], job
        assert "needs.preflight.result == 'success'" in jobs[job]["if"], job
    assert "night" in jobs["soak"]["needs"]
    assert "caps" in jobs["soak"]["needs"]
    # A failed soak stops the chain: `!= 'skipped'` let live run after a `failure` (#2096 F1).
    assert "needs.soak.result == 'success'" in jobs["live"]["if"]
    assert "needs.soak.result != 'skipped'" not in jobs["live"]["if"]


def test_the_report_and_the_tag_see_the_stage() -> None:
    jobs = _jobs()
    for job in ("report", "tag"):
        assert "preflight" in jobs[job]["needs"], job
    # A skipped or failed preflight is a non-success `needs` entry, which decide() already
    # refuses to tag on; and the report carries the stage chain as its own summary.
    carries = [
        step for step in jobs["report"]["steps"] if "PREFLIGHT_SUMMARY" in (step.get("env") or {})
    ]
    assert carries, "the report step does not carry the stage summary"
    assert carries[0]["env"]["PREFLIGHT_SUMMARY"] == "${{ needs.preflight.outputs.summary }}"
    assert "$summaries/preflight/summary.md" in carries[0]["run"]


def test_a_seeded_preflight_failure_blocks_and_says_it_was_seeded() -> None:
    """The acceptance probe (#2096): a real run link, and a receipt that names itself seeded."""
    document = receipt(needs(), started_at=STARTED, seeded="preflight")
    assert document["state"] == "BLOCKED"
    assert document["seeded"] == "preflight"
    assert document["spent_calls"] == 0
    assert document["skipped_reason"] == "seeded failure (preflight, acceptance probe)"
    assert document["results"] == {"check": "success", "missions-fake": "success"}
    assert document["artifact_digest"] != receipt(needs(), started_at=STARTED)["artifact_digest"]


def test_a_seeded_failure_keeps_the_real_upstream_reason() -> None:
    document = receipt(needs(check="failure"), started_at=STARTED, seeded="preflight")
    assert document["state"] == "BLOCKED"
    assert document["skipped_reason"] == (
        "seeded failure (preflight, acceptance probe); check failure"
    )


def test_the_command_can_seed_its_own_failure(tmp_path: Path) -> None:
    out = tmp_path / "preflight-stage.json"
    assert main(["--needs", json.dumps(needs()), "--out", str(out)]) == 0
    assert main(["--needs", json.dumps(needs()), "--out", str(out), "--seed-failure"]) == 1
    written = json.loads(out.read_text(encoding="utf-8"))
    assert written["state"] == "BLOCKED"
    assert written["seeded"] == "preflight"


def test_the_seed_needs_a_trusted_operator_and_the_literal() -> None:
    """A dispatch without both cannot turn a night red on purpose (#2096)."""
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    inputs = next(value for key, value in workflow.items() if str(key) in ("on", "True"))[
        "workflow_dispatch"
    ]["inputs"]
    assert inputs["seed_failure"]["type"] == "choice"
    assert inputs["seed_failure"]["options"] == ["none", "preflight", "soak"]
    assert inputs["seed_authorization"]["type"] == "string"
    jobs = _jobs()
    for job, chosen in (("preflight", "preflight"), ("soak", "soak")):
        seed = jobs[job]["env"]["SEED_FAILURE"]
        assert "${{ (github.actor == 'Jianyu010' || github.actor == 'lh913137941')" in seed, job
        assert "inputs.seed_authorization == 'SEED_STAGE_FAILURE'" in seed, job
        assert f"inputs.seed_failure == '{chosen}'" in seed, job
    # The preflight seed is the stage's own verdict, so it still writes and publishes a receipt.
    record = jobs["preflight"]["steps"][1]
    assert "--seed-failure" in record["run"]
    assert record["id"] == "stage"
    # The soak seed fails before the job's first step, so no call is made and `live` is skipped.
    first = jobs["soak"]["steps"][0]
    assert first["if"] == "${{ env.SEED_FAILURE == 'true' }}"
    assert "exit 1" in first["run"]
    assert "Seeded failure" in first["name"]


def test_the_deterministic_diagnostics_never_gate_the_night() -> None:
    """preflight reads `missions-fake`'s result, so its artifact upload cannot be the verdict."""
    missions = _jobs()["missions-fake"]
    uploads = [step for step in missions["steps"] if "upload-artifact" in str(step.get("uses"))]
    assert uploads, "missions-fake publishes diagnostics"
    for step in uploads:
        assert step.get("continue-on-error") is True, step["name"]
        assert step["with"]["if-no-files-found"] == "warn", step["name"]
