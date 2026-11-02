"""The Stage-B executor stays trusted-main, cold-startable, bounded and non-mutating (#988)."""

import os
import re
import subprocess
from pathlib import Path

import yaml  # type: ignore[import-untyped]

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/e2e-evidence.yml"
RE_BOUNDED = re.compile(r"timeout --kill-after=(\d+) (\d+)")
RE_PAUSE = re.compile(r'if \[ "\$attempt" -lt 2 \]; then sleep (\d+)')


def test_workflow_is_only_callable_from_trusted_main_nightly() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    parsed = yaml.safe_load(source)
    assert list(parsed[True]) == ["workflow_call"]
    assert "workflow_dispatch:" not in source
    assert "pull_request_target" not in source
    assert "pull_request:" not in source
    assert "github.ref == 'refs/heads/main'" in source
    assert "Jianyu010/PPMA/.github/workflows/nightly.yml@refs/heads/main" in source
    assert "runs-on: [self-hosted, ppma-gate]" in source
    assert parsed["permissions"] == {"contents": "read"}
    assert "issues: write" not in source
    assert parsed["jobs"]["evidence"]["continue-on-error"] is True
    assert all(
        "${{ runner." not in str(value) for value in parsed["jobs"]["evidence"]["env"].values()
    )
    assert "Define executor-local paths and runner identity" in source


def test_workflow_cold_starts_exact_trusted_source_without_git() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "actions/checkout" not in source
    assert "TESTED_SHA: ${{ github.workflow_sha }}" in source
    assert "contents/scripts/ci_e2e_evidence.py?ref=$TESTED_SHA" in source
    assert "/tarball/$TESTED_SHA" in source
    assert 'cmp "$BOOTSTRAP" "$SOURCE/scripts/ci_e2e_evidence.py"' in source
    assert "astral-sh/setup-uv@v7" in source
    assert "uv python install" in source
    # The clean executor leaves PPMA_UV_LOCK unset, so this still resolves to --locked; the
    # package-mirror runners swap in --frozen, which a hardcoded flag could not do (#1284).
    assert "uv sync ${PPMA_UV_LOCK:---locked}" in source
    assert 'UV_PROJECT_ENVIRONMENT="$RUN_ROOT/.venv"' in source
    assert "Record a bootstrap, source or install block" in source
    assert '--blocked-reason "$reason"' in source


def test_workflow_requires_confirmation_and_bounds_the_real_run() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    executor = (WORKFLOW.parents[2] / "scripts/ci_e2e_evidence.py").read_text(encoding="utf-8")
    assert 'LIVE_CONFIRMATION = "RUN_BOUNDED_SYNTHETIC_SOAK"' in executor
    assert '--max-calls "$MAX_CALLS_INPUT"' in source
    # The ceiling the coordinator enforces is the one this route's row allows; a flat 9000
    # exceeded every Linux row and made their receipts unprovable (#1284).
    assert '--timeout-seconds "$EVIDENCE_TIMEOUT_SECONDS"' in source
    assert "--timeout-seconds 9000" not in source
    # The cap itself is derived from the steps it must cover, never pinned to one number here.
    assert yaml.safe_load(source)["jobs"]["evidence"]["timeout-minutes"] >= 225
    assert "cancel-in-progress: false" in source
    assert "make soak" not in source  # the fixed command lives in the trusted coordinator
    assert "scripts.ci_e2e_evidence" in source
    assert "--confirm '${{ inputs.confirm_live_spend }}'" not in source
    assert "CONFIRM_INPUT: ${{ inputs.confirm_live_spend }}" in source
    assert "acceptance_fingerprint:" in source
    assert '--acceptance-fingerprint "$FINGERPRINT_INPUT"' in source


def test_workflow_publishes_only_redacted_evidence_not_the_cassette() -> None:
    source = WORKFLOW.read_text(encoding="utf-8")
    parsed = yaml.safe_load(source)
    assert "redacted.log" in source
    assert "receipt.json" in source
    assert "/artifact/soak-report.redacted.json" in source
    upload_paths = parsed["jobs"]["evidence"]["steps"][-2]["with"]["path"]
    assert "soak-*.json" not in upload_paths
    assert "retention-days: 30" in source
    assert "issue_acceptance_verified" not in source  # coordinator fixes it false in code


