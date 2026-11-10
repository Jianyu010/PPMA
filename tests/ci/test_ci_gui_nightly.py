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


# A step that really invokes uv, not one that merely mentions it in a comment or echo.
_UV_RUN = re.compile(r"(?m)^\s*uv\s")


def _uv_steps(job: dict[str, Any]) -> list[dict[str, Any]]:
    steps = [step for step in job["steps"] if _UV_RUN.search(step.get("run") or "")]
    assert steps
    return steps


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
    # Only this exact repository/workflow/main ref may authorize either entry point.
    script = decide["run"]
    assert '"$GITHUB_REPOSITORY" != "Jianyu010/PPMA"' in script
    assert (
        'expected_gui="Jianyu010/PPMA/.github/workflows/gui-report.yml@refs/heads/main"' in script
    )
    assert (
        'expected_nightly="Jianyu010/PPMA/.github/workflows/nightly.yml@refs/heads/main"' in script
    )
    # A direct dispatch of this file can never be advisory, whatever its input says.
    strict_branch = script.split('"$expected_gui")')[1].split(";;")[0]
    assert "advisory=false" in strict_branch
    assert "advisory=true" not in strict_branch
    # Any other caller is refused rather than silently tolerated.
    assert "unexpected GUI report caller" in decide["run"]
    # The CN tier-1 pool for both jobs (#1553): ppma-gate's host has no Chromium for
    # ubuntu26.04-x64 (and its -1/-2 runners never leave `Set up runner`), while hosted
    # minutes are billing-blocked (#342), and the CN host runs Playwright's generic
    # chromium-linux.zip once its shared libraries are installed on the host.
    # Admission hardening does not move the browser back to a hosted image.
    assert job["runs-on"] == ["self-hosted", "ppma-ci-cn-check"]
    assert admission["runs-on"] == ["self-hosted", "ppma-ci-cn-check"]
    setup_uv = next(step for step in job["steps"] if step.get("uses") == "astral-sh/setup-uv@v7")
    # The CN pool ships uv; only a hosted image needs it installed.
    assert setup_uv["if"] == "${{ runner.environment == 'github-hosted' }}"
    assert job["timeout-minutes"] == 180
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
    assert provision["timeout-minutes"] == 15  # a first fetch of ~172 MB at the host's ~1 MB/s
    sync = next(step for step in steps if "Install locked PPMA workspace" in step.get("name", ""))
    # A stall guard that still clears the one cold fetch the pool pays: ~90 MB at the ~29 KB/s
    # measured on 2026-10-29 needs ~53 minutes (40810200310 hit 30 mid-download).
    assert sync["timeout-minutes"] == 75
    execute = next(step for step in steps if step.get("id") == "execute")
    assert execute.get("continue-on-error") is not True
    canonical = next(step for step in steps if step.get("id") == "canonical")
    # The lane is named, not only the tier: this is the Nightly's GUI rehearsal (#2215).
    assert "--tier weekly --lane gui-report.yml/report" in canonical["run"]
    assert "--backend fake" in canonical["run"]
    assert "--max-calls 0" in canonical["run"]
    # Only the lane that installed the gui group may select a `ui: web` case (#1293 F7).
    assert "--gui" in canonical["run"]
    assert canonical["env"]["CANDIDATE_SHA"] == "${{ github.sha }}"
    verifier = next(step for step in steps if step.get("id") == "verify")
    assert (
        verifier["if"] == "${{ always() && steps.install.outcome == 'success' "
        "&& steps.browser.outcome == 'success' }}"
    )
    assert "python -m tests.scenarios.gui_evidence" in verifier["run"]
    assert ".ppma/gui-results/scenario-runner" in verifier["run"]
    assert verifier["env"]["CANDIDATE_SHA"] == "${{ github.sha }}"
    evidence_verifier = (ROOT / "tests/scenarios/gui_evidence.py").read_text(encoding="utf-8")
    assert "scenario-execution.json" in evidence_verifier
    assert "zero model calls" in evidence_verifier
    for case in ("web-request-box", "settings-controls"):
        assert case in execute["run"]
    for locale in ("EN/ZH", "fake"):
        assert locale in GUI.read_text(encoding="utf-8")
    assert "PPMA_LLM_API_KEY" not in GUI.read_text(encoding="utf-8")


