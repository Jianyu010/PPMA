"""The nightly tag (scripts/ci_nightly_tag.py, ADR-0021 Amendments 14 and 18, #1303, #1896).

Red, partial, duplicate, out-of-order and already-tagged runs, and the prerelease Release the
tag's night publishes, all offline (invariant 12).
"""

from __future__ import annotations

import io
import json
import re
import subprocess
import sys
import tempfile
import textwrap
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]

from scripts import ci_nightly_tag
from scripts.ci_gate import GitHub
from scripts.ci_nightly_tag import Decision, decide, next_tag, run
from tests.ci.script_imports import script_closure

SHA = "c" * 40
MAIN = "refs/heads/main"
GREEN = {
    "check": {"result": "success"},
    "soak": {"result": "success"},
    "live": {"result": "success"},
    "gui-fake": {"result": "success"},
}
GUI_STEP = {"name": "GUI controls browser report", "conclusion": "success"}
FULL: list[dict[str, Any]] = [
    {"name": "check / check", "conclusion": "success", "steps": []},
    {"name": "soak", "steps": [{"name": "Soak night (make soak)", "conclusion": "success"}]},
    {"name": "live", "steps": [{"name": "Live tests (make live)", "conclusion": "success"}]},
    {"name": "gui-fake", "conclusion": "success", "steps": [GUI_STEP]},
]
OFF: list[dict[str, Any]] = [
    {"name": "soak", "steps": [{"name": "The soak is off", "conclusion": "success"}]},
    {"name": "live", "steps": [{"name": "The live tests are off", "conclusion": "success"}]},
    {"name": "gui-fake", "conclusion": "success", "steps": [GUI_STEP]},
]


def _decide(
    *,
    ref: str = MAIN,
    needs: dict[str, Any] | None = None,
    jobs: list[dict[str, Any]] | None = None,
    tags: dict[str, str] | None = None,
    status: str = "ahead",
) -> Decision:
    asked: list[str] = []

    def compare(tag: str) -> str:
        asked.append(tag)
        return status

    found = decide(
        ref=ref,
        sha=SHA,
        needs=GREEN if needs is None else needs,
        jobs=FULL if jobs is None else jobs,
        tags={"ppma-v0.1.0": "s" * 40} if tags is None else tags,
        compare=compare,
    )
    assert len(asked) <= 1  # only the newest tag is ever compared
    return found


def test_a_green_full_night_tags_the_next_patch() -> None:
    assert _decide().tag == "ppma-v0.1.1"
    after_nightlies = {"ppma-v0.1.0": "s" * 40, "ppma-v0.1.1": "a" * 40, "ppma-v0.1.2": "b" * 40}
    assert _decide(tags=after_nightlies).tag == "ppma-v0.1.3"
    after_stable = {**after_nightlies, "ppma-v0.2.0": "r" * 40, "contracts-v0.9.0": "x" * 40}
    assert _decide(tags=after_stable).tag == "ppma-v0.2.1"
    assert _decide(tags={}).tag == "ppma-v0.0.1"
    assert next_tag((0, 1, 9)) == "ppma-v0.1.10"


def test_a_red_night_tags_nothing() -> None:
    red = {**GREEN, "live": {"result": "failure"}}
    assert _decide(needs=red) == Decision(None, "the night is red: live did not succeed")
    cancelled = {**GREEN, "check": {"result": "cancelled"}, "soak": {"result": "skipped"}}
    assert _decide(needs=cancelled).reason == ("the night is red: check, soak did not succeed")


def test_a_partial_night_tags_nothing() -> None:
    """The soak and the live tests off: every job succeeds, but nothing was proved."""
    found = _decide(jobs=OFF)
    assert found.tag is None
    assert "partial" in found.reason


def test_absent_gui_evidence_refuses_tag() -> None:
    no_gui_needs = {
        "check": {"result": "success"},
        "soak": {"result": "success"},
        "live": {"result": "success"},
    }
    no_gui_jobs = [j for j in FULL if j["name"] != "gui-fake"]
    decision = _decide(needs=no_gui_needs, jobs=no_gui_jobs)
    assert decision.tag is None
    assert "absent" in decision.reason


