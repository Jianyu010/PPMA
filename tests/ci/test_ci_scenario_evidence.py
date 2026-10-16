"""Fail-closed mutation tests for paired S1+S2 runtime evidence."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_scenario_evidence as evidence_gate
from scripts.ci_scenario_evidence import validate

PPMA = "a" * 40
SUITE = "b" * 40
ENTRIES: list[dict[str, Any]] = [
    {
        "kind": "command",
        "command_id": "c1",
        "at": "2026-10-13T06:00:00Z",
        "target": "calendar",
        "type": "calendar.add_block",
        "args": {"title": "Run"},
        "expires_at": "2026-10-14T06:00:00Z",
        "confidence": 0.95,
    },
    {
        "kind": "outcome",
        "command_id": "c1",
        "command_type": "calendar.add_block",
        "status": "executed",
        "path": "auto",
        "result": {"id": "block-1"},
    },
]
TRACE = {
    "commands": [
        {
            key: ENTRIES[0][key]
            for key in ("at", "target", "type", "args", "expires_at", "confidence")
        }
    ],
    "outcomes": [[0, "calendar.add_block", "executed", "auto", '{"id": "block-1"}']],
    "dispatches": [],
    "decisions": [],
    "memory": [],
}


@pytest.fixture
def evidence(tmp_path: Path) -> tuple[Path, Path]:
    out = tmp_path / "artifacts"
    take = out / "take-1"
    take.mkdir(parents=True)
    mark = chr(96)
    (out / "summary.md").write_text(
        "## Scenario gate: s1+s2, 1 take(s)\n"
        f"PPMA {mark}{PPMA[:12]}{mark} with suite {mark}{SUITE[:12]}{mark}\n"
        "**Result: pass**\n"
    )
    (take / "ledger.json").write_text(json.dumps({"entries": ENTRIES}))
    (take / "trace.json").write_text(json.dumps(TRACE))
    (take / "director.log").write_text("played\n")
    golden = tmp_path / "s1+s2.json"
    golden.write_text(json.dumps({"version": 2, "scenario": "s1+s2", "trace": TRACE}))
    return out, golden


def test_valid_e2e_evidence_is_accepted(evidence: tuple[Path, Path]) -> None:
    out, golden = evidence
    assert validate(out, golden, PPMA, SUITE, 1) == []


def test_unknown_trace_version_is_not_silently_accepted(evidence: tuple[Path, Path]) -> None:
    out, golden = evidence
    document = json.loads(golden.read_text())
    document["version"] = 3
    golden.write_text(json.dumps(document))
    assert validate(out, golden, PPMA, SUITE, 1) == [
        "unsupported scenario trace version; expected version 2"
    ]


@pytest.mark.parametrize(
    "field",
    [
        "target",
        "type",
        "args",
        "confidence",
        "expires_at",
        "status",
        "result",
    ],
)
def test_same_count_ledger_semantic_tampering_is_rejected(
    evidence: tuple[Path, Path],
    field: str,
) -> None:
    out, golden = evidence
    path = out / "take-1/ledger.json"
    document = json.loads(path.read_text())
    values = {
        "target": "mail",
        "type": "mail.send",
        "args": {"title": "Tampered"},
        "confidence": True,
        "expires_at": "2026-10-15T00:00:00Z",
        "status": "failed",
        "result": {"id": "different"},
    }
    document["entries"][1 if field in {"status", "result"} else 0][field] = values[field]
    path.write_text(json.dumps(document))
    assert validate(out, golden, PPMA, SUITE, 1)


def test_reconstruction_keeps_decisions_dispatches_and_memory_multiset() -> None:
    entries = [
        *ENTRIES,
        {"kind": "decision", "at": "now", "activation": "update_state"},
        {"kind": "decision", "at": "now", "activation": "noop", "rationale": "quiet"},
        {"kind": "dispatch", "at": "now", "title": "Review", "status": "completed"},
        {"kind": "memory", "view": "about_me", "op": "added", "text": "z"},
        {"kind": "memory", "view": "about_me", "op": "added", "text": "a"},
    ]
    trace = evidence_gate.extract_trace(entries)
    assert trace["decisions"] == [{"at": "now", "activation": "noop", "rationale": "quiet"}]
    assert trace["dispatches"] == [{"at": "now", "title": "Review", "status": "completed"}]
    assert trace["memory"] == [["about_me", "added", "a"], ["about_me", "added", "z"]]


@pytest.mark.parametrize("mutation", ["command_id", "outcome_id", "nan", "mixed_memory"])
def test_malformed_ledger_is_rejected_without_crashing(
    evidence: tuple[Path, Path],
    mutation: str,
) -> None:
    out, golden = evidence
    path = out / "take-1/ledger.json"
    document = json.loads(path.read_text())
    entries = document["entries"]
    if mutation == "command_id":
        entries[0]["command_id"] = []
    elif mutation == "outcome_id":
        entries[1]["command_id"] = {}
    elif mutation == "nan":
        entries[0]["confidence"] = float("nan")
    else:
        entries.extend([{"kind": "memory", "view": "about_me"}, {"kind": "memory", "view": 1}])
    path.write_text(json.dumps(document))
    assert validate(out, golden, PPMA, SUITE, 1)


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_summary",
        "failed_summary",
        "wrong_pair",
        "missing_take",
        "missing_ledger",
        "missing_trace",
        "missing_director",
        "empty_ledger",
        "missing_outcome",
        "duplicate_outcome",
        "orphan_outcome",
        "duplicate_command",
        "trace_drift",
        "trace_count",
        "missing_golden",
        "zero_repeat",
        "bad_sha",
        "wrong_repeat",
    ],
)
def test_missing_or_forged_e2e_evidence_fails(evidence: tuple[Path, Path], mutation: str) -> None:
    out, golden = evidence
    take = out / "take-1"
    ppma, repeat = PPMA, 1
    if mutation == "missing_summary":
        (out / "summary.md").unlink()
    elif mutation == "failed_summary":
        p = out / "summary.md"
        p.write_text(p.read_text().replace("pass**", "FAIL**"))
    elif mutation == "wrong_pair":
        p = out / "summary.md"
        p.write_text(p.read_text().replace(PPMA[:12], "0" * 12))
    elif mutation == "missing_take":
        for p in take.iterdir():
            p.unlink()
        take.rmdir()
    elif mutation == "missing_ledger":
        (take / "ledger.json").unlink()
    elif mutation == "missing_trace":
        (take / "trace.json").unlink()
    elif mutation == "missing_director":
        (take / "director.log").unlink()
    elif mutation in {
        "empty_ledger",
        "missing_outcome",
        "duplicate_outcome",
        "orphan_outcome",
        "duplicate_command",
    }:
        p = take / "ledger.json"
        entries = json.loads(p.read_text())["entries"]
        if mutation == "empty_ledger":
            entries = []
        elif mutation == "missing_outcome":
            entries.pop()
        elif mutation == "duplicate_outcome":
            entries.append(dict(entries[-1]))
        elif mutation == "orphan_outcome":
            entries[-1]["command_id"] = "elsewhere"
        else:
            entries.append(dict(entries[0]))
        p.write_text(json.dumps({"entries": entries}))
    elif mutation == "trace_drift":
        (take / "trace.json").write_text(json.dumps({"commands": []}))
    elif mutation == "trace_count":
        p = take / "trace.json"
        p.write_text(json.dumps({"commands": [], "outcomes": TRACE["outcomes"]}))
        golden.write_text(
            json.dumps({"version": 2, "scenario": "s1+s2", "trace": json.loads(p.read_text())})
        )
    elif mutation == "missing_golden":
        golden.unlink()
    elif mutation == "zero_repeat":
        repeat = 0
    elif mutation == "bad_sha":
        ppma = "main"
    else:
        repeat = 2
    assert validate(out, golden, ppma, SUITE, repeat)


def test_golden_without_expected_commands_rejected(evidence: tuple[Path, Path]) -> None:
    out, golden = evidence
    golden.write_text(json.dumps({"version": 2, "scenario": "s1+s2", "trace": {"commands": []}}))
    assert validate(out, golden, PPMA, SUITE, 1)


def test_evidence_receipt_records_actual_pair_and_golden_digest(
    evidence: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out, golden = evidence
    monkeypatch.setattr(evidence_gate, "_head", lambda p: PPMA if p.name == "ppma" else SUITE)
    assert (
        evidence_gate.main(
            [
                "--ppma-dir",
                str(tmp_path / "ppma"),
                "--suite-dir",
                str(tmp_path / "suite"),
                "--out",
                str(out),
                "--golden",
                str(golden),
                "--repeat",
                "1",
            ]
        )
        == 0
    )
    receipt = json.loads((out / "evidence.json").read_text())
    assert receipt["ppma_sha"] == PPMA
    assert receipt["suite_sha"] == SUITE
    assert receipt["repeat"] == 1
    assert len(receipt["golden_sha256"]) == 64


def test_receipt_not_created_for_failed_e2e(
    evidence: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out, golden = evidence
    (out / "evidence.json").write_text('{"stale": true}')
    (out / "take-1" / "ledger.json").unlink()
    monkeypatch.setattr(evidence_gate, "_head", lambda _p: PPMA)
    assert (
        evidence_gate.main(
            [
                "--ppma-dir",
                str(tmp_path / "ppma"),
                "--suite-dir",
                str(tmp_path / "suite"),
                "--out",
                str(out),
                "--golden",
                str(golden),
                "--repeat",
                "1",
            ]
        )
        == 1
    )
    assert not (out / "evidence.json").exists()
