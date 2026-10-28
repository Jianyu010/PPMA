"""Report the separate real-app Nightly E2E lane, never promoting synthetic tests (#1708).

This is an evidence *classifier*, not a connector executor. In today's Nightly its
receipt input and trusted-producer attestation are intentionally absent: the lane
reports NOT_RUN or BLOCKED, never PASS. #988 must first provision a trusted-main
real-app executor and bind its receipt to this exact run. A JSON document alone is
not authentication; the trusted-producer flag is reserved for that future wiring.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Literal, TypedDict

Status = Literal["PASS", "FAIL", "BLOCKED", "NOT_RUN", "STALE"]
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}\Z")
_SHA = re.compile(r"[a-f0-9]{40}\Z")
_MAX_CASES = 64
_PRODUCER = "trusted-main-nightly-real-app-executor"
_OBS_PROBE_REASONS = {
    "vault_unconfigured": "set LIVE_APP_E2E_OBSIDIAN_VAULT on the Nightly runner",
    "vault_not_absolute": "configure an absolute test Vault path",
    "vault_missing": "provision an accessible Obsidian test Vault with .obsidian/",
    "vault_symlink": "make the test Vault itself a real directory, not a symlink",
    "vault_not_marked": "authorize a dedicated test Vault with its marker file",
    "obsidian_not_installed": (
        "install Obsidian on the Nightly runner or set LIVE_APP_E2E_OBSIDIAN_BIN to its path"
    ),
    "gui_unavailable": "provide a graphical Obsidian session on the Nightly runner",
    "gui_not_in_environment": ("export DISPLAY/WAYLAND_DISPLAY into the Nightly runner service"),
    "prerequisites_present": "provide verified real app event, command, ACK and readback",
}
_NO_RECEIPT = "No authenticated external connector/app receipt was produced by Nightly"
"""The one refusal a runner preflight may explain: the receipt is missing (#1708)."""
_REQUIRED_PROOF = (
    "connector_id",
    "app_id",
    "app_version",
    "external_event_id",
    "ppma_command_id",
    "app_ack_id",
    "app_readback_id",
)


class Report(TypedDict):
    lane: Literal["live-app-e2e"]
    status: Status
    reason: str
    tested_sha: str
    run_id: str
    attempt: str
    runner: str
    source: Literal["external-app-evidence-required"]
    executed: int
    passed: int
    failed: int
    pass_rate_pct: float | None
    scenario_ids: list[str]
    receipt_sha256: str | None


def _id(value: Any) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _blocked(result: Report, reason: str, status: Status = "BLOCKED") -> Report:
    result["status"] = status
    result["reason"] = reason
    return result


def evaluate(
    *,
    enabled: bool,
    sha: str,
    run_id: str,
    attempt: str,
    runner: str,
    receipt: Any = None,
    trusted_producer: bool = False,
) -> Report:
    """Classify exact-run external app proof; empty/fake/stale cannot become green.

    A future trusted Nightly executor must set trusted_producer only *after*
    checking the origin of an independently collected app receipt. This script
    cannot authenticate the origin of caller-supplied JSON on its own.
    """
    result: Report = {
        "lane": "live-app-e2e",
        "status": "NOT_RUN",
        "reason": "No authorized real-app execution; synthetic live-model is a separate lane",
        "tested_sha": sha,
        "run_id": run_id,
        "attempt": attempt,
        "runner": runner,
        "source": "external-app-evidence-required",
        "executed": 0,
        "passed": 0,
        "failed": 0,
        "pass_rate_pct": None,
        "scenario_ids": [],
        "receipt_sha256": None,
    }
    if not enabled:
        return result
    if not _SHA.fullmatch(sha) or not run_id.isdecimal() or not attempt.isdecimal():
        return _blocked(result, "The trusted Nightly run identity is invalid")
    if not _id(runner):
        return _blocked(result, "The execution runner identity is missing or invalid")
    if receipt is None:
        return _blocked(result, _NO_RECEIPT)
    if not isinstance(receipt, dict):
        return _blocked(result, "Malformed real-app evidence envelope")
    if receipt.get("tested_sha") != sha:
        return _blocked(result, "App evidence SHA differs from this Nightly", "STALE")
    if receipt.get("run_id") != run_id or receipt.get("attempt") != attempt:
        return _blocked(result, "App evidence belongs to another run or attempt", "STALE")
    if receipt.get("runner") != runner:
        return _blocked(result, "App evidence runner identity differs", "STALE")
    if not trusted_producer:
        return _blocked(result, "A JSON claim is not authenticated real-app execution evidence")
    if receipt.get("producer") != _PRODUCER:
        return _blocked(result, "The evidence producer is not a real-app executor")

    cases = receipt.get("cases")
    if not isinstance(cases, list) or not 1 <= len(cases) <= _MAX_CASES:
        return _blocked(result, "At least one bounded real-app scenario is required")
    ids: set[str] = set()
    passed = failed = 0
    for case in cases:
        if not isinstance(case, dict) or not _id(case.get("scenario_id")):
            return _blocked(result, "Malformed real-app scenario identity")
        scenario_id: str = case["scenario_id"]
        if scenario_id in ids:
            return _blocked(result, "Duplicate scenario identity in real-app evidence")
        ids.add(scenario_id)
        if (
            case.get("origin") != "external-app"
            or case.get("synthetic") is not False
            or case.get("replay") is not False
            or case.get("mock_core") is not False
        ):
            return _blocked(result, "Fake, replayed or simulated-Core evidence is not real-app E2E")
        if not all(_id(case.get(field)) for field in _REQUIRED_PROOF):
            return _blocked(result, "External event, command, app ACK and readback are required")
        if case["app_ack_id"] == case["app_readback_id"]:
            return _blocked(result, "An app ACK is not independent read-after-write verification")
        if case.get("app_effect") != "observed":
            return _blocked(result, "No actual app-side effect was observed")
        if case.get("result") == "PASS":
            passed += 1
        elif case.get("result") == "FAIL":
            failed += 1
        else:
            return _blocked(result, "An unexecuted/skipped scenario is not app evidence")
    result["status"] = "FAIL" if failed else "PASS"
    result["reason"] = "Real-app receipts structurally complete; trusted executor attested"
    result["executed"] = len(cases)
    result["passed"] = passed
    result["failed"] = failed
    result["pass_rate_pct"] = round(100.0 * passed / len(cases), 1)
    result["scenario_ids"] = sorted(ids)
    # Digest binds the exact trusted-executor bytes but does not itself prove their authenticity.
    result["receipt_sha256"] = hashlib.sha256(
        json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return result


def render_summary(result: Report) -> str:
    rate = (
        f"{result['passed']}/{result['executed']} ({result['pass_rate_pct']:.1f}%)"
        if result["pass_rate_pct"] is not None
        else "N/A (0 verified real-app scenarios)"
    )
    return (
        "## Live-app E2E (external connector, advisory)\n\n"
        f"**Evidence:** {result['status']}\n\n"
        f"**Verified pass rate:** {rate}\n\n"
        f"**Reason:** {result['reason']}\n\n"
        f"**SHA:** `{result['tested_sha']}`; run "
        f"`{result['run_id']}/{result['attempt']}`; runner `{result['runner']}`.\n\n"
        "This is not the synthetic live-model lane or a release/Issue-closure gate.\n"
    )


def _explain_probe_blocker(result: Report, path: Path | None) -> None:
    """Add a *blocking* runner diagnosis; no probe can grant real-app PASS.

    Only the missing-receipt refusal is the runner's to explain. A BLOCKED for another reason (a
    malformed run identity, a malformed evidence envelope) is a defect in this lane's own wiring,
    and replacing it with a preflight hint would hide it (#1708 review)."""
    if path is None or result["status"] != "BLOCKED" or result["reason"] != _NO_RECEIPT:
        return
    try:
        candidate = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        result["reason"] = "Obsidian runner preflight unavailable or malformed"
        return
    if not isinstance(candidate, dict) or candidate.get("app") != "obsidian":
        result["reason"] = "Obsidian runner preflight unavailable or malformed"
        return
    if candidate.get("real_app_execution_verified") is not False:
        result["reason"] = "Obsidian preflight cannot attest real execution"
        return
    code = candidate.get("code")
    reason = _OBS_PROBE_REASONS.get(code) if isinstance(code, str) else None
    result["reason"] = (
        f"Obsidian Nightly: {reason}; no real-app receipt was produced"
        if reason
        else "Obsidian runner preflight unavailable or malformed"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enabled", choices=("true", "false"), default="false")
    parser.add_argument("--sha", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--attempt", required=True)
    parser.add_argument("--runner", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--summary", type=Path, required=True)
    parser.add_argument("--obsidian-preflight", type=Path)
    # Deliberately no receipt/trusted-producer CLI flag yet: an arbitrary file or
    # manual workflow input cannot impersonate a future #988 trusted app executor.
    args = parser.parse_args()
    result = evaluate(
        enabled=args.enabled == "true",
        sha=args.sha,
        run_id=args.run_id,
        attempt=args.attempt,
        runner=args.runner,
    )
    if args.enabled == "true":
        _explain_probe_blocker(result, args.obsidian_preflight)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    with args.summary.open("a", encoding="utf-8") as stream:
        stream.write(render_summary(result))
    print(f"live-app-e2e: {result['status']} ({result['reason']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
