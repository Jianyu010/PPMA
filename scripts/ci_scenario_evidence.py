"""Independently verify paired PPMA/Health Suite HTTP scenario evidence.

The Health Suite runner already checks behaviour invariants and the golden.
This independent post-run gate rejects missing takes, wrong commit pairings,
empty or contradictory ledgers, and artifacts inconsistent with that golden.
It does not claim real-model or production-provider E2E coverage.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def _read_json(path: Path) -> Any:
    with path.open(encoding="utf-8") as stream:
        return json.load(stream)


def _head(path: Path) -> str:
    proc = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "--verify", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def extract_trace(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Reconstruct the pinned version-2 trace from data, never importing suite code.

    This grammar mirrors the public scenario evidence format: command order, outcome and
    memory multisets, dispatches, and non-routine decisions. JSON serialization deliberately
    distinguishes bool from numbers and rejects NaN rather than trusting Python equality.
    """
    commands = [e for e in entries if e.get("kind") == "command"]
    index = {command["command_id"]: i for i, command in enumerate(commands)}
    return {
        "commands": [
            {
                field: command.get(field)
                for field in ("at", "target", "type", "args", "expires_at", "confidence")
            }
            for command in commands
        ],
        "outcomes": sorted(
            [
                index.get(entry.get("command_id"), -1),
                entry.get("command_type"),
                entry.get("status"),
                entry.get("path"),
                json.dumps(entry.get("result"), sort_keys=True, allow_nan=False),
            ]
            for entry in entries
            if entry.get("kind") == "outcome"
        ),
        "dispatches": [
            {field: entry.get(field) for field in ("at", "title", "status")}
            for entry in entries
            if entry.get("kind") == "dispatch"
        ],
        "decisions": [
            {field: entry.get(field) for field in ("at", "activation", "rationale")}
            for entry in entries
            if entry.get("kind") == "decision" and entry.get("activation") != "update_state"
        ],
        "memory": sorted(
            [entry.get("view"), entry.get("op"), entry.get("text")]
            for entry in entries
            if entry.get("kind") == "memory"
        ),
    }


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, allow_nan=False)


def validate(out: Path, golden_path: Path, ppma_sha: str, suite_sha: str, repeat: int) -> list[str]:
    """Check artifacts as data; do not execute or import candidate suite scripts."""
    problems: list[str] = []
    if repeat < 1:
        return ["expected at least one scenario take"]
    if not SHA_RE.fullmatch(ppma_sha) or not SHA_RE.fullmatch(suite_sha):
        return ["both checkout identities must be complete commit SHAs"]
    try:
        golden = _read_json(golden_path)
    except (OSError, ValueError) as exc:
        return [f"missing/invalid golden: {exc}"]
    if not isinstance(golden, dict) or golden.get("scenario") != "s1+s2":
        return ["expected committed S1+S2 golden"]
    if golden.get("version") != 2:
        return ["unsupported scenario trace version; expected version 2"]
    expected = golden.get("trace")
    if not isinstance(expected, dict) or not expected.get("commands"):
        return ["golden has no expected commands"]

    try:
        summary = (out / "summary.md").read_text(encoding="utf-8")
    except OSError as exc:
        return [f"missing scenario summary: {exc}"]
    if f"## Scenario gate: s1+s2, {repeat} take(s)" not in summary:
        problems.append("summary does not attest requested scenario/take count")
    tick = chr(96)
    pair = f"PPMA {tick}{ppma_sha[:12]}{tick} with suite {tick}{suite_sha[:12]}{tick}"
    if pair not in summary:
        problems.append("scenario summary belongs to a different PPMA/suite commit pair")
    if "**Result: pass**" not in summary:
        problems.append("scenario runner did not report success")

    want_dirs = {f"take-{n}" for n in range(1, repeat + 1)}
    got_dirs = {p.name for p in out.glob("take-*") if p.is_dir()}
    if got_dirs != want_dirs:
        problems.append(f"take directories {sorted(got_dirs)} != {sorted(want_dirs)}")

    for n in range(1, repeat + 1):
        take = out / f"take-{n}"
        try:
            ledger = _read_json(take / "ledger.json")
            trace = _read_json(take / "trace.json")
        except (OSError, ValueError) as exc:
            problems.append(f"take {n}: missing/invalid ledger or trace: {exc}")
            continue
        if not (take / "director.log").is_file():
            problems.append(f"take {n}: no director execution log")
        if not isinstance(ledger, dict) or not isinstance(ledger.get("entries"), list):
            problems.append(f"take {n}: malformed ledger entries")
            continue
        entries = ledger["entries"]
        if not all(isinstance(entry, dict) for entry in entries):
            problems.append(f"take {n}: non-object ledger entry")
            continue
        commands = [e for e in entries if e.get("kind") == "command"]
        outcomes = [e for e in entries if e.get("kind") == "outcome"]
        ids = [c.get("command_id") for c in commands]
        if not ids or not all(isinstance(cid, str) and cid for cid in ids):
            problems.append(f"take {n}: empty commands or invalid command IDs")
            continue
        if not all(isinstance(e.get("command_id"), str) for e in outcomes):
            problems.append(f"take {n}: invalid outcome command IDs")
            continue
        counts = Counter(e.get("command_id") for e in outcomes)
        if len(ids) != len(set(ids)):
            problems.append(f"take {n}: duplicate command IDs")
        if set(counts) != set(ids) or any(counts.get(cid) != 1 for cid in ids):
            problems.append(f"take {n}: missing, duplicated or orphaned command outcome")
        try:
            reconstructed = extract_trace(entries)
            if not isinstance(trace, dict) or _canonical(trace) != _canonical(expected):
                problems.append(f"take {n}: trace differs from committed golden")
            if _canonical(reconstructed) != _canonical(trace):
                problems.append(f"take {n}: trace semantics contradict actual ledger")
        except (KeyError, TypeError, ValueError):
            problems.append(f"take {n}: malformed trace semantics")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ppma-dir", type=Path, required=True)
    parser.add_argument("--suite-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--golden", type=Path, required=True)
    parser.add_argument("--repeat", type=int, required=True)
    args = parser.parse_args(argv)
    # Never leave a previous green receipt behind after a failed rerun.
    (args.out / "evidence.json").unlink(missing_ok=True)
    try:
        ppma_sha = _head(args.ppma_dir)
        suite_sha = _head(args.suite_dir)
        problems = validate(args.out, args.golden, ppma_sha, suite_sha, args.repeat)
    except (OSError, subprocess.CalledProcessError) as exc:
        problems = [f"cannot resolve both checked-out SHAs: {exc}"]
    for issue in problems:
        print(f"SCENARIO_EVIDENCE_FAILED: {issue}", file=sys.stderr)
    if problems:
        return 1
    receipt = {
        "scenario": "s1+s2",
        "ppma_sha": ppma_sha,
        "suite_sha": suite_sha,
        "repeat": args.repeat,
        "golden_sha256": hashlib.sha256(args.golden.read_bytes()).hexdigest(),
        "takes": [
            {
                name: hashlib.sha256((args.out / f"take-{n}" / name).read_bytes()).hexdigest()
                for name in ("ledger.json", "trace.json")
            }
            for n in range(1, args.repeat + 1)
        ],
    }
    (args.out / "evidence.json").write_text(
        json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print("SCENARIO_EVIDENCE_PASS: " + json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
