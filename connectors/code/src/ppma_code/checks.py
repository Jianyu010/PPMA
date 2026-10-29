"""Conservative assessment of observed check runs, never an inferred repository policy."""

from typing import Any


def current_runs(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Supersede only identified same-suite reruns or commit-status context values."""
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for index, run in enumerate(runs):
        raw_app = run.get("app")
        app = raw_app if isinstance(raw_app, dict) else {}
        raw_suite = run.get("check_suite")
        suite = raw_suite if isinstance(raw_suite, dict) else {}
        key = (str(run.get("name", "")), str(app.get("id", "")))
        if app.get("id") != "commit-status":
            key = (key[0], f"{app.get('id')}:{suite.get('id')}")
        # Names/apps alone cannot distinguish workflows. Missing suite identity or run
        # ordering keeps both observations; a same-named foreign failure must stay visible.
        if (
            not isinstance(run.get("id"), int)
            or isinstance(run.get("id"), bool)
            or (
                app.get("id") != "commit-status"
                and (
                    not isinstance(app.get("id"), int)
                    or isinstance(app.get("id"), bool)
                    or not isinstance(suite.get("id"), int)
                    or isinstance(suite.get("id"), bool)
                )
            )
        ):
            key = (key[0], f"unknown-{index}")
        old = latest.get(key)
        if old is None or int(run.get("id") or 0) >= int(old.get("id") or 0):
            latest[key] = run
    return list(latest.values())


def summarize(
    runs: list[dict[str, Any]], *, complete: bool = True
) -> tuple[str | None, tuple[str, ...]]:
    runs = current_runs(runs)
    if not complete:
        return "pending", ()
    if not runs:
        return None, ()
    failed = tuple(
        sorted(
            {
                str(r.get("name", ""))
                for r in runs
                if r.get("conclusion")
                in {"failure", "timed_out", "cancelled", "action_required", "startup_failure"}
            }
        )
    )
    if failed:
        return "failing", failed
    if any(r.get("status") != "completed" or r.get("conclusion") != "success" for r in runs):
        return "pending", ()
    return "passing", ()


def gate_evidence(
    runs: list[dict[str, Any]],
    required: list[str],
    head: str,
    *,
    complete: bool,
    draft: bool,
    unchanged: bool,
) -> dict[str, Any]:
    """Only explicitly named, actually successful checks on this head establish a pass."""
    runs = current_runs(runs)
    relevant = [r for r in runs if not required or r.get("name") in required]
    evidence = [
        {k: r.get(k) for k in ("id", "name", "status", "conclusion", "head_sha")}
        for r in relevant[:200]
    ]
    complete = complete and len(relevant) <= 200
    missing = sorted(set(required) - {str(r.get("name")) for r in runs})
    required_runs = [r for r in runs if r.get("name") in required]
    passed = (
        bool(required)
        and complete
        and unchanged
        and not draft
        and not missing
        and all(
            r.get("status") == "completed"
            and r.get("conclusion") == "success"
            and r.get("head_sha") == head
            for r in required_runs
        )
    )
    return {
        "head": head,
        "required": required,
        "missing": missing,
        "passed": passed,
        "complete": complete,
        "head_unchanged": unchanged,
        "runs": evidence,
        "policy": "caller-specified required check names; not an inferred merge authorization",
    }