def test_skipped_gui_evidence_refuses_tag() -> None:
    skipped_needs = {**GREEN, "gui-fake": {"result": "skipped"}}
    decision = _decide(needs=skipped_needs)
    assert decision.tag is None
    assert "skipped" in decision.reason

    skipped_jobs = [j for j in FULL if j["name"] != "gui-fake"] + [
        {"name": "gui-fake", "conclusion": "skipped", "steps": []}
    ]
    decision_jobs = _decide(jobs=skipped_jobs)
    assert decision_jobs.tag is None
    assert "skipped" in decision_jobs.reason


def test_red_gui_evidence_refuses_tag() -> None:
    red_needs = {**GREEN, "gui-fake": {"result": "failure"}}
    decision = _decide(needs=red_needs)
    assert decision.tag is None
    assert "gui-fake did not succeed" in decision.reason or "red" in decision.reason

    red_jobs = [j for j in FULL if j["name"] != "gui-fake"] + [
        {"name": "gui-fake", "conclusion": "failure", "steps": []}
    ]
    decision_jobs = _decide(jobs=red_jobs)
    assert decision_jobs.tag is None
    assert "did not succeed" in decision_jobs.reason or "red" in decision_jobs.reason


def test_gui_conditional_step_skipped_does_not_block_tag() -> None:
    """F12: conditional non-evidence step skipped on green run must not block tag."""
    jobs = [j for j in FULL if j["name"] != "gui-fake"] + [
        {
            "name": "gui-fake",
            "conclusion": "success",
            "steps": [
                GUI_STEP,
                {"name": "Upload failure artifact", "conclusion": "skipped"},
            ],
        }
    ]
    decision = _decide(jobs=jobs)
    assert decision.tag == "ppma-v0.1.1"


def test_gui_job_unsuccessful_conclusion_refuses_tag() -> None:
    """F6: GUI job that is queued, running, or neutral must not pass."""
    for conc in (None, "neutral"):
        jobs = [j for j in FULL if j["name"] != "gui-fake"] + [
            {"name": "gui-fake", "conclusion": conc, "steps": [GUI_STEP]}
        ]
        decision = _decide(jobs=jobs)
        assert decision.tag is None
        assert "not succeed" in decision.reason or "red" in decision.reason


def test_scenario_receipt_blocked_or_failed_coverage_refuses_tag() -> None:
    """F8/F17/F18: a SHA-bound PASS receipt is required when the lane ran."""
    for verdict in ("FAIL", "BLOCKED", None):
        receipt: dict[str, Any] | None = {
            "candidate_sha": SHA,
            "required_coverage_verdict": verdict,
        }
        decision = decide(
            ref=MAIN,
            sha=SHA,
            needs=GREEN,
            jobs=FULL,
            tags={"ppma-v0.1.0": "s" * 40},
            compare=lambda _: "ahead",
            scenario_receipt=receipt,
            receipt_required=True,
        )
        assert decision.tag is None
        assert "required coverage" in decision.reason

    # A PASS receipt for this commit tags.
    decision_pass = decide(
        ref=MAIN,
        sha=SHA,
        needs=GREEN,
        jobs=FULL,
        tags={"ppma-v0.1.0": "s" * 40},
        compare=lambda _: "ahead",
        scenario_receipt={
            "candidate_sha": SHA,
            "required_coverage_verdict": "PASS",
            "coverage_manifest_sha256": "d" * 64,
        },
        receipt_required=True,
    )
    assert decision_pass.tag == "ppma-v0.1.1"

    # F37: a PASS without the reviewed manifest's digest (or a malformed one) refuses.
    for digest in (None, "not-a-digest", "D" * 64):
        decision_digest = decide(
            ref=MAIN,
            sha=SHA,
            needs=GREEN,
            jobs=FULL,
            tags={"ppma-v0.1.0": "s" * 40},
            compare=lambda _: "ahead",
            scenario_receipt={
                "candidate_sha": SHA,
                "required_coverage_verdict": "PASS",
                "coverage_manifest_sha256": digest,
            },
            receipt_required=True,
        )
        assert decision_digest.tag is None
        assert "manifest digest" in decision_digest.reason

    # F18: a PASS receipt naming another commit is not evidence for this one.
    decision_other = decide(
        ref=MAIN,
        sha=SHA,
        needs=GREEN,
        jobs=FULL,
        tags={"ppma-v0.1.0": "s" * 40},
        compare=lambda _: "ahead",
        scenario_receipt={"candidate_sha": "b" * 40, "required_coverage_verdict": "PASS"},
        receipt_required=True,
    )
    assert decision_other.tag is None
    assert "not for this commit" in decision_other.reason


