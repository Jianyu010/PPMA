"""Execute Missions in-suite reservoir cases alongside the generic live-only cadence runner.

Each entrypoint owns setup/steps and reads committed state. The adapter evaluates the manifest's
missions predicates on those exported observations; missing observations, skipped tests and
pytest failures cannot pass. This diagnostic report is not generic cadence/release evidence.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from tests.scenarios.schema import Case, _entrypoint_file, load_reservoir

SCENARIOS = {
    "missions-lifecycle-control",
    "missions-dispatch-kinds",
    "missions-delegation",
    "workers-lifecycle",
}


def predicate_matches(observation: dict[str, Any], predicate: dict[str, Any]) -> bool:
    """Compare a manifest predicate with actual exported state; missing is never null."""
    if set(predicate) != {"missions"}:
        raise ValueError("Missions in-suite adapter supports only missions predicates")
    rule = predicate["missions"]
    value: Any = observation
    for part in rule["path"].split("."):
        if not isinstance(value, dict) or part not in value:
            return False
        value = value[part]
    expected = rule["value"]
    if isinstance(expected, str) and expected.startswith("~"):
        return isinstance(value, str) and re.search(expected[1:], value) is not None
    return type(value) is type(expected) and value == expected


def junit_passed(path: Path) -> bool:
    """An entrypoint must execute assertions, not skip or collect zero tests."""
    try:
        root = ET.parse(path).getroot()
        suites = list(root.iter("testsuite"))
        return (
            bool(suites)
            and sum(int(s.get("tests", "0")) for s in suites) > 0
            and all(
                int(s.get(field, "0")) == 0
                for s in suites
                for field in ("failures", "errors", "skipped")
            )
        )
    except (OSError, ET.ParseError, ValueError):
        return False


def execute(case: Case, directory: Path, *, live: bool) -> dict[str, Any]:
    """Run exactly the manifest entrypoint with an empty evidence directory and wall cap.

    ``exist_ok=True`` accepts a pre-created empty directory (the runner's attempt root layout);
    a populated directory is refused, never overwritten, so a rerun can never score itself
    against a previous attempt's stale ``missions.json`` (#2040 F7).
    """
    directory.mkdir(parents=True, exist_ok=True)
    if any(directory.iterdir()):
        raise FileExistsError(f"evidence directory is not empty: {directory}")
    entrypoint = case.setup["pytest_entrypoint"]
    if not isinstance(entrypoint, str):
        raise ValueError("missing pytest entrypoint")
    _entrypoint_file(Path(__file__).resolve().parents[2], entrypoint)
    observation = directory / "missions.json"
    allowed = {
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "HOME",
        "USERPROFILE",
        "TEMP",
        "TMP",
        "TMPDIR",
        "VIRTUAL_ENV",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "NODE_OPTIONS",
    }
    if live:
        allowed |= {
            "PPMA_LIVE_AGENT",
            "PPMA_LLM_BASE_URL",
            "PPMA_LLM_MODEL",
            "PPMA_AGENT_MODEL",
            "PPMA_AGENT_TIMEOUT",
            "PPMA_LLM_API_KEY",
            "OPENAI_API_KEY",
        }
    env = {key: value for key, value in os.environ.items() if key in allowed}
    if os.name == "nt" and "USERPROFILE" not in env and "HOME" in env:
        # Generic workers isolate HOME; pathlib on Windows requires USERPROFILE instead.
        env["USERPROFILE"] = env["HOME"]
    env.update(
        PPMA_MISSIONS="on",
        PPMA_MISSIONS_OBSERVATION=str(observation.resolve()),
        PPMA_LIVE_MAX_CALLS=str(case.budget.calls),
        PYTHONUTF8="1",
        PYTHONPATH=str(Path(__file__).resolve().parents[2]),
    )
    if not live:
        env["PPMA_AGENT_SANDBOX"] = "off"
    command = [
        sys.executable,
        "-m",
        "pytest",
        entrypoint,
        "-q",
        "--tb=short",
        "-m",
        "live" if live else "not live",
        "--override-ini",
        "addopts=",
        f"--junitxml={directory / 'junit.xml'}",
        f"--basetemp={directory / 'tmp'}",
    ]
    with (directory / "pytest.log").open("w", encoding="utf-8") as log:
        try:
            process = subprocess.Popen(
                command,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=os.name == "posix",
            )
            returncode = process.wait(timeout=case.budget.minutes * 60)
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
            process.wait(timeout=10)
            return {"verdict": "FAIL", "reason": "entrypoint_timeout"}
    if returncode or not junit_passed(directory / "junit.xml"):
        if (observation.parent / (observation.name + ".rate_limited")).exists():
            # Infrastructure, not code: the gateway's 429 stopped the only ask (#1284).
            return {"verdict": "BLOCKED", "reason": "model_gateway_rate_limited"}
        return {"verdict": "FAIL", "reason": "entrypoint_failed_or_skipped"}
    try:
        facts = json.loads(observation.read_text(encoding="utf-8"))
        if not isinstance(facts, dict):
            raise ValueError("observation must be an object")
        matched = [predicate_matches(facts, p) for p in case.predicates]
    except (OSError, ValueError, TypeError, KeyError):
        return {"verdict": "FAIL", "reason": "missing_or_invalid_observation"}
    return {
        "verdict": "PASS" if all(matched) else "FAIL",
        "predicates": matched,
        "observation": facts,
    }


def run(case: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Compatibility receipt for main's isolated generic case_worker entrypoint contract.

    Every attempt exports the evidence its assertions used: when the runner gives an attempt
    directory, the entrypoint's own files — ``missions.json`` observation, ``junit.xml`` and
    ``pytest.log`` — are written there, so the attempt can be audited against its verdict
    instead of trusting a boolean receipt (#2040). A directory that already holds evidence is
    never reused: the run stays isolated in a temporary directory so stale files cannot pass
    for this attempt's. Without a directory, a temporary one stands in.
    """
    parsed = Case.model_validate(case)
    backend = context["backend"]
    required_calls = 0 if backend == "fake" else parsed.budget.calls
    if backend not in parsed.backends or context["max_calls"] < required_calls:
        raise ValueError("inapplicable backend or insufficient call budget")
    if backend != "fake":
        os.environ["PPMA_LIVE_AGENT"] = "claude-code" if backend == "claude-code" else "openai"

    def isolated() -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="missions-suite-") as directory:
            return execute(parsed, Path(directory) / "case", live=backend != "fake")

    artifact_dir = context.get("artifact_dir")
    if isinstance(artifact_dir, str) and artifact_dir:
        target = Path(artifact_dir)
        if target.exists() and any(target.iterdir()):
            # A populated directory holds some other attempt's evidence; reusing it would
            # record this verdict against files it did not write (#2040 F2).
            result = isolated()
        else:
            result = execute(parsed, target, live=backend != "fake")
    else:
        result = isolated()
    passed = result["verdict"] == "PASS"
    return {
        "steps": [passed] * len(parsed.steps),
        "predicates": result.get("predicates", [False] * len(parsed.predicates)),
        "hard_invariants": passed,
        "calls_used": result.get("observation", {}).get("real_mission_calls", 0),
    }


