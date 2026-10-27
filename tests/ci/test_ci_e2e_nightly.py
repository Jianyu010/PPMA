"""Nightly Stage-B selection is conservative and never authorizes spend implicitly (#988)."""

from scripts.ci_e2e_nightly import select_target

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
