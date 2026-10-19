"""Live compaction check (#786): one Worker transcript grown to 2x/4x/8x/16x its base.

Reuses delta_layers' world, delta rendering and call code.  Per rep, one Worker
transcript: the base surface (300 facts, ~7.6k tokens) plus a handoff note, then
change-stating delta messages ("k is now V (was W)"), three facts each, stacked on a
pool of churned facts.  At each checkpoint — the transcript grown to a multiple of the
base — the same 6 facts are asked (two updated right before every checkpoint, two last
updated early in the timeline, two churned throughout), once on the grown transcript
(`session`) and once on a fresh call over the current surface (`fresh`, the shape a
compaction leaves).  Measured per call: correctness, stale-value use, output tokens,
latency, cached tokens, and cost = miss + 0.1 * hit.  Session calls after the first
also carry the analytic model's prediction (the previous call's whole prompt is the
cached prefix).  A three-call calibration fits the size estimator first; growth is
capped so a prompt never passes the 126k-token budget.  GLM-5.3 reasons at length
before answering (up to ~13k tokens on a grown transcript; part of the measurement),
so the output budget defaults to 49152.

Usage:

    python3 -m scripts.session_experiment.compaction_live --url http://127.0.0.1:18081/v1 \
        --model GLM-5.3 --reps 3 --out OUT.jsonl [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path
from typing import Any, IO

from scripts.session_experiment.delta_layers import (
    AREAS,
    NOUNS,
    SYSTEM,
    World,
    _answer,
    call,
    render_surface,
)

FACTS = 300  # the #784 measured surface: 300 fact lines rendered to ~7.6k tokens
POOL = 58  # churned facts; the six asked facts come out of this pool
CHECKPOINTS = (2.0, 4.0, 8.0, 16.0)
EARLY_MESSAGES = 420  # the two "early" asked facts churn only while the timeline is young
PROMPT_BUDGET = 126_000  # keep the largest prompt inside the model's context window
DELTA_PREFIX = "Committed update #"
Message = dict[str, str]


class CapExceeded(Exception):
    """The run's token cap (prompt + completion over all calls) is exhausted."""


def build_base(rng: random.Random) -> tuple[World, list[str], list[str]]:
    """The surface's facts, the churn pool and the six asked facts (hot, early, churned)."""
    keys = [f"{rng.choice(AREAS)}.{rng.choice(NOUNS)}.{i:03d}" for i in range(FACTS)]
    base = {k: str(rng.randint(100, 9999)) for k in keys}
    pool = rng.sample(keys, POOL)
    return World(base, []), pool, pool[:6]


def delta_msg(i: int, changes: dict[str, tuple[str, str]]) -> Message:
    body = "; ".join(f"{k} is now {v} (was {old})" for k, (v, old) in changes.items())
    return {"role": "user", "content": f"{DELTA_PREFIX}{i + 1}: {body}."}


def question(asked: list[str]) -> Message:
    return {
        "role": "user",
        "content": (
            "Worker A: give the current value of each of these facts, after every committed "
            f"update: {', '.join(asked)}. Reply with a JSON object fact -> value only."
        ),
    }


def note(last: dict[str, str]) -> Message:
    if not last:
        return {"role": "user", "content": "Worker A note: no earlier work."}
    used = ", ".join(f"{k}={v}" for k, v in last.items())
    return {"role": "user", "content": f"Worker A note from its last mission: used {used}."}