def main(argv: list[str] | None = None) -> int:
    """Select explicit fake nightly or real weekly cases; fail closed on an empty selection."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tier", choices=("nightly", "weekly"), default="nightly")
    parser.add_argument(
        "--backend", choices=("fake", "openai-compat", "claude-code"), default="fake"
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    live = args.backend != "fake"
    if live and args.tier != "weekly":
        parser.error("live Missions cases run at weekly tier only")
    args.output.mkdir(parents=True, exist_ok=True)
    rows = []
    for scenario, cases in load_reservoir(Path(__file__).parent):
        if scenario.id not in SCENARIOS:
            continue
        for case, digest in cases:
            if (
                case.status == "retired"
                or case.implementation != "in-suite"
                or case.tier != args.tier
                or args.backend not in case.backends
                or "linux" not in case.platforms
            ):
                continue
            identity = f"{scenario.id}/{case.id}"
            result = execute(case, args.output / case.id, live=live)
            rows.append({"case": identity, "case_hash": digest, **result})
            print(f"{identity}: {result['verdict']}", flush=True)
    sha = (
        os.environ.get("CANDIDATE_SHA")
        or os.environ.get("GITHUB_SHA")
        or subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    )
    report = {
        "sha": sha,
        "tier": args.tier,
        "backend": args.backend,
        "platform": sys.platform,
        "missions": "on",
        "cases": rows,
        "evidence_kind": "in-suite diagnostic, not release attestation",
    }
    (args.output / "run.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0 if rows and all(row["verdict"] == "PASS" for row in rows) else 1  # BLOCKED is not PASS


if __name__ == "__main__":
    raise SystemExit(main())
