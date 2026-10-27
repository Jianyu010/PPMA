"""#1293: offline contract for the synthetic Nightly GUI lane (owner D7)."""

from __future__ import annotations

import fnmatch
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]

ROOT = Path(__file__).resolve().parents[2]
NIGHTLY = ROOT / ".github/workflows/nightly.yml"
GUI = ROOT / ".github/workflows/gui-report.yml"


def _workflow(path: Path) -> dict[str, Any]:
    result = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(result, dict)
    return result


def test_fake_browser_runs_on_real_main_nightly_only() -> None:
    nightly = _workflow(NIGHTLY)
    job = nightly["jobs"]["gui-fake"]
    assert job["needs"] == ["night"]
    condition = job["if"]
    assert "!cancelled()" in condition
    assert "needs.night.outputs.run != 'false'" in condition
    assert "github.ref == 'refs/heads/main'" in condition
    assert "github.event_name == 'schedule' || inputs.night" in condition
    assert job["uses"] == "./.github/workflows/gui-report.yml"
    assert job["permissions"] == {"contents": "read"}
    # F2 (#1293): the caller asks for advisory by name, and the callee recognises it by this
    # file's path — never by the display name (F10) and never by the inherited event name.
    assert job["with"] == {"soft_fail": True}
    # `continue-on-error` is not a legal keyword on a `uses:` job; tolerance has to stay in the
    # reusable workflow, driven by the admission job.
    assert "continue-on-error" not in job
    gui_job = _workflow(GUI)["jobs"]["report"]
    assert gui_job["continue-on-error"] == "${{ needs.admission.outputs.advisory == 'true' }}"
    events = NIGHTLY.read_text(encoding="utf-8").split("jobs:", 1)[0]
    assert "pull_request" not in events


def test_fake_browser_evidence_never_promotes_release() -> None:
    nightly = _workflow(NIGHTLY)["jobs"]
    # The synthetic probe is deliberately absent from both existing proof consumers.
    for name in ("report", "tag"):
        assert "gui-fake" not in nightly[name]["needs"]
    assert "gui-fake" not in nightly["check"]["needs"]
    assert nightly["tag"]["permissions"]["contents"] == "write"


