"""Cache-lifetime probe (#786 job `cachelife`): how long a cached prefix survives idle.

Live only: it calls the model through the OpenAI-compatible gateway and spends tokens. Usage,
from the repository root (run detached; the default schedule takes ~3 h 10 m):

    python3 -m scripts.session_experiment.cache_lifetime \\
        --out scripts/session_experiment/out786/cachelife

At t0 the script warms one prefix per cell: 16 gap prefixes (2 per gap; gaps 15, 20, 30, 45,
60, 90, 120, 180 min), one control prefix (re-checked immediately, to prove the probe shape
sees hits) and one refresh-chain prefix (re-used every 9 min for 3 h, to test whether use
keeps extending life). A prefix is a unique nonce message plus two filler messages (~8k tokens
total). Each gap prefix is probed exactly once, at warm-up + its gap: the same three messages
plus one short new question. A probe refreshes the prefix it hits, so a second probe would
measure the probe's own gap, not the one asked. Every call appends one row to
OUT/results.jsonl; OUT/summary.json classifies the probes once the schedule completes.

If the process dies after the warm-ups, `--adopt` rebuilds its prefixes (they are deterministic
in the run nonce) and fires the still-pending schedule; events already overdue fire immediately.

The run's own traffic (the chain and the other probes) doubles as load: each probe row counts
the calls made since its prefix was warmed, so a hit at a long gap is a hit under load.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

from scripts.session_experiment.delta_layers import AREAS, NOUNS, call

Message = dict[str, str]
DEFAULT_GAPS = "15,20,30,45,60,90,120,180"
WARM_MAX_TOKENS = 16
ANSWER_MAX_TOKENS = 32
FULL_HIT = 0.9  # cached >= this share of the warmed base counts as a full hit
FULL_MISS = 0.1  # cached <= this share counts as a miss; between the two is partial
OVERHEAD_TOKENS = 60  # nonce message + part headers, subtracted when sizing the filler


def iso(ts: float) -> str:
    """UTC timestamp for a row."""
    return datetime.fromtimestamp(ts, UTC).isoformat(timespec="seconds")


def classify(ratio: float) -> str:
    """Full hit, partial hit or miss, by cached share of the warmed base."""
    if ratio >= FULL_HIT:
        return "full"
    return "miss" if ratio <= FULL_MISS else "partial"


@dataclass
class Prefix:
    """One cached prefix under test: its messages, its filler facts and its warm-up record."""

    pid: str
    kind: str  # "gap" | "control" | "chain"
    gap_min: float
    messages: list[Message]
    facts: dict[str, str]
    base_tokens: int = 0
    warm_done: float = 0.0  # time.monotonic() of its warm-up reply
    warm_call_no: int = 0
    asked: list[str] = field(default_factory=list)


def build_prefix(run_nonce: str, pid: str, kind: str, gap_min: float, n_lines: int) -> Prefix:
    """A unique nonce message plus two filler messages of `n_lines` fact lines."""
    rng = random.Random(f"{run_nonce}:{pid}")
    facts: dict[str, str] = {}
    lines = []
    for i in range(n_lines):
        area, noun = rng.choice(AREAS), rng.choice(NOUNS)
        key, val = f"{area}.{noun}.{i:04d}", str(rng.randint(100_000, 999_999))
        facts[key] = val
        lines.append(f"{key}: {val}  ({noun} for {area} item {i:04d}, recorded by the {area} app)")
    salt = f"{rng.randrange(2**64):016x}"
    nonce = (
        f"Nonce message for the cache-lifetime run {run_nonce}, prefix {pid}, salt {salt}. "
        "It makes this conversation's cached prefix unique; two messages of filler facts follow."
    )
    half = (len(lines) + 1) // 2
    part1 = (
        "Filler facts, part 1 of 2. Each line is `fact: value`; this is committed memory.\n"
        + "\n".join(lines[:half])
    )
    part2 = "Filler facts, part 2 of 2, continuing the same records.\n" + "\n".join(lines[half:])
    return Prefix(
        pid,
        kind,
        gap_min,
        [
            {"role": "user", "content": nonce},
            {"role": "user", "content": part1},
            {"role": "user", "content": part2},
        ],
        facts,
    )


def question_for(p: Prefix, rng: random.Random, seq: int) -> Message:
    """A short new question about one of this prefix's own filler facts."""
    pool = [k for k in p.facts if k not in p.asked]
    key = rng.choice(pool)
    p.asked.append(key)
    return {
        "role": "user",
        "content": f"Question {seq}: from the filler facts above, what is the value of `{key}`? "
        "Reply with the value only.",
    }