def test_scenario_receipt_absent_or_malformed_refuses_when_required() -> None:
    """F17/F25: a required-but-missing or non-object receipt fails closed, never passes."""
    malformed: tuple[Any, ...] = (None, [], "not-a-dict", {})
    for receipt in malformed:
        decision = decide(
            ref=MAIN,
            sha=SHA,
            needs=GREEN,
            jobs=FULL,
            tags={"ppma-v0.1.0": "s" * 40},
            compare=lambda _: "ahead",
            scenario_receipt=receipt,
            receipt_required=True,
        )
        assert decision.tag is None

    # Without --scenario-receipt the gate stays off (a night whose scenario lane did
    # not run has no receipt to judge).
    decision_off = decide(
        ref=MAIN,
        sha=SHA,
        needs=GREEN,
        jobs=FULL,
        tags={"ppma-v0.1.0": "s" * 40},
        compare=lambda _: "ahead",
        scenario_receipt=None,
        receipt_required=False,
    )
    assert decision_off.tag == "ppma-v0.1.1"


def test_a_commit_already_tagged_is_left_alone() -> None:
    nightly = {"ppma-v0.1.0": "s" * 40, "ppma-v0.1.1": SHA}  # a re-run of a tagged night
    assert _decide(tags=nightly) == Decision(None, f"{SHA[:7]} is already tagged ppma-v0.1.1")
    stable = {"ppma-v0.2.0": SHA}  # the release tag on the same commit
    assert _decide(tags=stable).tag is None


@pytest.mark.parametrize("status", ["behind", "diverged"])
def test_a_stale_run_tags_nothing(status: str) -> None:
    """An older commit's night finishing after a newer one's (or a re-run days later)."""
    tags = {"ppma-v0.1.0": "s" * 40, "ppma-v0.1.4": "n" * 40}
    found = _decide(tags=tags, status=status)
    assert found == Decision(None, f"the run is stale: {SHA[:7]} is {status} of ppma-v0.1.4")


def test_only_main_is_tagged() -> None:
    assert _decide(ref="refs/heads/feat/x").tag is None


class FakeGitHub(GitHub):
    """Canned tags, releases and run; records every read and write.

    ``taken`` makes the tag create a 422; ``release_error`` makes the release create fail with
    that HTTP code, or with a ``URLError`` when it is the string ``"offline"``.
    """

    def __init__(
        self,
        tags: dict[str, str],
        *,
        status: str = "ahead",
        taken: str | None = None,
        jobs: list[dict[str, Any]] | None = None,
        releases: dict[str, Any] | None = None,
        release_error: int | str | None = None,
    ):
        super().__init__("o/r", "t")
        self.tag_refs = tags
        self.compare_status = status
        self.taken = taken
        self.jobs = FULL if jobs is None else jobs
        self.releases = {} if releases is None else releases
        self.release_error = release_error
        self.reads: list[str] = []
        self.writes: list[tuple[str, str, Any]] = []

    def call(self, method: str, path: str, body: Any = None) -> Any:
        if method == "POST":
            self.writes.append((method, path, body))
            if path == "/releases":
                if self.release_error == "offline":
                    raise urllib.error.URLError("offline")
                if isinstance(self.release_error, int):
                    raise urllib.error.HTTPError(
                        path, self.release_error, "refused", Message(), io.BytesIO(b"")
                    )
                if body["tag_name"] in self.releases:  # 422: one release per tag
                    raise urllib.error.HTTPError(path, 422, "exists", Message(), io.BytesIO(b""))
                self.releases[body["tag_name"]] = body
                return body
            if self.taken is not None:
                self.tag_refs[body["ref"].removeprefix("refs/tags/")] = self.taken
                raise urllib.error.HTTPError(path, 422, "exists", Message(), io.BytesIO(b""))
            return {}
        self.reads.append(path)
        if path.startswith("/git/matching-refs/tags/ppma-v"):
            return [
                {"ref": f"refs/tags/{t}", "object": {"sha": s, "type": "commit"}}
                for t, s in self.tag_refs.items()
            ]
        if path.startswith("/compare/"):
            return {"status": self.compare_status}
        if path.startswith("/actions/runs/7/jobs"):
            return {"jobs": self.jobs}
        if path.startswith("/releases/tags/"):
            tag = path.removeprefix("/releases/tags/")
            if tag in self.releases:
                return self.releases[tag]
            raise urllib.error.HTTPError(path, 404, "Not Found", Message(), io.BytesIO(b""))
        raise AssertionError(f"unexpected {method} {path}")