def test_manual_report_is_reused_but_remains_strict() -> None:
    gui = _workflow(GUI)
    # PyYAML 1.1 may deserialize the YAML key "on" as the boolean True.
    triggers = next(value for key, value in gui.items() if str(key) in ("on", "True"))
    assert isinstance(triggers, dict)
    assert "workflow_dispatch" in triggers
    assert "workflow_call" in triggers
    # Both triggers declare the input: a job-level expression over an input the dispatch does
    # not declare made GitHub reject every dispatch at creation with no job at all (#1293).
    for trigger in ("workflow_dispatch", "workflow_call"):
        declared = triggers[trigger]["inputs"]["soft_fail"]
        assert declared["type"] == "boolean"
        assert declared["default"] is False
        assert declared["required"] is False
    job = gui["jobs"]["report"]
    admission = gui["jobs"]["admission"]
    # F1 (#1293): tolerance is never the dispatch input — it is the admission job's verdict.
    assert job["continue-on-error"] == "${{ needs.admission.outputs.advisory == 'true' }}"
    assert job["needs"] == ["admission"]
    assert admission["outputs"]["advisory"] == "${{ steps.decide.outputs.advisory }}"
    assert "continue-on-error" not in admission  # the decision itself must be able to fail
    decide = admission["steps"][0]
    assert decide["id"] == "decide"
    # F2 (#1293): the caller is identified by its workflow file, not by the inherited event.
    assert decide["env"]["CALLER"] == "${{ github.workflow_ref }}"
    assert "GITHUB_EVENT_NAME" not in GUI.read_text(encoding="utf-8")
    assert "github.event_name" not in GUI.read_text(encoding="utf-8")
    # A direct dispatch of this file can never be advisory, whatever its input says.
    strict_branch = decide["run"].split("gui-report.yml@*)")[1].split(";;")[0]
    assert "advisory=false" in strict_branch
    assert "advisory=true" not in strict_branch
    # Any other caller is refused rather than silently tolerated.
    assert "unexpected GUI report caller" in decide["run"]
    # The CN tier-1 pool for both jobs (#1553): ppma-gate's host has no Chromium for
    # ubuntu26.04-x64 (and its -1/-2 runners never leave `Set up runner`), while hosted
    # minutes are billing-blocked (#342), and the CN host runs Playwright's generic
    # chromium-linux.zip once its shared libraries are installed on the host.
    assert job["runs-on"] == ["self-hosted", "ppma-ci-cn-check"]
    assert admission["runs-on"] == ["self-hosted", "ppma-ci-cn-check"]
    setup_uv = next(step for step in job["steps"] if step.get("uses") == "astral-sh/setup-uv@v7")
    # The CN pool ships uv; only a hosted image needs it installed.
    assert setup_uv["if"] == "${{ runner.environment == 'github-hosted' }}"
    assert job["timeout-minutes"] == 100
    assert gui["permissions"] == {"contents": "read"}
    steps = job["steps"]
    assert "tarball/$GITHUB_SHA" in steps[0]["run"]  # trusted exact main tree.
    provision = next(
        step for step in steps if "Provision the locked Playwright" in step.get("name", "")
    )
    # No `--with-deps`: the CN host is EulerOS with dnf and no apt, so its libraries are
    # provisioned on the host (docs/specs/gui-browser-checks.md, "Runner platform").
    commands = [
        line
        for line in provision["run"].splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    assert any("playwright install chromium" in line for line in commands)
    assert not any("--with-deps" in line for line in commands)
    assert provision["timeout-minutes"] == 20  # ~172 MB at the host's ~1 MB/s
    sync = next(step for step in steps if "Install locked PPMA workspace" in step.get("name", ""))
    assert sync["timeout-minutes"] == 12  # a shared cache lock cannot eat the whole lane
    execute = next(step for step in steps if step.get("id") == "execute")
    assert execute.get("continue-on-error") is not True
    canonical = next(step for step in steps if step.get("id") == "canonical")
    assert "--tier weekly --backend fake" in canonical["run"]
    assert "--max-calls 0" in canonical["run"]
    # Only the lane that installed the gui group may select a `ui: web` case (#1293 F7).
    assert "--gui" in canonical["run"]
    assert canonical["env"]["CANDIDATE_SHA"] == "${{ github.sha }}"
    verifier = next(step for step in steps if step.get("id") == "verify")
    assert verifier["if"] == "always()"
    assert "scenario-execution.json" in verifier["run"]
    assert "zero model calls" in verifier["run"]
    for case in ("web-request-box", "settings-controls"):
        assert case in execute["run"]
    for locale in ("EN/ZH", "fake"):
        assert locale in GUI.read_text(encoding="utf-8")
    assert "PPMA_LLM_API_KEY" not in GUI.read_text(encoding="utf-8")


def test_missing_or_failed_gui_evidence_is_reported_not_passed() -> None:
    steps = _workflow(GUI)["jobs"]["report"]["steps"]
    validate = next(step for step in steps if step.get("id") == "validate")
    upload = next(step for step in steps if step.get("id") == "upload")
    summary = steps[-1]
    assert validate["if"] == "always()"
    assert upload["if"] == "always()"
    assert upload["with"]["if-no-files-found"] == "error"
    assert summary["if"] == "always()"
    assert "BLOCKED/FAIL" in summary["run"]
    assert '"$EXECUTE_OUTCOME" == success' in summary["run"]
    assert '"$VALIDATE_OUTCOME" == success' in summary["run"]
    assert '"$CANONICAL_OUTCOME" == success' in summary["run"]
    assert '"$VERIFY_OUTCOME" == success' in summary["run"]
    assert '"$UPLOAD_OUTCOME" == success' in summary["run"]
    assert "No real-model" in summary["run"]


def test_gui_artifact_stays_out_of_the_nightly_findings_download() -> None:
    """F5: attempt-unique, yet it must not match the soak/live `*-<run-id>-*` pattern."""
    gui_name = next(
        step["with"]["name"]
        for step in _workflow(GUI)["jobs"]["report"]["steps"]
        if step.get("id") == "upload"
    )
    pattern = next(
        step["with"]["pattern"]
        for step in _workflow(NIGHTLY)["jobs"]["report"]["steps"]
        if step.get("uses") == "actions/download-artifact@v4"
    )
    sha, attempt, run_id = "a" * 40, "2", "40306645134"
    rendered = (
        gui_name.replace("${{ github.sha }}", sha)
        .replace("${{ github.run_attempt }}", attempt)
        .replace("${{ github.run_id }}", run_id)
    )
    assert fnmatch.fnmatchcase(rendered, pattern.replace("${{ github.run_id }}", run_id)) is False
    # Still attempt-unique, so a re-run can publish its own evidence.
    assert attempt in rendered
    # F6: the step summary advertises the name that was actually uploaded.
    summary = next(
        step
        for step in _workflow(GUI)["jobs"]["report"]["steps"]
        if "GITHUB_STEP_SUMMARY" in step.get("run", "")
    )
    assert "gui-report-$GITHUB_SHA-$GITHUB_RUN_ATTEMPT-$GITHUB_RUN_ID" in summary["run"]


def test_gui_job_timeout_reserves_artifact_upload_headroom() -> None:
    """A bounded GUI job must outlast step caps and leave room for receipts/artifacts."""
    job = _workflow(GUI)["jobs"]["report"]
    timed_steps = [step["timeout-minutes"] for step in job["steps"] if "timeout-minutes" in step]
    assert job["timeout-minutes"] >= sum(timed_steps) + 20
    verifier = next(step for step in job["steps"] if step.get("id") == "verify")
    assert verifier["run"].count("uv run") == 1


def test_gui_spec_matches_reusable_nightly_contract() -> None:
    """F8: operators must not be sent to a stale manual-only workflow name/cap."""
    spec = (ROOT / "docs/specs/gui-browser-checks.md").read_text(encoding="utf-8")
    assert "GUI controls browser report (manual)" not in spec
    assert "**manual-only**" not in spec
    assert "60-minute outer timeout" not in spec
    assert "100-minute" in spec
    # Both jobs run on the pool that can actually install the pinned browser.
    assert "ppma-ci-cn-check" in spec
    # F1/F2 (#1293): the spec must name the admission verdict as the only source of tolerance,
    # and must not claim the dispatch input or the event name decides it.
    assert "admission" in spec
    assert "continue-on-error" in spec
    assert "github.workflow_ref" in spec
    assert "soft_fail" in spec
    assert "gui-fake" in spec
    # F9: PR CI must not be described as a browser-installing path, and the one sentence
    # that says which jobs install the group has to name both of them.
    assert "make check` and the nightly install the default and" not in spec
    assert "PR `make check` installs the default and `dev` groups only" in spec
    assert "gui-report.yml` dispatch and its D7 Nightly `gui-fake` caller" in spec


# A reusable-workflow call job admits only this keyword set; any other makes GitHub reject the
# whole workflow file at push, which is the #1546 zero-job signature (observed on #1548's
# intermediate head: `continue-on-error` on the Nightly's `uses:` job produced run 40331780931
# with no jobs and "failed because of a workflow file issue").
REUSABLE_CALL_JOB_KEYS = frozenset(
    {
        "name",
        "uses",
        "with",
        "secrets",
        "strategy",
        "needs",
        "if",
        "permissions",
        "concurrency",
        "cache-mode",
    }
)


def test_no_workflow_puts_an_illegal_key_on_a_reusable_call_job() -> None:
    """Zero-job negative: tolerance must never be re-added to the Nightly's `uses:` job."""
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        for job_id, job in (_workflow(path).get("jobs") or {}).items():
            if "uses" not in job:
                continue
            illegal = set(job) - REUSABLE_CALL_JOB_KEYS
            assert not illegal, f"{path.name}:{job_id} carries {sorted(illegal)}"


def _referenced_inputs(text: str) -> set[str]:
    """Input names a workflow reads as `inputs.<name>`.

    `github.event.inputs.<name>` is the dispatch-only context, not an input either trigger
    declares, and a comment is prose, so neither counts (#1293 F5).
    """
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    return set(re.findall(r"(?<!event\.)\binputs\.([A-Za-z0-9_-]+)\b", code))


def test_referenced_inputs_ignores_the_dispatch_context_and_comments() -> None:
    text = "a: ${{ inputs.alpha }}\nb: ${{ github.event.inputs.beta }}\n# inputs.gamma\n"
    assert _referenced_inputs(text) == {"alpha"}


def test_every_input_the_workflows_read_is_declared_by_each_trigger() -> None:
    """Missing-input negative: an undeclared input over a job is rejected, with zero jobs."""
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        text = path.read_text(encoding="utf-8")
        triggers = next(
            (value for key, value in _workflow(path).items() if str(key) in ("on", "True")),
            None,
        )
        if not isinstance(triggers, dict):
            continue
        for trigger in ("workflow_dispatch", "workflow_call"):
            if trigger not in triggers:
                continue
            declared = set((triggers[trigger] or {}).get("inputs") or {})
            referenced = _referenced_inputs(text)
            assert referenced <= declared, f"{path.name}:{trigger} omits {referenced - declared}"


def _decide(tmp_path: Path, *, ref: str, caller: str, soft_fail: str) -> tuple[int, str, str]:
    """Run the admission job's real script with one environment, as GitHub would."""
    script = tmp_path / "decide.sh"
    script.write_text(
        _workflow(GUI)["jobs"]["admission"]["steps"][0]["run"], encoding="utf-8", newline="\n"
    )
    output = tmp_path / "github-output"
    output.write_text("", encoding="utf-8")
    env = {
        **os.environ,
        "GITHUB_REF": ref,
        "CALLER": caller,
        "SOFT_FAIL": soft_fail,
        "GITHUB_OUTPUT": str(output),
    }
    done = subprocess.run(
        ["bash", str(script)], env=env, capture_output=True, text=True, check=False
    )
    return done.returncode, output.read_text(encoding="utf-8"), done.stdout + done.stderr


@pytest.mark.skipif(shutil.which("bash") is None, reason="the admission job is a bash script")
def test_admission_refuses_every_lane_the_owner_named(tmp_path: Path) -> None:
    """F1/F2 (#1293): each entry point the owner listed resolves as the spec claims."""
    main = "refs/heads/main"
    gui = "Jianyu010/PPMA/.github/workflows/gui-report.yml@" + main
    nightly = "Jianyu010/PPMA/.github/workflows/nightly.yml@" + main

    # A direct dispatch that asks for advisory is still strict, whatever the input says.
    code, out, _ = _decide(tmp_path, ref=main, caller=gui, soft_fail="true")
    assert (code, out.strip()) == (0, "advisory=false")
    # The Nightly caller, scheduled or dispatched by hand (`night=true`), owns the tolerance.
    code, out, _ = _decide(tmp_path, ref=main, caller=nightly, soft_fail="true")
    assert (code, out.strip()) == (0, "advisory=true")
    # The same caller without the request stays strict.
    code, out, _ = _decide(tmp_path, ref=main, caller=nightly, soft_fail="false")
    assert (code, out.strip()) == (0, "advisory=false")
    # A ref outside main is refused rather than run.
    code, _, text = _decide(tmp_path, ref="refs/heads/feature", caller=gui, soft_fail="false")
    assert code == 1
    assert "only accepts refs/heads/main" in text
    # An unexpected caller is refused, not silently tolerated.
    code, _, text = _decide(
        tmp_path,
        ref=main,
        caller="Jianyu010/PPMA/.github/workflows/other.yml@main",
        soft_fail="true",
    )
    assert code == 1
    assert "unexpected GUI report caller" in text