def test_workflow_survives_a_flaky_package_download() -> None:
    """#1284: run 41157767266 lost `fastapi` to uv's 30-second default and blocked the night."""
    job = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["evidence"]
    steps = {step.get("id"): step for step in job["steps"]}
    # A slow CN link needs more than uv's 30-second default per request, as the GUI lane knows.
    assert steps["install"]["env"]["UV_HTTP_TIMEOUT"] == "120"
    assert steps["evidence"]["env"]["UV_HTTP_TIMEOUT"] == "120"
    # One retry, inside the step: a second failure still ends the step, so the block receipt is
    # written with its reason instead of the run dying on `set -e`.
    assert "for attempt in 1 2; do" in steps["install"]["run"]
    assert steps["install"]["continue-on-error"] is True
    # Run 41182332315: attempt 1 spent nineteen minutes on a cold runner's cache, and the step's
    # own cap killed the retry before it could use what that attempt had already downloaded. Each
    # attempt is bounded, so the retry always gets its turn (the budget itself is asserted by
    # `test_uv_fetch_has_bounded_per_request_headroom`).
    assert "timeout --kill-after=30 1200" in steps["install"]["run"]
    # A failed last attempt must not spend the pause before the block receipt is written.
    assert 'if [ "$attempt" -lt 2 ]; then sleep 15; fi' in steps["install"]["run"]


def test_the_install_maps_the_lock_to_the_mirror_the_other_lanes_use() -> None:
    """#1284: run 41365321707 spent both 20m install attempts at pypi.org's few KB/s."""
    job = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["evidence"]
    ids = [step.get("id") for step in job["steps"]]
    # It rewrites the checkout the install syncs, so it has to run before it.
    assert ids.index("mirror") < ids.index("install")
    mirror = job["steps"][ids.index("mirror")]
    # One mechanism for the pool: the script tier 1, the GUI lane and PR scenarios already run.
    assert "python3 scripts/ci_aliyun_lock.py" in mirror["run"]
    assert "python3 scripts/ci_aliyun_lock.py" in (WORKFLOW.parent / "ci.yml").read_text(
        encoding="utf-8"
    )
    assert 'cd "$SOURCE"' in mirror["run"]
    # Best-effort: an unmapped lock still installs, just too slowly to finish on this link, and
    # the script's `uv lock --check` talks to PyPI first, so the step is bounded as well.
    assert mirror["continue-on-error"] is True
    assert mirror["timeout-minutes"] <= 10
    assert "steps.uv.outcome == 'success' || steps.uv_fetch.outcome == 'success'" in mirror["if"]
    # A failed mapping is named in the block receipt: an unmapped lock times out just like a
    # broken wheel, and the operator must be able to tell which one happened.
    block = next(
        step
        for step in job["steps"]
        if step["name"] == "Record a bootstrap, source or install block"
    )
    assert "steps.mirror.outcome" in block["run"]


def test_the_run_is_bounded_by_the_ceiling_its_row_allows() -> None:
    """#1284: run 41365321707's real PASS was refused — "evidence timeout exceeds the row bound"."""
    job = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["evidence"]
    ids = [step.get("id") for step in job["steps"]]
    # The bound must be resolved before the blocks that record it: the routed run and the
    # always() receipt both write ``budget.timeout_seconds``.
    assert ids.index("budget") < ids.index("evidence")
    # Resolved as soon as the tested tree exists (review F3): a step behind a prerequisite that
    # failed — the install, the contract tags, oasdiff — would leave the block receipt on the
    # 9000 default, which every Linux row refuses.
    assert ids.index("budget") < ids.index("install")
    assert ids.index("budget") < ids.index("contract_tags")
    bound = job["steps"][ids.index("budget")]
    assert bound["if"] == "${{ steps.source.outcome == 'success' }}"
    assert "scripts/ci_route_budget.py" in bound["run"]
    assert "release-matrix-v2.json" in bound["run"]
    assert 'echo "EVIDENCE_TIMEOUT_SECONDS=$seconds" >> "$GITHUB_ENV"' in bound["run"]
    # A job where the install never ran still writes its block receipt, so the ceiling has to
    # exist before any step can override it.
    assert job["env"]["EVIDENCE_TIMEOUT_SECONDS"] == "9000"
    # And if resolving it fails, the block receipt says that instead of blaming a later step.
    block = next(
        step
        for step in job["steps"]
        if step["name"] == "Record a bootstrap, source or install block"
    )
    assert "steps.budget.outcome" in block["run"]