def _run(gh: FakeGitHub, *, dry: bool = False, needs: dict[str, Any] | None = None) -> str:
    return run(gh, ref=MAIN, sha=SHA, run_id="7", needs=GREEN if needs is None else needs, dry=dry)


def test_the_job_creates_the_tag_once_through_the_rest_api() -> None:
    gh = FakeGitHub({"ppma-v0.1.0": "s" * 40})
    assert _run(gh).startswith("nightly tag: tagged ppma-v0.1.1 on ccccccc")
    assert gh.writes[0] == ("POST", "/git/refs", {"ref": "refs/tags/ppma-v0.1.1", "sha": SHA})
    assert [w[1] for w in gh.writes] == ["/git/refs", "/releases"]
    # The proof is read from every attempt, not the latest one (#1316).
    assert [p for p in gh.reads if "/jobs" in p] == [
        "/actions/runs/7/jobs?filter=all&per_page=100&page=1"
    ]
    # The same run again (a re-run): the commit is tagged now, so nothing is written.
    gh.tag_refs["ppma-v0.1.1"] = SHA
    assert "already tagged" in _run(gh)
    assert len(gh.writes) == 2


def test_a_re_run_of_only_the_tag_job_still_tags() -> None:
    """#1316: the tag job is ``continue-on-error``, so a transient failure there leaves it the
    only failed job; "Re-run failed jobs" then runs it alone, and this job's proof steps live in
    the first attempt, which the default ``latest`` listing would hide."""
    first = [{**job, "run_attempt": 1} for job in FULL]
    alone = [{"name": "tag", "run_attempt": 2, "conclusion": "success", "steps": []}]
    gh = FakeGitHub({"ppma-v0.1.0": "s" * 40}, jobs=first + alone)
    assert _run(gh).startswith("nightly tag: tagged ppma-v0.1.1 on ccccccc")
    assert gh.writes[0] == ("POST", "/git/refs", {"ref": "refs/tags/ppma-v0.1.1", "sha": SHA})
    assert gh.releases["ppma-v0.1.1"]["tag_name"] == "ppma-v0.1.1"
    # A re-run that failed the soak is not masked by the earlier green one.
    failed = [
        {
            "name": "soak",
            "run_attempt": 2,
            "steps": [{"name": "Soak night (make soak)", "conclusion": "failure"}],
        }
    ]
    assert "partial" in _run(FakeGitHub({"ppma-v0.1.0": "s" * 40}, jobs=first + failed))


def test_a_tag_that_appeared_meanwhile_is_never_moved(capsys: pytest.CaptureFixture[str]) -> None:
    same = FakeGitHub({"ppma-v0.1.0": "s" * 40}, taken=SHA)
    assert "ppma-v0.1.1 was already on ccccccc" in _run(same)
    other = FakeGitHub({"ppma-v0.1.0": "s" * 40}, taken="d" * 40)
    assert "ppma-v0.1.1 exists on ddddddd; left as it is" in _run(other)
    assert "::warning::ppma-v0.1.1 already exists" in capsys.readouterr().out
    assert [w[0] for w in other.writes] == ["POST"]  # one create; never a PATCH
    assert other.writes[0][1] == "/git/refs"  # and no release on another commit's tag


def test_a_dry_run_and_a_refused_run_write_nothing() -> None:
    gh = FakeGitHub({"ppma-v0.1.0": "s" * 40})
    assert "would tag ppma-v0.1.1" in _run(gh, dry=True)
    assert "the night is red" in _run(gh, needs={**GREEN, "soak": {"result": "failure"}})
    stale = FakeGitHub({"ppma-v0.1.0": "s" * 40}, status="behind")
    assert "stale" in _run(stale)
    assert gh.writes == stale.writes == []


