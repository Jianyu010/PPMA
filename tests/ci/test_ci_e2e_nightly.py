"""Nightly Stage-B selection is conservative and never authorizes spend implicitly (#988)."""

from pathlib import Path

import yaml  # type: ignore[import-untyped]

from scripts.ci_e2e_nightly import select_target

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/nightly.yml"
DASHBOARD = Path(__file__).resolve().parents[2] / "dashboard/static/app.js"

FP = "a" * 64
ROWS = [{"number": 7, "routes": ["offline", "soak"], "fingerprint": FP, "state": "E2E_NOT_RUN"}]


def _select(**kwargs: str) -> dict[str, str]:
    values = {"issue": "7", "route": "offline-check", "max_calls": "60", "allow_live": "false"}
    values.update(kwargs)
    return select_target(ROWS, **values)


def _ready(rows: object, *, route: str = "offline-check", allow_live: str = "false") -> str:
    return select_target(rows, issue="7", route=route, max_calls="1", allow_live=allow_live)[
        "ready"
    ]


def test_offline_target_uses_exact_stage_a_fingerprint_without_paid_admission() -> None:
    assert _select() == {
        "ready": "true",
        "issue": "7",
        "route": "offline-check",
        "fingerprint": FP,
        "max_calls": "60",
        "confirm": "",
    }


def test_paid_route_needs_an_explicit_cap_and_authorization() -> None:
    assert _select(route="synthetic-soak")["ready"] == "false"
    assert _select(route="synthetic-soak", allow_live="true", max_calls="61")["ready"] == "false"
    assert _select(route="synthetic-soak", allow_live="true", max_calls="0")["ready"] == "false"
    assert _select(route="synthetic-soak", allow_live="true", max_calls="1")["confirm"] == (
        "RUN_BOUNDED_SYNTHETIC_SOAK"
    )


def test_unsupported_and_unavailable_routes_fail_closed() -> None:
    assert _select(route="live-suite")["ready"] == "false"
    assert _select(route="windows-native")["ready"] == "false"
    assert _select(issue="0")["ready"] == "false"
    assert _select(issue="8")["ready"] == "false"
    assert _ready(ROWS * 2) == "false"


def test_stale_missing_or_unrequired_acceptance_cannot_execute() -> None:
    state: object
    for state in ("VERIFIED_PASSED", "IMPLEMENTATION_REMAINING", "forged", []):
        rows = [{**ROWS[0], "state": state}]
        assert _ready(rows) == "false"
    bad: object
    for bad in (None, "short", "B" * 64, [], 5):
        rows = [{**ROWS[0], "fingerprint": bad}]
        assert _ready(rows) == "false"
    rows = [{**ROWS[0], "routes": ["offline"]}]
    assert _ready(rows, route="synthetic-soak", allow_live="true") == "false"


def _e2e_plan_steps() -> list[dict[str, object]]:
    parsed = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps: list[dict[str, object]] = parsed["jobs"]["e2e-plan"]["steps"]
    return steps


def test_nightly_inventory_reads_the_same_page_window_as_stage_c() -> None:
    # Stage A (here) and Stage C both scan the same comment pages; a narrower window
    # makes fresh receipts invisible and they reconcile as STALE.
    inventory = next(
        step
        for step in _e2e_plan_steps()
        if step.get("name") == "Inventory eligible acceptance from trusted main"
    )
    run = inventory["run"]
    assert isinstance(run, str)
    assert "--max-pages 20" in run
    assert "--max-pages 15" not in run


def test_nightly_planner_fetch_is_advisory() -> None:
    # A stalled contents-API fetch must report BLOCKED, never red the Nightly.
    fetch = _e2e_plan_steps()[0]
    assert fetch["name"] == "Fetch trusted Stage-A and Nightly target planner"
    assert fetch["continue-on-error"] is True


def test_stage_b_manual_target_is_trusted_operator_only_and_nightly_only() -> None:
    """Manual diagnostics never turn an ordinary PR or ad-hoc run into Stage-B."""
    parsed = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    trigger = parsed.get("on", parsed.get(True))
    assert set(trigger) == {"schedule", "workflow_dispatch"}
    inputs = trigger["workflow_dispatch"]["inputs"]
    assert set(inputs) >= {"night", "e2e_issue", "e2e_route", "e2e_max_calls", "e2e_allow_live"}
    assert inputs["e2e_allow_live"]["default"] is False
    assert inputs["e2e_route"]["default"] == "offline-check"
    jobs = parsed["jobs"]
    gate = jobs["e2e-plan"]["if"]
    for guard in (
        "github.ref == 'refs/heads/main'",
        "github.actor == 'Jianyu010'",
        "github.actor == 'lh913137941'",
        "github.event_name == 'workflow_dispatch'",
        "inputs.night",
        "inputs.e2e_issue != ''",
        "vars.E2E_NIGHTLY_ENABLED == 'true'",
    ):
        assert guard in gate
    selected = next(step for step in jobs["e2e-plan"]["steps"] if step.get("id") == "target")
    env = selected["env"]
    for name in (
        "E2E_NIGHTLY_ISSUE",
        "E2E_NIGHTLY_ROUTE",
        "E2E_NIGHTLY_MAX_CALLS",
        "E2E_NIGHTLY_ALLOW_LIVE",
    ):
        assert "github.actor == 'Jianyu010'" in env[name]
        assert "github.actor == 'lh913137941'" in env[name]
        assert "inputs.e2e_issue != ''" in env[name]
    assert "inputs.e2e_allow_live && 'true' || 'false'" in env["E2E_NIGHTLY_ALLOW_LIVE"]
    executor = jobs["e2e-evidence"]
    assert "needs.e2e-plan.outputs.ready == 'true'" in executor["if"]
    assert "night" in executor["needs"]


def test_morning_chips_never_present_unrun_e2e_as_success() -> None:
    ui = DASHBOARD.read_text(encoding="utf-8")
    assert "job.conclusion === 'skipped'" in ui
    assert "job.name === 'e2e-plan'" in ui
    assert "job.name === 'e2e-evidence'" in ui
    assert "未准入" in ui
    assert "未执行" in ui
    assert "e2e-plan 校验 Issue 指纹" in ui