_C_ARG = re.compile(
    r"(?<![\w/.-])python[\d.]*(?:\s+-[A-Za-z]+)*\s+-c\s*(?:\\\n\s*)?"
    r"(?P<q>[\"'])(?P<code>(?:\\.|(?!(?P=q)).)*?)(?P=q)",
    re.MULTILINE | re.DOTALL,
)
_QUOTED_HEREDOC = re.compile(
    r"(?<![\w/.-])python[\d.]*\s+- <<'(?P<tag>[A-Za-z_]+)'\s*\n"
    r"(?P<code>.*?)^(?P=tag)\s*$",
    re.MULTILINE | re.DOTALL,
)
_MIN_PAYLOADS = {"gui-report.yml": 1, "nightly.yml": 11}


def _shell_unquote(code: str, quote: str) -> str:
    if quote == "'":
        return code.replace("'\\''", "'")
    out: list[str] = []
    i = 0
    while i < len(code):
        if code[i] == "\\" and i + 1 < len(code):
            nxt = code[i + 1]
            if nxt == "\n":
                i += 2  # line continuation: the shell deletes both characters
                continue
            if nxt in {'"', "\\", "$", "`"}:
                out.append(nxt)
                i += 2
                continue
        out.append(code[i])
        i += 1
    return "".join(out)


@pytest.mark.parametrize("workflow", [GUI, NIGHTLY])
def test_inline_python_compiles_under_the_project_interpreter(workflow: Path) -> None:
    scripts = "\n".join(
        step.get("run", "")
        for job in _workflow(workflow)["jobs"].values()
        for step in job.get("steps", [])
    )
    payloads = [_shell_unquote(m["code"], m["q"]) for m in _C_ARG.finditer(scripts)]
    payloads += [m["code"] for m in _QUOTED_HEREDOC.finditer(scripts)]
    # #2285 shipped when a YAML block scalar indented a digest reader into an
    # IndentationError; a shrinking count means a new invocation form is
    # escaping the matchers above.
    assert len(payloads) >= _MIN_PAYLOADS[workflow.name], (
        f"{workflow.name}: expected at least {_MIN_PAYLOADS[workflow.name]} inline "
        f"python payloads, recognised {len(payloads)}"
    )
    for code in payloads:
        compile(code, f"<{workflow.name}>", "exec")


def test_c_arg_extraction_keeps_escaped_quotes() -> None:
    script = 'python3 -c "import sys\nprint(\\"unverified\\")" "$f"'
    (match,) = _C_ARG.finditer(script)
    code = _shell_unquote(match["code"], match["q"])
    compile(code, "<script>", "exec")


def test_shell_unquote_removes_double_quoted_continuations() -> None:
    script = 'python3 -c "x = 1 \\\n    + 2\nprint(\\"ok\\")" "$f"'
    (match,) = _C_ARG.finditer(script)
    code = _shell_unquote(match["code"], match["q"])
    assert "\\\n" not in code
    compile(code, "<script>", "exec")


def test_shell_unquote_keeps_newline_after_escaped_backslash() -> None:
    # An even backslash run ends in an escaped backslash, so the shell keeps
    # the newline literal; a blind "\\\n" replace would eat it.
    assert _shell_unquote('x = "a\\\\"\nprint(x)', '"') == 'x = "a\\"\nprint(x)'