class Timeline:
    """Change-stating deltas stacked on the pool; the early asked facts drop out young."""

    def __init__(self, rng: random.Random, world: World, pool: list[str], asked: list[str]) -> None:
        self.rng, self.world, self.asked = rng, world, asked
        self.churn = [k for k in pool if k not in asked[2:4]]
        self.early = pool
        self.hot = asked[:2]
        self.early_left = EARLY_MESSAGES
        self.last_at: dict[str, int] = {k: 0 for k in asked}

    def _commit(self, history: list[Message], keys: list[str]) -> None:
        cur = self.world.at(len(self.world.deltas))
        changes: dict[str, tuple[str, str]] = {}
        for k in keys:
            v = str(self.rng.randint(100, 9999))
            while v == cur[k]:
                v = str(self.rng.randint(100, 9999))
            changes[k] = (v, cur[k])
        history.append(delta_msg(len(self.world.deltas), changes))
        self.world.deltas.append({k: v for k, (v, _) in changes.items()})
        for k in changes:
            if k in self.last_at:
                self.last_at[k] = len(self.world.deltas)

    def step(self, history: list[Message]) -> None:
        cands = self.early if self.early_left > 0 else self.churn
        self.early_left -= 1
        self._commit(history, self.rng.sample(cands, 3))

    def forced(self, history: list[Message]) -> None:
        """Fresh changes to the hot facts immediately before every checkpoint."""
        for hot in self.hot:
            filler = self.rng.choice([k for k in self.churn if k not in self.hot])
            self._commit(history, [hot, filler])


def score6(text: str, world: World, asked: list[str]) -> dict[str, Any]:
    """Right (current value), stale (an older value, and which one) or wrong, per fact."""
    got = _answer(text)
    right = stale = wrong = 0
    detail: list[dict[str, Any]] = []
    for k in asked:
        hist = [world.base[k]]
        for delta in world.deltas:
            if k in delta:
                hist.append(delta[k])
        g = str(got.get(k, ""))
        if g == hist[-1]:
            right += 1
        elif g in hist[:-1]:
            stale += 1
            detail.append({"fact": k, "pos": hist.index(g), "of": len(hist) - 1})
        else:
            wrong += 1
    return {"right": right, "stale": stale, "wrong": wrong, "stale_detail": detail}


def calibrate(url: str, model: str, max_tokens: int) -> dict[str, float]:
    """Three nonce-tagged calls: chars/token for the base, cost per delta message."""
    rng = random.Random("cal786")
    world, pool, asked = build_base(rng)
    tl = Timeline(rng, world, pool, asked)
    head: list[Message] = [
        {"role": "system", "content": f"[cal {random.randrange(10**9)}] {SYSTEM}"},
        render_surface(world.at(0), "Surface"),
        note({}),
    ]
    sets: list[list[Message]] = [[*head, question(asked)]]
    for i in (80, 160):
        msgs = list(head)
        for _ in range(i):
            tl.step(msgs)
        msgs.append(question(asked))
        sets.append(msgs)
    res = [call(url, model, m, max_tokens) for m in sets]
    slope1 = (res[1]["prompt"] - res[0]["prompt"]) / 80
    slope2 = (res[2]["prompt"] - res[1]["prompt"]) / 80
    return {
        "r_base": sum(len(m["content"]) for m in sets[0]) / res[0]["prompt"],
        "per_delta_msg": (slope1 + slope2) / 2,
        "drift": abs(slope1 - slope2) / ((slope1 + slope2) / 2),
        "spent": sum(r["prompt"] + r["completion"] for r in res),
    }


def est_tokens(msgs: list[Message], r_base: float, per_delta_msg: float) -> int:
    deltas = [m for m in msgs if m["content"].startswith(DELTA_PREFIX)]
    rest = sum(len(m["content"]) for m in msgs) - sum(len(m["content"]) for m in deltas)
    return int(rest / r_base) + len(deltas) * int(per_delta_msg)


