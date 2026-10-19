"""Summarise a #784 run directory into markdown tables.

    python3 -m scripts.session_experiment.report OUT [--hit-price 0.1]

`--hit-price` is the price of a cache-hit input token relative to a miss, used for the
"input cost" column (miss + hit-price x hit), in miss-token units. Output tokens include
reasoning.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean
from typing import Any

from scripts.session_experiment.common import GRADES

ARMS = ("resume", "fresh", "handoff")


def load(out: Path) -> list[dict[str, Any]]:
    """Every recorded run in the directory."""
    rows: list[dict[str, Any]] = []
    for path in sorted(out.glob("*/results.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                break  # a lane is mid-append or was killed; its last line is incomplete
    return rows


def _cost(row: dict[str, Any], hit_price: float) -> float:
    return float(row["input_miss"] + hit_price * row["cache_read"])


def by_grade(rows: list[dict[str, Any]], hit_price: float) -> str:
    """One row per grade and arm: success and mean cost per run."""
    cells: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if row["kind"] == "followup":
            cells[(row["grade"], row["arm"])].append(row)
    head = (
        "| grade | arm | n | success | input miss | cache hit | input cost | output | steps "
        "| tool calls | wall s |\n|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"
    )
    lines = [head]
    for grade in GRADES:
        for arm in ARMS:
            got = cells.get((grade, arm), [])
            if not got:
                continue
            ok = sum(r["ok"] for r in got)
            lines.append(
                f"| {grade} | {arm} | {len(got)} | {ok}/{len(got)} "
                f"| {mean(r['input_miss'] for r in got):,.0f} "
                f"| {mean(r['cache_read'] for r in got):,.0f} "
                f"| {mean(_cost(r, hit_price) for r in got):,.0f} "
                f"| {mean(r['output'] + r['reasoning'] for r in got):,.0f} "
                f"| {mean(r['steps'] for r in got):.1f} | {mean(r['tools'] for r in got):.1f} "
                f"| {mean(r['wall_s'] for r in got):.0f} |"
            )
    return "\n".join(lines)


def paired(rows: list[dict[str, Any]], hit_price: float) -> str:
    """Resume and handoff against fresh, paired on (lane, grade, rep)."""
    runs = {(r["lane"], r["grade"], r["rep"], r["arm"]): r for r in rows if r["kind"] == "followup"}
    head = (
        "| grade | arm vs fresh | pairs | success (arm / fresh) | input cost ratio "
        "| tool calls delta | wall delta s |\n|---|---|---:|---:|---:|---:|---:|"
    )
    lines = [head]
    for grade in GRADES:
        for arm in ("resume", "handoff"):
            pairs = [
                (r, runs[(lane, g, rep, "fresh")])
                for (lane, g, rep, a), r in runs.items()
                if g == grade and a == arm and (lane, g, rep, "fresh") in runs
            ]
            if not pairs:
                continue
            ratio = sum(_cost(a, hit_price) for a, _ in pairs) / max(
                1.0, sum(_cost(f, hit_price) for _, f in pairs)
            )
            lines.append(
                f"| {grade} | {arm} | {len(pairs)} "
                f"| {sum(a['ok'] for a, _ in pairs)} / {sum(f['ok'] for _, f in pairs)} "
                f"| {ratio:.2f} | {mean(a['tools'] - f['tools'] for a, f in pairs):+.1f} "
                f"| {mean(a['wall_s'] - f['wall_s'] for a, f in pairs):+.0f} |"
            )
    return "\n".join(lines)


def by_lane(rows: list[dict[str, Any]]) -> str:
    """Success per lane and arm, with the seed and handoff note."""
    lanes = sorted({r["lane"] for r in rows})
    head = "| lane | seed ok | note tokens (miss/hit/out) | " + " | ".join(ARMS) + " |"
    lines = [head, "|---|---|---|" + "---:|" * len(ARMS)]
    for lane in lanes:
        mine = [r for r in rows if r["lane"] == lane]
        seed = next((r for r in mine if r["kind"] == "seed"), None)
        note = next((r for r in mine if r["kind"] == "handoff_note"), None)
        cells = []
        for arm in ARMS:
            got = [r for r in mine if r["kind"] == "followup" and r["arm"] == arm]
            cells.append(f"{sum(r['ok'] for r in got)}/{len(got)}")
        note_cell = (
            f"{note['input_miss']:,}/{note['cache_read']:,}/{note['output']:,}" if note else "-"
        )
        lines.append(
            f"| {lane} | {seed['ok'] if seed else '-'} | {note_cell} | " + " | ".join(cells) + " |"
        )
    return "\n".join(lines)


def failures(rows: list[dict[str, Any]]) -> str:
    """Why each failed follow-up failed."""
    bad = [r for r in rows if r["kind"] == "followup" and not r["ok"]]
    return "\n".join(
        f"- {r['lane']} {r['grade']} {r['arm']} r{r['rep']}: {r['why'] or r['errors'][:1]}"
        for r in bad
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--hit-price", type=float, default=0.1)
    args = parser.parse_args()
    rows = load(args.out)
    print(f"## By relevance grade (input cost = miss + {args.hit_price} x hit)\n")
    print(by_grade(rows, args.hit_price))
    print("\n## Paired against fresh\n")
    print(paired(rows, args.hit_price))
    print("\n## By lane\n")
    print(by_lane(rows))
    print("\n## Failed follow-ups\n")
    print(failures(rows) or "none")


if __name__ == "__main__":
    main()