class Runner:
    """One live run: every call is a flushed JSONL row, and the cap is enforced."""

    def __init__(
        self,
        url: str,
        model: str,
        out: Path,
        cap: int,
        run_nonce: str,
        append: bool = False,
        used0: int = 0,
        call_no0: int = 0,
    ) -> None:
        self.url, self.model, self.out = url, model, out
        self.cap, self.run_nonce = cap, run_nonce
        self.fh: IO[str] = (out / "results.jsonl").open("a" if append else "x", encoding="utf-8")
        self.used = used0
        self.call_no = call_no0
        self.events_left = 0
        self.next_event_at = ""

    def record(self, row: dict[str, Any]) -> None:
        """Append one row to results.jsonl, mirror it to stdout, refresh run_state.json."""
        self.fh.write(json.dumps(row) + "\n")
        self.fh.flush()
        print(json.dumps(row), flush=True)
        state = {
            "run_nonce": self.run_nonce,
            "used": self.used,
            "cap": self.cap,
            "call_no": self.call_no,
            "events_left": self.events_left,
            "next_event_at": self.next_event_at,
            "updated": iso(time.time()),
        }
        tmp = self.out / "run_state.json.tmp"
        tmp.write_text(json.dumps(state) + "\n", encoding="utf-8")
        os.replace(tmp, self.out / "run_state.json")

    def usage_probe(self) -> None:
        """One tiny call that dumps the raw usage dict: which cache field the gateway fills."""
        body = {
            "model": self.model,
            "max_tokens": 8,
            "messages": [{"role": "user", "content": f"[{self.run_nonce} usage probe] Reply: ok"}],
        }
        req = urllib.request.Request(
            f"{self.url}/chat/completions",
            json.dumps(body).encode(),
            {"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            usage = (json.load(resp) or {}).get("usage") or {}
        self.call_no += 1
        self.used += int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)
        self.record(
            {
                "event": "usage_probe",
                "t": iso(time.time()),
                "call_no": self.call_no,
                "used": self.used,
                "usage": usage,
            }
        )

    def do_call(
        self, messages: list[Message], max_tokens: int, event: str, extra: dict[str, Any]
    ) -> dict[str, Any]:
        """One measured model call; its row is the merge of event, extras and usage."""
        est = sum(len(m["content"]) for m in messages) // 3 + 64
        if self.used + est > self.cap:
            self.record(
                {"event": "budget_stop", "used": self.used, "cap": self.cap, "t": iso(time.time())}
            )
            raise SystemExit(2)
        res = call(self.url, self.model, messages, max_tokens)
        self.call_no += 1
        self.used += res["prompt"] + res["completion"]
        row: dict[str, Any] = {
            "event": event,
            "t": iso(time.time()),
            "call_no": self.call_no,
            "used": self.used,
        }
        row = row | extra | res
        row["answer"] = row.pop("text")[:80]
        self.record(row)
        if self.used >= self.cap:
            self.record(
                {"event": "budget_stop", "used": self.used, "cap": self.cap, "t": iso(time.time())}
            )
            raise SystemExit(2)
        return row


def warm(r: Runner, p: Prefix) -> None:
    """Call the prefix once (its first, cache-priming use) and stamp its clock."""
    row = r.do_call(
        p.messages,
        WARM_MAX_TOKENS,
        "warmup",
        {"prefix": p.pid, "kind": p.kind, "gap_min": p.gap_min},
    )
    p.base_tokens = row["prompt"]
    p.warm_done = time.monotonic()
    p.warm_call_no = row["call_no"]


def summarize(out: Path) -> None:
    """Classify every probe from results.jsonl and write summary.json."""
    rows = [
        json.loads(line)
        for line in (out / "results.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    calls = [r for r in rows if "prompt" in r]
    warm = {r["prefix"]: r for r in rows if r.get("event") == "warmup"}

    def load_tokens(warm_no: int, upto_no: int) -> int:
        """Prompt tokens of every call after the warm-up and up to this probe."""
        return sum(r["prompt"] for r in calls if warm_no < r["call_no"] <= upto_no)

    gaps: dict[str, list[dict[str, Any]]] = {}
    chain: list[dict[str, Any]] = []
    control: dict[str, Any] | None = None
    for r in rows:
        if r.get("event") not in ("probe", "chain", "control_recheck"):
            continue
        base = warm[r["prefix"]]["prompt"]
        ratio = r["cached"] / base
        entry = {
            "prefix": r["prefix"],
            "base_tokens": base,
            "prompt": r["prompt"],
            "cached": r["cached"],
            "ratio": round(ratio, 4),
            "class": classify(ratio),
            "load_calls": r.get("load_calls", 0),
            "load_prompt_tokens": load_tokens(warm[r["prefix"]]["call_no"], r["call_no"]),
            "wall_s": r["wall_s"],
        }
        if r["event"] == "probe":
            entry["idle_s"], entry["gap_min"] = r["idle_s"], r["gap_min"]
            gaps.setdefault(f"{r['gap_min']:g}", []).append(entry)
        elif r["event"] == "chain":
            entry["k"], entry["since_prev_s"] = r["k"], r["since_prev_s"]
            chain.append(entry)
        elif r["event"] == "control_recheck":
            entry["idle_s"] = r["idle_s"]
            control = entry
    summary = {"gaps": gaps, "chain": chain, "control": control}
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    for gap in sorted(gaps, key=float):
        cells = ", ".join(
            f"{e['prefix']}={e['class']} ({e['cached']}/{e['base_tokens']})" for e in gaps[gap]
        )
        print(f"gap {gap} min: {cells}", flush=True)
    if chain:
        hits = sum(e["class"] == "full" for e in chain)
        print(f"chain: {hits}/{len(chain)} full hits", flush=True)
    print(json.dumps(summary), flush=True)


def run(args: argparse.Namespace) -> int:
    gaps = [float(g) for g in args.gaps.split(",")]
    n_probes = len(gaps) * args.per_gap
    chain_calls = max(1, round(args.chain_minutes / args.chain_every))
    warm_cells = n_probes + 2  # the gap prefixes, the control and the chain prefix
    est = (
        args.cal_lines * 24
        + warm_cells * args.filler_tokens
        + (1 + n_probes + chain_calls) * (args.filler_tokens + 128)
    )
    if est > args.cap:
        print(f"preflight: estimate {est} tokens > cap {args.cap}", flush=True)
        return 2
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    run_nonce = f"{random.randrange(10**9)}"
    r = Runner(args.url, args.model, out, args.cap, run_nonce)
    rng = random.Random(f"{run_nonce}:run")
    t_start = time.monotonic()
    r.record(
        {
            "event": "start",
            "t": iso(time.time()),
            "run_nonce": run_nonce,
            "gaps": gaps,
            "per_gap": args.per_gap,
            "filler_tokens": args.filler_tokens,
            "chain_every": args.chain_every,
            "chain_calls": chain_calls,
            "cap": args.cap,
            "estimate": est,
        }
    )

    r.usage_probe()

    cal = build_prefix(run_nonce, "cal", "cal", 0.0, args.cal_lines)
    row = r.do_call(
        cal.messages, WARM_MAX_TOKENS, "calibration", {"prefix": "cal", "cal_lines": args.cal_lines}
    )
    tpl = (row["prompt"] - OVERHEAD_TOKENS) / args.cal_lines
    n_lines = max(args.cal_lines, round((args.filler_tokens - OVERHEAD_TOKENS) / tpl))
    r.record(
        {
            "event": "sized",
            "t": iso(time.time()),
            "cal_prompt": row["prompt"],
            "tokens_per_line": round(tpl, 2),
            "n_lines": n_lines,
        }
    )

    control = build_prefix(run_nonce, "control", "control", 0.0, n_lines)
    chain = build_prefix(run_nonce, "chain", "chain", 0.0, n_lines)
    gap_prefixes = [
        build_prefix(run_nonce, f"g{g:g}m-{chr(97 + j)}", "gap", g, n_lines)
        for g in gaps
        for j in range(args.per_gap)
    ]

    warm(r, control)
    recheck = r.do_call(
        [*control.messages, question_for(control, rng, 0)],
        ANSWER_MAX_TOKENS,
        "control_recheck",
        {
            "prefix": "control",
            "kind": "control",
            "idle_s": round(time.monotonic() - control.warm_done, 1),
            "base_tokens": control.base_tokens,
            "load_calls": r.call_no - control.warm_call_no,
        },
    )
    if recheck["cached"] < FULL_HIT * control.base_tokens:
        r.record(
            {
                "event": "control_failed",
                "t": iso(time.time()),
                "cached": recheck["cached"],
                "base_tokens": control.base_tokens,
            }
        )
        print("control prefix did not hit on the immediate recheck; aborting", flush=True)
        return 3

    order = [*gap_prefixes, chain]
    rng.shuffle(order)
    for p in order:
        warm(r, p)

    return schedule_and_run(r, rng, gap_prefixes, chain, args.chain_every, chain_calls, t_start)


def schedule_and_run(
    r: Runner,
    rng: random.Random,
    gap_prefixes: list[Prefix],
    chain: Prefix,
    chain_every: float,
    chain_calls: int,
    t_start: float,
) -> int:
    """Fire every probe and chain call at its due time; overdue events fire immediately."""
    events: list[tuple[float, int, str, Prefix, int]] = []
    for p in gap_prefixes:
        events.append((p.warm_done + p.gap_min * 60, len(events), "probe", p, 0))
    for k in range(1, chain_calls + 1):
        events.append((chain.warm_done + k * chain_every * 60, len(events), "chain", chain, k))
    events.sort(key=lambda e: (e[0], e[1]))
    r.events_left = len(events)
    last_chain_use = chain.warm_done
    while events:
        due, _, kind, p, k = events.pop(0)
        r.events_left = len(events)
        r.next_event_at = iso(time.time() + max(0.0, due - time.monotonic()))
        while True:
            left = due - time.monotonic()
            if left <= 0:
                break
            time.sleep(min(30.0, left))
        try:
            if kind == "probe":
                idle = time.monotonic() - p.warm_done
                r.do_call(
                    [*p.messages, question_for(p, rng, len(p.asked) + 1)],
                    ANSWER_MAX_TOKENS,
                    "probe",
                    {
                        "prefix": p.pid,
                        "kind": "gap",
                        "gap_min": p.gap_min,
                        "idle_s": round(idle, 1),
                        "base_tokens": p.base_tokens,
                        "load_calls": r.call_no - p.warm_call_no,
                    },
                )
            else:
                since = time.monotonic() - last_chain_use
                r.do_call(
                    [*p.messages, question_for(p, rng, 100 + k)],
                    ANSWER_MAX_TOKENS,
                    "chain",
                    {
                        "prefix": p.pid,
                        "kind": "chain",
                        "k": k,
                        "since_prev_s": round(since, 1),
                        "base_tokens": p.base_tokens,
                    },
                )
                last_chain_use = time.monotonic()
        except SystemExit:
            raise
        except Exception as exc:  # one failed event is recorded; the schedule continues
            r.record(
                {
                    "event": "error",
                    "kind": kind,
                    "prefix": p.pid,
                    "k": k,
                    "error": repr(exc)[:200],
                    "t": iso(time.time()),
                }
            )
    r.next_event_at = ""
    r.record(
        {
            "event": "run_done",
            "t": iso(time.time()),
            "used": r.used,
            "calls": r.call_no,
            "duration_s": round(time.monotonic() - t_start, 1),
        }
    )
    summarize(r.out)
    return 0


def adopt_run(args: argparse.Namespace) -> int:
    """Resume a killed run: rebuild its warmed prefixes, fire the still-pending schedule.

    Prefixes are deterministic in (run nonce, prefix id), so the messages are byte-identical
    to the killed process's. Warm-up times come from the rows' wall clock, mapped onto this
    process's monotonic clock; events already overdue fire immediately.
    """
    out = args.out.resolve()
    rows = [
        json.loads(line)
        for line in (out / "results.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    warmups = [r for r in rows if r.get("event") == "warmup"]
    started = [r for r in rows if r.get("event") == "start"]
    if (
        not warmups
        or not started
        or any(r.get("event") in ("probe", "chain", "run_done") for r in rows)
    ):
        print("adopt: need a started run with warm-ups and no schedule yet", flush=True)
        return 2
    start, sized = started[0], next(r for r in rows if r.get("event") == "sized")
    run_nonce, n_lines = start["run_nonce"], sized["n_lines"]
    chain_calls, chain_every = int(start["chain_calls"]), float(start["chain_every"])
    mono0, wall0 = time.monotonic(), time.time()

    def to_mono(t_iso: str) -> float:
        return mono0 + (datetime.fromisoformat(t_iso).timestamp() - wall0)

    gap_prefixes: list[Prefix] = []
    chain: Prefix | None = None
    for w in warmups:
        p = build_prefix(run_nonce, w["prefix"], w["kind"], w["gap_min"], n_lines)
        p.base_tokens, p.warm_call_no, p.warm_done = w["prompt"], w["call_no"], to_mono(w["t"])
        if p.kind == "gap":
            gap_prefixes.append(p)
        else:
            chain = p
    if chain is None or not gap_prefixes:
        print("adopt: no chain prefix or no gap prefixes in the rows", flush=True)
        return 2
    last = max(rows, key=lambda r: int(r.get("call_no", 0)))
    r = Runner(
        args.url,
        args.model,
        out,
        args.cap,
        run_nonce,
        append=True,
        used0=int(last.get("used", 0)),
        call_no0=int(last.get("call_no", 0)),
    )
    r.record(
        {
            "event": "adopted",
            "t": iso(time.time()),
            "rows_before": len(rows),
            "used": r.used,
            "call_no": r.call_no,
        }
    )
    return schedule_and_run(
        r,
        random.Random(f"{run_nonce}:adopt"),
        gap_prefixes,
        chain,
        chain_every,
        chain_calls,
        time.monotonic(),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:18081/v1")
    parser.add_argument("--model", default="GLM-5.3")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--cap",
        type=int,
        default=600_000,
        help="stop when prompt+completion tokens over all calls reach this",
    )
    parser.add_argument(
        "--gaps",
        default=DEFAULT_GAPS,
        help="comma-separated idle gaps in minutes before each probe",
    )
    parser.add_argument("--per-gap", type=int, default=2)
    parser.add_argument("--filler-tokens", type=int, default=8000)
    parser.add_argument("--cal-lines", type=int, default=120)
    parser.add_argument(
        "--chain-every", type=float, default=9.0, help="minutes between refresh-chain uses"
    )
    parser.add_argument("--chain-minutes", type=float, default=180.0)
    parser.add_argument(
        "--adopt",
        action="store_true",
        help="resume the run in --out: reuse its warmed prefixes and schedule",
    )
    args = parser.parse_args()
    sys.exit(adopt_run(args) if args.adopt else run(args))


if __name__ == "__main__":
    main()