def run(url: str, model: str, reps: int, out: Path, max_tokens: int, cap: int, dry: bool) -> None:
    cal: dict[str, float] = (
        {"r_base": 3.0, "per_delta_msg": 61.0, "drift": 0.0, "spent": 0.0}
        if dry
        else calibrate(url, model, max_tokens)
    )
    print(f"calibration: {cal}", flush=True)

    def est(msgs: list[Message]) -> int:
        return est_tokens(msgs, cal["r_base"], cal["per_delta_msg"])

    spent = int(cal["spent"])
    fh: IO[str] | None = None
    if not dry:
        out.parent.mkdir(parents=True, exist_ok=True)
        fh = out.open("x")  # never merge two runs into one file

    def emit(row: dict[str, Any]) -> None:
        line = json.dumps(row)
        if fh is not None:
            fh.write(line + "\n")
            fh.flush()
        print(line, flush=True)

    def probe(msgs: list[Message], arm: str) -> dict[str, Any]:
        nonlocal spent
        if spent + est(msgs) + 400 > cap:
            raise CapExceeded(spent)
        res: dict[str, Any]
        try:
            res = call(url, model, msgs, max_tokens)
            err = None
        except Exception as exc:  # an oversized prompt must not kill the run
            res = {"text": "", "prompt": 0, "cached": 0, "completion": 0, "wall_s": 0.0}
            err = f"{type(exc).__name__}: {exc}"
        spent += res["prompt"] + res["completion"]
        cost = (res["prompt"] - res["cached"]) + 0.1 * res["cached"]
        return {
            "arm": arm,
            "msgs": len(msgs),
            "est": est(msgs),
            "prompt": res["prompt"],
            "cached": res["cached"],
            "completion": res["completion"],
            "wall_s": res["wall_s"],
            "cost": round(cost, 1),
            "error": err,
            "text": res["text"],
        }

    try:
        for rep in range(reps):
            nonce = f"{random.randrange(10**9)}"
            rng = random.Random(nonce)
            world, pool, asked = build_base(rng)
            tl = Timeline(rng, world, pool, asked)
            history: list[Message] = [
                {"role": "system", "content": f"[session {nonce}] {SYSTEM}"},
                render_surface(world.at(0), "Surface"),
                note({}),
            ]
            base_est = est([*history, question(asked)])
            prev_prompt: int | None = None
            last: dict[str, str] = {}
            for cp in CHECKPOINTS:
                q = question(asked)
                ceiling = min(cp * base_est, PROMPT_BUDGET)
                while est([*history, q]) < ceiling:
                    tl.step(history)
                tl.forced(history)
                msgs = [*history, q]
                ages = {k: len(world.deltas) - tl.last_at[k] for k in asked}
                if dry:
                    print(f"cp {cp}: est {est(msgs)}, msgs {len(msgs)}, ages {ages}", flush=True)
                    continue
                r1 = probe(msgs, "session")
                text = r1.pop("text")
                pred_cached = prev_prompt or 0
                r1.update(
                    score6(text, world, asked),
                    nonce=nonce, rep=rep, cp=cp, base_est=base_est,
                    n_deltas=len(world.deltas), ages=ages,
                    prev_prompt=prev_prompt, pred_cached=pred_cached,
                    pred_cost=(r1["prompt"] - pred_cached) + 0.1 * pred_cached,
                )
                emit(r1)
                if r1["error"] is None:
                    history = [*msgs, {"role": "assistant", "content": text}]
                    prev_prompt = r1["prompt"]
                state = world.at(len(world.deltas))
                r2 = probe(
                    [
                        {"role": "system", "content": f"[fresh {nonce}] {SYSTEM}"},
                        render_surface(state, "Current surface"),
                        note(last),
                        q,
                    ],
                    "fresh",
                )
                r2.update(
                    score6(r2.pop("text"), world, asked),
                    nonce=nonce, rep=rep, cp=cp, base_est=base_est,
                    n_deltas=len(world.deltas), ages=ages,
                    prev_prompt=None, pred_cached=0, pred_cost=r2["prompt"],
                )
                emit(r2)
                last = {k: state[k] for k in asked}
    except CapExceeded as exc:
        emit({"cap_exceeded": str(exc), "spent": spent})
    finally:
        if fh is not None:
            fh.close()
    print(f"done, spent {spent} prompt+completion tokens", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--model", default="GLM-5.3")
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--max-tokens", type=int, default=49152)
    parser.add_argument("--cap", type=int, default=2_500_000)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    run(args.url, args.model, args.reps, args.out, args.max_tokens, args.cap, args.dry_run)


if __name__ == "__main__":
    main()