def test_uv_bootstrap_prefers_the_executor_and_pins_the_fallback() -> None:
    """#1284: run 41192329529 died in setup-uv before the install step ever started."""
    job = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["evidence"]
    steps = {step.get("id"): step for step in job["steps"]}
    # The rest of the lane (check, soak, live) calls `uv` from PATH on the same pool, so the
    # executor's own copy is free; setup-uv's `latest` lookup went to raw.githubusercontent.com.
    on_path = steps["uv"]
    assert "uses" not in on_path
    assert "command -v uv" in on_path["run"]
    # One pin, two paths: a pool copy older than it is refused so the fallback takes over,
    # instead of the install failing on a lockfile that uv cannot read (review F1).
    pin = job["env"]["UV_VERSION"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", pin)
    assert "sort -V" in on_path["run"]
    assert on_path["env"]["UV_PIN"] == "${{ env.UV_VERSION }}"
    # A cold executor still gets one, but from a pinned release rather than the version index.
    fallback = steps["uv_fetch"]
    assert fallback["uses"].startswith("astral-sh/setup-uv@v")
    assert fallback["with"]["version"] == "${{ env.UV_VERSION }}"
    assert fallback["if"] == (
        "${{ steps.source.outcome == 'success' && steps.uv.outcome != 'success' }}"
    )
    install = steps["install"]["if"]
    assert "steps.uv.outcome == 'success' || steps.uv_fetch.outcome == 'success'" in install
    block = next(
        step
        for step in job["steps"]
        if step["name"] == "Record a bootstrap, source or install block"
    )
    # Only both bootstraps failing may report a bootstrap block.
    assert "steps.uv_fetch.outcome" in block["run"]


def test_offline_route_supplies_what_make_check_needs_without_git() -> None:
    """#1284: run 41197391658 installed fine, then died in contracts-breaking."""
    root = WORKFLOW.parents[2]
    job = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["evidence"]
    steps = {step.get("id"): step for step in job["steps"]}
    # `make check` ends in contracts-breaking, which needs `git tag --merged`; a tarball tree has
    # no git, so the executor writes the same file-based baseline tier 1 uses (#518).
    tags = steps["contract_tags"]
    assert '"$SOURCE/scripts/ci_api.py"' in tags["run"]
    assert "contract-tags --head" in tags["run"]
    assert '--out "$RUN_ROOT/contract-tags"' in tags["run"]
    assert "BREAKING_ARGS=--tags-dir $RUN_ROOT/contract-tags" in tags["run"]
    assert tags["env"]["GH_TOKEN"] == "${{ github.token }}"
    # Same link as everything else here that flakes, so one 5xx must not cost the night
    # (review F3): bounded attempts with a pause, like the install.
    assert "for attempt in 1 2 3; do" in tags["run"]
    assert "timeout --kill-after=10 120" in tags["run"]
    assert "steps.contract_tags.outcome == 'success'" in steps["evidence"]["if"]
    # The gate also needs oasdiff; a runner that carries it skips the download, a cold one gets
    # the release tier 1 pins, checksum included, and never the wrong architecture.
    oasdiff = steps["oasdiff"]
    assert "command -v oasdiff" in oasdiff["run"]
    assert "RUNNER_ARCH_INPUT" in oasdiff["run"]
    # Required, not best-effort: without the tool the routed target fails at its last step, so
    # the lane blocks here instead of spending the night (review F1).
    assert "continue-on-error" not in oasdiff
    assert "steps.oasdiff.outcome == 'success'" in steps["evidence"]["if"]
    # The retry budget must fit inside the step's own bound (review F2).
    attempt_match = re.search(r"--max-time (\d+)", oasdiff["run"])
    retries_match = re.search(r"--retry (\d+)", oasdiff["run"])
    assert attempt_match is not None
    assert retries_match is not None
    attempt = int(attempt_match.group(1))
    retries = int(retries_match.group(1))
    assert (retries + 1) * attempt <= oasdiff["timeout-minutes"] * 60
    ci = (root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert oasdiff["env"]["OASDIFF_VERSION"] in ci
    assert oasdiff["env"]["OASDIFF_SHA256"] in ci
    block = next(
        step
        for step in job["steps"]
        if step["name"] == "Record a bootstrap, source or install block"
    )
    assert "steps.contract_tags.outcome" in block["run"]
    assert "steps.oasdiff.outcome" in block["run"]


def test_preinstalled_oasdiff_requires_pinned_version(tmp_path: Path) -> None:
    """#1284 / OpenCode F4: a stale pool binary must not bypass pinned provisioning."""
    job = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["evidence"]
    step = next(s for s in job["steps"] if s.get("id") == "oasdiff")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    binary = bin_dir / "oasdiff"
    curl = bin_dir / "curl"
    # A network-free stub proves the fallback was attempted without fetching releases.
    curl.write_text(
        '#!/bin/sh\nprintf called > "$RUN_ROOT/curl-called"\nexit 23\n',
        encoding="utf-8",
    )
    curl.chmod(0o755)
    env = dict(
        os.environ,
        PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        RUN_ROOT=str(tmp_path),
        RUNNER_OS_INPUT="Linux",
        RUNNER_ARCH_INPUT="X64",
        OASDIFF_VERSION=step["env"]["OASDIFF_VERSION"],
        OASDIFF_SHA256=step["env"]["OASDIFF_SHA256"],
        GITHUB_PATH=str(tmp_path / "github-path"),
    )
    marker = tmp_path / "curl-called"
    for reported, accepted in (
        ("oasdiff version 1.33.0", True),
        ("oasdiff v1.33.0", True),
        ("oasdiff version 1.32.0", False),
        ("oasdiff version 1.33.01", False),
        ("oasdiff version 1.33.0-rc1", False),
        ("unknown", False),
    ):
        marker.unlink(missing_ok=True)
        binary.write_text(f"#!/bin/sh\nprintf '%s\\n' '{reported}'\n", encoding="utf-8")
        binary.chmod(0o755)
        result = subprocess.run(
            ["bash", "-c", step["run"]], env=env, capture_output=True, text=True, timeout=15
        )
        assert (result.returncode == 0) is accepted, (reported, result.stderr)
        assert marker.exists() is (not accepted), reported


def test_nightly_alone_selects_current_stage_a_target_and_calls_evidence() -> None:
    root = WORKFLOW.parents[2]
    nightly = (root / ".github/workflows/nightly.yml").read_text(encoding="utf-8")
    coordinator = (root / ".github/workflows/e2e-closure-coordinator.yml").read_text(
        encoding="utf-8"
    )
    jobs = yaml.safe_load(nightly)["jobs"]
    planner = jobs["e2e-plan"]
    caller = jobs["e2e-evidence"]
    assert planner["needs"] == ["night"]
    assert "github.event_name == 'schedule' || inputs.night" in planner["if"]
    assert "github.ref == 'refs/heads/main'" in planner["if"]
    assert "vars.E2E_NIGHTLY_ENABLED == 'true'" in planner["if"]
    assert planner["permissions"] == {
        "actions": "read",
        "checks": "read",
        "contents": "read",
        "issues": "read",
        "pull-requests": "read",
    }
    assert "scripts.ci_e2e_closure" in nightly
    assert "scripts.ci_e2e_nightly" in nightly
    assert caller["uses"] == "./.github/workflows/e2e-evidence.yml"
    assert "live" in caller["needs"]
    assert "needs.e2e-plan.outputs.ready == 'true'" in caller["if"]
    assert caller["with"]["acceptance_fingerprint"] == ("${{ needs.e2e-plan.outputs.fingerprint }}")
    assert "e2e-evidence" not in jobs["report"]["needs"]
    assert "e2e-evidence" not in jobs["tag"]["needs"]
    assert "workflows: [Nightly]" in coordinator
    assert "workflows: [E2E evidence]" not in coordinator


def test_uv_fetch_has_bounded_per_request_headroom() -> None:
    """A slow trusted runner must not mistake a 30s wheel timeout for product E2E (#988)."""
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    evidence = jobs["evidence"]
    assert evidence["env"]["UV_HTTP_TIMEOUT"] == "120"
    steps = evidence["steps"]
    install = next(step for step in steps if step.get("id") == "install")
    # The budgets are derived from what the step actually runs, never pinned here: the bootstrap
    # and each sync attempt are bounded, with a SIGKILL grace and a pause between attempts (#1284).
    bounds = [(int(g), int(s)) for g, s in RE_BOUNDED.findall(install["run"])]
    assert len(bounds) == 2, "the Python bootstrap and each sync attempt are bounded"
    attempt = max(seconds for _, seconds in bounds)
    bootstrap = min(seconds for _, seconds in bounds)
    grace = max(each for each, _ in bounds)
    pause_match = RE_PAUSE.search(install["run"])
    assert pause_match is not None, "the retry pause must remain explicitly bounded"
    pause = int(pause_match.group(1))
    worst = 2 * (attempt + grace) + pause + bootstrap + grace
    assert install["timeout-minutes"] * 60 >= worst
    # The job must fit every step it can run, the always() receipt and the upload included, with
    # slack for the transitions between them — a cap under this sum truncates the failure receipt
    # on a night where each step spends its own bound (review F2).
    assert all(step.get("timeout-minutes") for step in steps if step.get("run") or step.get("uses"))
    bounded = sum(step.get("timeout-minutes") or 0 for step in steps)
    assert evidence["timeout-minutes"] >= bounded + 5
    assert install["continue-on-error"] is True  # receipt remains BLOCKED on exhaustion
