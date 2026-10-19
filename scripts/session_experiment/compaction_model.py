"""Analytic compaction-threshold model for Worker transcripts (#786; no model calls).

Question: which compaction threshold T — a transcript's size as a multiple of its base B
— minimises a Worker's cost per input, and how does the answer move with p, the
probability that an input arrives within the prefix-cache lifetime?

Deterministic expectation over n inputs (assumptions in out786/compaction/REPORT.md):

- The transcript starts at B + NOTE tokens (base render + handoff note) and grows by a
  delta block of d tokens per input (deltas + input + report + verdict).
- An input is a cache hit with probability p: cost d + HIT * S (S = size before it);
  with probability 1 - p the cache has expired and the whole prompt is a miss: S + d.
  So E[cost] = d + (1 - 0.9 p) * S.
- Past T * B (checked after each input) the transcript is compacted: one full miss of
  the new base + note (B + NOTE), and the transcript restarts at B + NOTE.  T = never
  never compacts.  `call=False` is the variant where compaction needs no model call:
  then the next input meets an uncached new base instead.
- Fresh (no Worker transcript): every input costs B + NOTE + d, all miss.
- Cost metric everywhere: cost = uncached + 0.1 * cached tokens.

Usage:

    python3 -m scripts.session_experiment.compaction_model --n 200 --out OUT.json
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

NOTE = 300
HIT = 0.1
BASES = (3000, 8000, 20000)
BLOCKS = (150, 300, 800)
PROBS = (1.0, 0.8, 0.5, 0.2, 0.0)
THRESHOLDS: tuple[float | None, ...] = (1.5, 2.0, 3.0, 4.0, 6.0, 8.0, 16.0, None)
FRESH_QUESTION = 100  # a fresh call sends only the question, not the whole delta block


def expected(
    B: int, d: int, p: float, T: float | None, n: int, call: bool = True
) -> dict[str, Any]:
    """Expected cost over n inputs; the cache expiry is independent per input."""
    size = B + NOTE
    q = 1 - (1 - HIT) * p
    total = 0.0
    last = 0.0
    compactions = 0
    virgin = False  # a new base no call has sent yet (compaction without a call)
    for _ in range(n):
        if virgin:
            last = size + d  # nothing is cached: the new base was never sent
            virgin = False
        else:
            last = d + q * size
        total += last
        size += d
        if T is not None and size >= T * B:
            compactions += 1
            size = B + NOTE
            if call:
                total += B + NOTE  # the compaction call is one full miss of base + note
                last += B + NOTE
            else:
                virgin = True
    return {
        "per_input": round(total / n, 1),
        "marginal_last": round(last, 1),
        "compactions": compactions,
    }


def t_star(B: int, d: int, p: float) -> float:
    """The steady-state closed-form minimiser (derivation in out786/compaction/REPORT.md)."""
    q = 1 - (1 - HIT) * p
    return 1 + math.sqrt(2 * d * (B + NOTE) / (q * B * B))


def _rows(B: int, d: int, p: float, n: int, call: bool = True) -> list[dict[str, Any]]:
    rows = []
    for T in THRESHOLDS:
        row: dict[str, Any] = expected(B, d, p, T, n, call)
        row["T"] = "never" if T is None else T
        rows.append(row)
    return rows


def combo(B: int, d: int, p: float, n: int) -> dict[str, Any]:
    rows = _rows(B, d, p, n)
    best = min(rows, key=lambda r: r["per_input"])
    fresh = B + NOTE + d
    return {
        "B": B,
        "d": d,
        "p": p,
        "q": round(1 - (1 - HIT) * p, 3),
        "t_star": round(t_star(B, d, p), 2),
        "rows": rows,
        "argmin_T": best["T"],
        "argmin_per_input": best["per_input"],
        "fresh_per_input": fresh,
        "fresh_lean_per_input": B + NOTE + FRESH_QUESTION,
        "fresh_beats_every_T": fresh < best["per_input"],
    }


def run(n: int, out: Path) -> list[dict[str, Any]]:
    combos = [combo(B, d, p, n) for B in BASES for d in BLOCKS for p in PROBS]
    sens = []
    for p in PROBS:
        for call in (True, False):
            rows = _rows(8000, 300, p, n, call)
            best = min(rows, key=lambda r: r["per_input"])
            sens.append(
                {
                    "B": 8000,
                    "d": 300,
                    "p": p,
                    "compaction_call": call,
                    "rows": rows,
                    "argmin_T": best["T"],
                    "argmin_per_input": best["per_input"],
                }
            )
    payload = {
        "n_inputs": n,
        "note_tokens": NOTE,
        "hit_price": HIT,
        "thresholds": ["never" if t is None else t for t in THRESHOLDS],
        "combos": combos,
        "sensitivity_compaction_call": sens,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=1) + "\n", encoding="utf-8")
    return combos


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--n", type=int, default=200, help="inputs on the horizon")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    combos = run(args.n, args.out)
    print(f"cost per input over {args.n} inputs; fresh = B+note+d, all miss")
    print(
        f"{'B':>6} {'d':>4} {'p':>4} {'argminT':>7} {'@argmin':>8} {'fresh':>7} "
        f"{'t*':>5} {'fresh wins':>10}"
    )
    for c in combos:
        print(
            f"{c['B']:>6} {c['d']:>4} {c['p']:>4} {str(c['argmin_T']):>7} "
            f"{c['argmin_per_input']:>8} {c['fresh_per_input']:>7} {c['t_star']:>5} "
            f"{'YES' if c['fresh_beats_every_T'] else '':>10}"
        )
    for want in ((8000, 300, 1.0), (8000, 300, 0.5), (8000, 300, 0.0)):
        c = next(x for x in combos if (x["B"], x["d"], x["p"]) == want)
        curve = "  ".join(f"{r['T']}:{r['per_input']}" for r in c["rows"])
        print(f"\ncurve B=8000 d=300 p={c['p']}: {curve}")
        never = next(r for r in c["rows"] if r["T"] == "never")
        print(f"  never: per-input {never['per_input']}, 200th input {never['marginal_last']}")


if __name__ == "__main__":
    main()