def test_missing_or_failed_gui_evidence_is_reported_not_passed() -> None:
    steps = _workflow(GUI)["jobs"]["report"]["steps"]
    validate = next(step for step in steps if step.get("id") == "validate")
    upload = next(step for step in steps if step.get("id") == "upload")
    summary = steps[-1]
    assert (
        validate["if"] == "${{ always() && steps.install.outcome == 'success' "
        "&& steps.browser.outcome == 'success' }}"
    )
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


def test_a_failed_install_or_browser_leaves_a_receipt_for_the_red_run() -> None:
    """#1921: `if-no-files-found: error` must not leave a broken lane with no artifact at all."""
    steps = _workflow(GUI)["jobs"]["report"]["steps"]
    blocked = next(step for step in steps if step.get("id") == "blocked")
    assert (
        blocked["if"] == "${{ always() && (steps.install.outcome != 'success' "
        "|| steps.browser.outcome != 'success') }}"
    )
    assert ".ppma/gui-results/not-run.json" in blocked["run"]
    assert '"candidate_sha"' in blocked["run"]
    assert '"state":"NOT_RUN"' in blocked["run"]
    # F1: with the tree fetch failed, install and browser are `skipped`; the receipt must name the
    # step that actually broke the lane, not repeat two skips.
    assert "TREE_OUTCOME" in blocked["env"]
    assert "failure | cancelled" in blocked["run"]
    tree = next(step for step in steps if step.get("id") == "tree")
    assert tree["name"] == "Fetch exact main tree via GitHub API"
    # It must run before the case steps, so a later cut-short step cannot remove the receipt.
    order = [step.get("id") for step in steps]
    assert order.index("browser") < order.index("blocked") < order.index("execute")
    upload = next(step for step in steps if step.get("id") == "upload")
    assert upload["with"]["path"] == ".ppma/gui-results/"
    assert upload["with"]["if-no-files-found"] == "error"
    # The step summary must explain the artifact when the lane never reached a GUI case.
    summary = steps[-1]
    assert "BLOCKED_OUTCOME" in summary["env"]
    assert "not-run.json" in summary["run"]


def test_a_blocked_lane_does_not_re_sync_in_later_steps() -> None:
    """#1921: run 40803266790 re-downloaded the dev group in `validate` and then locked `verify`."""
    job = _workflow(GUI)["jobs"]["report"]
    steps = {step.get("id"): step for step in job["steps"]}
    gate = (
        "${{ always() && steps.install.outcome == 'success' "
        "&& steps.browser.outcome == 'success' }}"
    )
    assert steps["validate"]["if"] == gate
    assert steps["verify"]["if"] == gate
    # Nothing to execute without an install and a browser, and 24 minutes is too long to spend
    # proving it.
    assert steps["execute"]["if"] == (
        "${{ !cancelled() && steps.install.outcome == 'success' "
        "&& steps.browser.outcome == 'success' }}"
    )
    # A slow CN link needs more than uv's 30-second default per request.
    uv_steps = _uv_steps(job)
    assert [step["env"]["UV_HTTP_TIMEOUT"] for step in uv_steps] == ["120"] * len(uv_steps)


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
    # F3: on the blocked path both validators re-sync an environment the install just failed to
    # build, so each needs its own bound or the upload of `not-run.json` is never reached.
    for step_id in ("validate", "verify"):
        step = next(step for step in job["steps"] if step.get("id") == step_id)
        assert step["timeout-minutes"] == 5