def test_the_tag_is_also_published_as_a_prerelease() -> None:
    """#1896: the tag's release, a prerelease so *Latest* stays the newest stable ``X.Y.0``."""
    gh = FakeGitHub({"ppma-v0.1.0": "s" * 40})
    line = _run(gh)
    assert line == (
        "nightly tag: tagged ppma-v0.1.1 on ccccccc; "
        "published ppma-v0.1.1 as a prerelease "
        "(the night is green and full; ccccccc follows ppma-v0.1.0)"
    )
    posted = gh.writes[-1][2]
    assert gh.writes[-1][1] == "/releases"
    assert posted["tag_name"] == posted["name"] == "ppma-v0.1.1"
    assert posted["target_commitish"] == SHA
    assert posted["prerelease"] is True
    assert posted["make_latest"] == "false"  # *Latest* stays ppma-v0.1.0
    body = posted["body"]
    assert "https://github.com/o/r/actions/runs/7" in body  # the night it was proved by
    for job in ("check", "soak", "live"):  # the proof, job by job
        assert f"`{job}` success" in body
    assert "PPMA_CHANNEL=nightly" in body
    assert "ppma-v0.1.1" in body


def test_an_existing_release_is_left_alone() -> None:
    """A re-run after the release went out: the tag is on this commit, so its release is done."""
    gh = FakeGitHub({"ppma-v0.1.0": "s" * 40, "ppma-v0.1.1": SHA})
    assert "already tagged" in _run(gh)  # this commit's night is tagged: done
    assert gh.writes == []
    assert gh.releases == {}

    # The tag is created but its release already exists (a retried release call).
    retried = FakeGitHub({"ppma-v0.1.0": "s" * 40}, releases={"ppma-v0.1.1": {"tag_name": "x"}})
    line = _run(retried)
    assert "tagged ppma-v0.1.1 on ccccccc; ppma-v0.1.1 release already exists" in line
    assert [w[1] for w in retried.writes] == ["/git/refs", "/releases"]  # one attempt
    assert retried.releases["ppma-v0.1.1"] == {"tag_name": "x"}  # not overwritten


@pytest.mark.parametrize("error", [403, "offline"])
def test_a_refused_release_warns_and_keeps_the_tag(
    error: int | str, capsys: pytest.CaptureFixture[str]
) -> None:
    """The tag is made and is the source of truth: a failed release call must never fail it."""
    gh = FakeGitHub({"ppma-v0.1.0": "s" * 40}, release_error=error)
    line = _run(gh)
    assert line.startswith("nightly tag: tagged ppma-v0.1.1 on ccccccc; ")
    assert "the tag stands" in line
    assert "::warning::nightly release ppma-v0.1.1" in capsys.readouterr().out


def test_main_writes_the_line_to_the_run_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    summary = tmp_path / "summary.md"
    gh = FakeGitHub({"ppma-v0.1.0": "s" * 40})
    monkeypatch.setattr(ci_nightly_tag, "GitHub", lambda repo, token: gh)
    for key, value in {
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_TOKEN": "t",
        "GITHUB_REF": MAIN,
        "GITHUB_SHA": SHA,
        "GITHUB_RUN_ID": "7",
        "GITHUB_STEP_SUMMARY": str(summary),
    }.items():
        monkeypatch.setenv(key, value)
    assert ci_nightly_tag.main(["--needs", json.dumps(GREEN), "--dry-run"]) == 0
    assert "would tag ppma-v0.1.1" in summary.read_text(encoding="utf-8")


WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "nightly.yml"


