"""Select one bounded Stage-B target for an authenticated Nightly (#988).

The Stage-A JSON is the only source of the current acceptance fingerprint. Repository variables
select an Issue/route, but cannot invent an eligible Issue or authorize model spending by
themselves. This planner never executes tests or mutates an Issue.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from typing import Any

ROUTES = {
    "offline-check": "offline",
    "synthetic-soak": "soak",
}
LIVE_CONFIRMATION = "RUN_BOUNDED_SYNTHETIC_SOAK"
FINGERPRINT = re.compile(r"[0-9a-f]{64}\Z")
ELIGIBLE = {
    "E2E_NOT_RUN",
    "E2E_DISABLED",
    "E2E_SKIPPED",
    "E2E_FAILED",
    "BLOCKED",
    "STALE",
}


def select_target(
    inventory: Any,
    *,
    issue: str,
    route: str,
    max_calls: str,
    allow_live: str,
) -> dict[str, str]:
    """Refuse stale/ambiguous targets and paid routes without explicit bounded admission."""
    blocked: dict[str, str] = {"ready": "false"}
    if not re.fullmatch(r"[1-9][0-9]{0,11}", issue):
        return {**blocked, "reason": "E2E_NIGHTLY_ISSUE must be a positive Issue number"}
    if route not in ROUTES:
        return {**blocked, "reason": "route has no implemented bounded Nightly executor"}
    if not re.fullmatch(r"[1-9][0-9]*", max_calls) or not 1 <= int(max_calls) <= 60:
        return {**blocked, "reason": "E2E_NIGHTLY_MAX_CALLS must be between 1 and 60"}
    if route == "synthetic-soak" and allow_live != "true":
        return {**blocked, "reason": "live spending was not explicitly authorized"}
    if not isinstance(inventory, list) or not all(isinstance(row, dict) for row in inventory):
        return {**blocked, "reason": "Stage-A inventory is malformed"}
    matching = [
        row for row in inventory
        if type(row.get("number")) is int and row["number"] == int(issue)
    ]
    if len(matching) != 1:
        return {**blocked, "reason": "target is absent or ambiguous in Stage-A inventory"}
    target = matching[0]
    if not isinstance(target.get("state"), str) or target["state"] not in ELIGIBLE:
        return {**blocked, "reason": "Issue is not awaiting verifiable E2E evidence"}
    routes = target.get("routes")
    if not isinstance(routes, list) or ROUTES[route] not in routes:
        return {**blocked, "reason": "route is not required by this Issue"}
    fingerprint = target.get("fingerprint")
    if not isinstance(fingerprint, str) or not FINGERPRINT.fullmatch(fingerprint):
        return {**blocked, "reason": "Stage-A acceptance fingerprint is invalid"}
    return {
        "ready": "true",
        "issue": issue,
        "route": route,
        "fingerprint": fingerprint,
        "max_calls": max_calls,
        "confirm": LIVE_CONFIRMATION if route == "synthetic-soak" else "",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--github-output", type=Path, required=True)
    args = parser.parse_args()
    try:
        inventory = json.loads(args.inventory.read_text(encoding="utf-8"))
        target = select_target(
            inventory,
            issue=os.environ.get("E2E_NIGHTLY_ISSUE", ""),
            route=os.environ.get("E2E_NIGHTLY_ROUTE", "offline-check"),
            max_calls=os.environ.get("E2E_NIGHTLY_MAX_CALLS", "60"),
            allow_live=os.environ.get("E2E_NIGHTLY_ALLOW_LIVE", "false"),
        )
    except (OSError, ValueError, TypeError) as exc:
        target = {
            "ready": "false",
            "reason": f"Stage-A inventory could not be read ({type(exc).__name__})",
        }
    with args.github_output.open("a", encoding="utf-8") as output:
        for key, value in target.items():
            output.write(f"{key}={value}\n")
    if target["ready"] != "true":
        print(f"::warning::E2E Nightly BLOCKED: {target['reason']}")
    else:
        print(f"E2E Nightly admitted Issue #{target['issue']} route {target['route']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