def test_gui_uv_cache_is_lane_private_and_seeded_from_the_pool() -> None:
    """#1921: a run-scoped cache re-downloaded the whole lock nightly and timed out, a per-runner
    one made the pool pay six cold fetches of a ~29 KB/s link, and a lane-private directory
    (#1978/#1984) started empty even though the pool's default cache already held the wheels. It
    stays private so uv's write lock stays private, and is seeded by hardlink instead."""
    job = _workflow(GUI)["jobs"]["report"]
    steps = job["steps"]
    # `runner` is not an allowed context in job-level `env`; GitHub would reject the whole
    # workflow file and create no job at all.
    assert "UV_CACHE_DIR" not in job.get("env", {})
    uv_steps = _uv_steps(job)
    # No step may pin its own cache: a per-step value would win over `$GITHUB_ENV` and put the
    # cache back under a per-runner path (or `runner.temp`, which is wiped between jobs).
    for step in uv_steps:
        assert "UV_CACHE_DIR" not in step.get("env", {})
        # A lock left by a step killed at its cap must not hold the next step's uv for 300 s.
        assert step["env"]["UV_LOCK_TIMEOUT"] == "120"
    # The cache step runs before the first uv step, keeps the directory lane-private (uv locks a
    # cache it writes to, so the night's other lanes must not share it) and tops it up by hardlink
    # from the pool's warm cache.
    cache = next(step for step in steps if step.get("id") == "cache")
    assert 'cache="${XDG_CACHE_HOME:-$HOME/.cache}/ppma-gui-uv"' in cache["run"]
    assert 'shared="${XDG_CACHE_HOME:-$HOME/.cache}/uv"' in cache["run"]
    # Seed into a *partial* cache too. A cancelled install leaves one, and a "only if empty" guard
    # would read it as seeded and never fetch the gap, which is the state the host was left in.
    assert 'if [ ! -d "$cache/wheels-v7" ]' not in cache["run"]
    assert 'cp -aln "$shared/$part" "$cache/"' in cache["run"]
    # Source archives are the expensive part of the seed (70k entries) and the gui group never
    # builds from them, so they are deliberately not linked.
    parts = next(line for line in cache["run"].splitlines() if "for part in" in line)
    assert "archive-v0" in parts
    assert "wheels-v7" in parts
    assert "sdists-v10" not in parts
    # A copied lock file is the shared cache's inode, so a flock on it would wait on another lane.
    assert "find \"$cache\" -name '*.lock' -delete" in cache["run"]
    assert 'echo "UV_CACHE_DIR=$cache" >> "$GITHUB_ENV"' in cache["run"]
    assert steps.index(cache) < steps.index(uv_steps[0])


def test_gui_browser_directory_is_one_pool_wide_path() -> None:
    """The 164.7 MiB Chromium is not fetched once per runner instance (#1921)."""
    steps = _workflow(GUI)["jobs"]["report"]["steps"]
    # A per-step value would win over `$GITHUB_ENV` and put the directory back under a per-runner
    # path (`runner.tool_cache` is per runner *instance*, so six cold downloads on one host) or
    # `runner.temp`, which is wiped between jobs.
    for step in steps:
        assert "PLAYWRIGHT_BROWSERS_PATH" not in step.get("env", {}), step["name"]
    browsers = next(step for step in steps if step.get("id") == "browsers")
    assert 'browsers="${XDG_CACHE_HOME:-$HOME/.cache}/pw-browsers"' in browsers["run"]
    assert 'echo "PLAYWRIGHT_BROWSERS_PATH=$browsers" >> "$GITHUB_ENV"' in browsers["run"]
    # Before the step that would otherwise download into whatever path it inherits.
    browser = next(step for step in steps if step.get("id") == "browser")
    assert steps.index(browsers) < steps.index(browser)


def test_gui_canonical_run_waits_for_the_install_and_the_browser() -> None:
    """#1921: with no browser every case fails at launch and the receipt blames the controls."""
    steps = {step.get("id"): step for step in _workflow(GUI)["jobs"]["report"]["steps"]}
    assert "Install locked PPMA workspace" in steps["install"]["name"]
    assert "Provision the locked Playwright" in steps["browser"]["name"]
    gate = steps["canonical"]["if"]
    assert "steps.install.outcome == 'success'" in gate
    assert "steps.browser.outcome == 'success'" in gate
    assert "!cancelled()" in gate