def test_the_tag_job_is_last_on_main_and_fetches_what_it_imports() -> None:
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    tag = jobs["tag"]
    assert tag["needs"] == [
        "check",
        "soak",
        "live",
        "missions-fake",
        "preflight",
        "scenarios-live",
    ]
    assert jobs["missions-fake"]["env"]["PPMA_MISSIONS"] == "on"
    assert "github.ref == 'refs/heads/main'" in tag["if"]
    assert tag["runs-on"] == ["self-hosted", "ppma-gate"]
    assert tag["permissions"] == {"actions": "read", "contents": "write"}
    assert tag["continue-on-error"] is True  # a failed tag never turns the night red
    assert "tag" not in jobs["report"]["needs"]
    fetch = tag["steps"][0]["run"]
    listed = set(re.search(r"for f in ([^;]+);", fetch).group(1).replace("\\", " ").split())  # type: ignore[union-attr]
    assert {f"{name}.py" for name in script_closure("ci_nightly_tag")} <= listed
    # #2039 F8/F27: the tag job resolves the scenarios receipt across attempts and
    # fails closed when the lane ran but produced no artifact (F33: the lane's own
    # 'ran' output, since the job reports success even when LIVE_ON is false).
    receipt = tag["steps"][1]["run"]
    assert "actions/runs/$GITHUB_RUN_ID/artifacts" in receipt
    assert "scenarios-" in receipt
    assert "artifacts.json" in receipt  # F32: the listing goes to a file, never a pipe
    assert 'get("outputs",{}).get("ran")' in receipt
    assert "refusing to tag without coverage evidence" in receipt
    # F37: a PASS receipt's manifest digest must equal coverage.yaml at the tagged SHA.
    assert "coverage_manifest_sha256" in receipt
    assert "contents/tests/scenarios/coverage.yaml?ref=$GITHUB_SHA" in receipt
    assert "--scenario-receipt" in tag["steps"][2]["run"]
    assert "scripts.ci_nightly_tag" in tag["steps"][2]["run"]
    # F33: the lane job exposes whether it actually executed tonight.
    assert jobs["scenarios-live"]["outputs"] == {"ran": "${{ steps.lane-state.outputs.ran }}"}
    lane_steps = jobs["scenarios-live"]["steps"]
    record = next(step for step in lane_steps if step.get("id") == "lane-state")
    assert record["if"] == "${{ always() }}"
    assert 'echo "ran=$LIVE_ON"' in record["run"]


def test_a_skipped_scenarios_live_lane_is_not_a_red_night() -> None:
    """F27: the lane runs only with the soak; 'skipped' means the gate stays off."""
    needs = {**GREEN, "scenarios-live": {"result": "skipped"}}
    assert _decide(needs=needs).tag == "ppma-v0.1.1"

    red = {**GREEN, "scenarios-live": {"result": "failure"}}
    decision = _decide(needs=red)
    assert decision.tag is None
    assert "scenarios-live" in decision.reason


def test_the_receipt_step_artifact_picker_runs_against_a_listing_file() -> None:
    """F32: execute the step's embedded picker for real (a pipe+heredoc silently broke it)."""
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    receipt = workflow["tag"]["steps"][1]["run"]
    # The first embedded block is the artifact picker; it must read a listing file,
    # never piped stdin (which the heredoc already consumed as its own program).
    assert 'python3 -I - "$prefix" "$RUNNER_TEMP/scenario-receipt/artifacts.json"' in receipt
    script = textwrap.dedent(receipt.split("<<'PY'\n", 1)[1].split("\nPY", 1)[0])
    assert "sys.argv[2]" in script

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp = Path(tmp_dir)

        def pick(entries: list[tuple[str, int]]) -> str:
            listing = tmp / f"listing-{abs(hash(tuple(entries))) % 9973}.json"
            listing.write_text(
                json.dumps({"artifacts": [{"name": name, "id": num} for name, num in entries]}),
                encoding="utf-8",
            )
            result = subprocess.run(
                [sys.executable, "-I", "-", "scenarios-7-", str(listing)],
                input=script,
                capture_output=True,
                text=True,
                check=True,
            )
            return result.stdout.strip()

        # The newest attempt of THIS run wins; another run's never satisfies it.
        entries = [("scenarios-7-1", 101), ("scenarios-7-3", 303), ("scenarios-8-1", 801)]
        assert pick(entries) == "303"
        assert pick([("scenarios-7-2", 202)]) == "202"
        # A tag-only re-run (attempt bumped, #1316) still finds attempt 1's receipt.
        assert pick([("scenarios-7-1", 101)]) == "101"
        assert pick([("other-9-1", 901), ("scenarios-77-1", 771)]) == ""


def test_the_closure_reads_every_name_of_a_multi_name_import() -> None:
    """`from scripts import a, b, c` and a module-level `try:` both count (#2168)."""
    closure = script_closure("ci_nightly_tag")
    # ci_release's `from scripts import ci_cadence, ci_release_evidence, ci_upgrade`, then the
    # evidence reader's matrix reader, whose module-level `try:` imports the capability probe.
    assert {"ci_release_evidence", "ci_release_matrix", "ci_capability_probe"} <= closure