def test_gui_spec_matches_reusable_nightly_contract() -> None:
    """F8: operators must not be sent to a stale manual-only workflow name/cap."""
    spec = (ROOT / "docs/specs/gui-browser-checks.md").read_text(encoding="utf-8")
    assert "GUI controls browser report (manual)" not in spec
    assert "**manual-only**" not in spec
    assert "60-minute outer timeout" not in spec
    assert "180-minute" in spec
    assert "110-minute" not in spec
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
    """Find workflow input references without counting YAML comments (#1548 F7).

    Explicit GitHub expressions are inspected in all string values, while an
    unwrapped `if: inputs.foo` condition is a valid GitHub expression too.
    `github.event.inputs.foo` is distinct from the reusable `inputs` context.
    """
    node = yaml.safe_load(text)
    expressions: list[str] = []

    def visit(value: Any, *, condition: bool = False) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                visit(item, condition=key == "if")
        elif isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, str):
            expressions.extend(re.findall(r"\$\{\{(.*?)\}\}", value, flags=re.DOTALL))
            if condition and "${{" not in value:
                expressions.append(value)

    visit(node)
    return {
        name
        for expression in expressions
        for name in re.findall(r"(?<![.\w])inputs\.([A-Za-z0-9_-]+)\b", expression)
    }


def test_referenced_inputs_ignores_the_dispatch_context_and_comments() -> None:
    text = "a: ${{ inputs.alpha }}\nb: ${{ github.event.inputs.beta }}\n# inputs.gamma\n"
    assert _referenced_inputs(text) == {"alpha"}


def test_referenced_inputs_ignores_trailing_comments_and_plain_prose() -> None:
    """#1548 F7: an inline comment cannot invent a workflow input."""
    text = (
        "run: echo hi  # inputs.debug\n"
        "condition: ${{ inputs.alpha }}  # inputs.fake\n"
        "note: 'inputs.prose'\n"
        "if: inputs.ready\n"
    )
    assert _referenced_inputs(text) == {"alpha", "ready"}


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


def _decide(
    tmp_path: Path,
    *,
    ref: str,
    caller: str,
    soft_fail: str,
    repository: str = "Jianyu010/PPMA",
) -> tuple[int, str, str]:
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
        "GITHUB_REPOSITORY": repository,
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


@pytest.mark.skipif(shutil.which("bash") is None, reason="the admission job is a bash script")
@pytest.mark.parametrize(
    "caller",
    [
        "outsider/PPMA/.github/workflows/nightly.yml@refs/heads/main",
        "outsider/PPMA/.github/workflows/gui-report.yml@refs/heads/main",
        "Jianyu010/PPMA/.github/workflows/nightly.yml@refs/heads/feature",
        "Jianyu010/PPMA/.github/workflows/nightly.yml@refs/tags/latest",
        "Jianyu010/PPMA/.github/workflows/gui-report.yml@refs/heads/feature",
    ],
)
def test_admission_rejects_foreign_or_nonmain_workflow_provenance(
    tmp_path: Path, caller: str
) -> None:
    """F6: a filename suffix or a valid ref alone grants no advisory permission."""
    code, output, message = _decide(
        tmp_path, ref="refs/heads/main", caller=caller, soft_fail="true"
    )
    assert code == 1
    assert output == ""
    assert "unexpected GUI report caller" in message


@pytest.mark.skipif(shutil.which("bash") is None, reason="the admission job is a bash script")
def test_admission_rejects_mismatched_github_repository(tmp_path: Path) -> None:
    """The actual runner repository must match the identity of its caller."""
    code, output, message = _decide(
        tmp_path,
        ref="refs/heads/main",
        caller="Jianyu010/PPMA/.github/workflows/nightly.yml@refs/heads/main",
        soft_fail="true",
        repository="untrusted/fork",
    )
    assert code == 1
    assert output == ""
    assert "GUI report requires Jianyu010/PPMA" in message


def test_reusable_call_allowlist_rejects_cache_mode() -> None:
    """F4: an unsupported reusable-job field is not accepted by the guard."""
    assert "cache-mode" not in REUSABLE_CALL_JOB_KEYS
