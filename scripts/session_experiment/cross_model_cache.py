"""Cross-model prefix-cache probe (#786 roster job): is a cached prefix shared between models?

The dispatch roster (#855) picks an engine per dispatch by difficulty, so a Worker (ADR-0041)
whose partition names one engine is reset whenever the next dispatch on the same work picks
another engine or model — *unless* the provider's prefix cache is keyed by content alone and
shared across models. This probe measures that: prime model A with an ~8k-token prefix, then
immediately call model B with the identical messages, and read B's cached-token count. A
same-model prime→repeat pair per model is the positive control (it also shows whether the model
reports cached tokens at all). Live only (OpenAI-compatible endpoint).

Usage:

    python3 scripts/session_experiment/cross_model_cache.py \\
        --url http://127.0.0.1:18081/v1 --out scripts/session_experiment/out786/roster/cross_model_cache.jsonl

Cost metric and usage parsing follow the #786 shared brief: cached tokens from
``usage.prompt_tokens_details.cached_tokens`` (fallback ``usage.prompt_cache_hit_tokens``);
the run stops before the token cap (prompt + completion over all calls) is reached.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any

MODELS = ("GLM-5.3", "GLM-5.3-Flash", "GLM-5.2")
DIRECTIONS = (
    ("GLM-5.3", "GLM-5.3-Flash"),
    ("GLM-5.3", "GLM-5.2"),
    ("GLM-5.3-Flash", "GLM-5.3"),
    ("GLM-5.2", "GLM-5.3"),
)
PREFIXES_PER_DIRECTION = 3
TARGET_TOKENS = 8000
MAX_TOKENS = 32
TOKEN_CAP = 300_000
CALIBRATION_LINES = 80

NOUNS = [
    "budget", "deadline", "owner", "status", "venue", "rate", "quota",
    "room", "slot", "score", "limit", "target",
]
AREAS = ["trip", "course", "health", "mail", "code", "lab", "grant", "thesis"]
ASK = {"role": "user", "content": "Reply with exactly: OK"}


class CapReached(Exception):
    """Raised before a call would push the run past its token cap."""


def build_prefix(rng: random.Random, nonce: str, lines: int) -> dict[str, str]:
    """An ~8k-token 'committed memory' prefix in the delta_layers.py style, nonce first."""
    out = [f"Nonce {nonce}. Committed memory facts; each line is `fact: value`."]
    for i in range(lines):
        area, noun = rng.choice(AREAS), rng.choice(NOUNS)
        out.append(
            f"{area}.{noun}.{i:04d}: {rng.randint(1000, 9999)}  "
            f"({noun} for {area} item {i:04d}, recorded by the {area} app)"
        )
    return {"role": "user", "content": "\n".join(out)}


def call(url: str, model: str, messages: list[dict[str, str]], max_tokens: int) -> dict[str, Any]:
    """One chat completion; retry and usage parsing per the #784 reference client."""
    body = {"model": model, "max_tokens": max_tokens, "messages": messages}
    req = urllib.request.Request(
        f"{url}/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    data: dict[str, Any] = {}
    for attempt in range(4):
        start = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=600) as resp:
                data = json.load(resp)
            text = data["choices"][0]["message"].get("content") or ""
            break
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            if attempt == 3:
                raise
            time.sleep(10 * (attempt + 1))
    usage = data.get("usage") or {}
    details = usage.get("prompt_tokens_details") or {}
    cached_field = None
    if isinstance(details.get("cached_tokens"), int):
        cached, cached_field = details["cached_tokens"], "prompt_tokens_details.cached_tokens"
    elif isinstance(usage.get("prompt_cache_hit_tokens"), int):
        cached, cached_field = (
            usage["prompt_cache_hit_tokens"],
            "usage.prompt_cache_hit_tokens",
        )
    else:
        cached = 0
    return {
        "text": text,
        "prompt": int(usage.get("prompt_tokens") or 0),
        "cached": int(cached),
        "cached_field": cached_field,
        "cached_reported": cached_field is not None,
        "completion": int(usage.get("completion_tokens") or 0),
        "wall_s": round(time.monotonic() - start, 1),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:18081/v1")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cap", type=int, default=TOKEN_CAP)
    args = parser.parse_args()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    run_id = uuid.uuid4().hex[:12]
    spent = 0
    rows: list[dict[str, Any]] = []
    out = args.out.open("a", encoding="utf-8")

    def spend(row: dict[str, Any]) -> dict[str, Any]:
        nonlocal spent
        spent += row["prompt"] + row["completion"]
        out.write(json.dumps(row) + "\n")
        out.flush()
        rows.append(row)
        print(
            f"{row['role']:>11} {row['model']:<14} prompt={row['prompt']:>6} "
            f"cached={row['cached']:>6} ({row['cached_field'] or 'unreported'}) "
            f"completion={row['completion']:>3} gap_s={row.get('gap_s')} spent={spent}",
            flush=True,
        )
        return row

    def run_call(
        role: str,
        model: str,
        prefix_id: str,
        messages: list[dict[str, str]],
        *,
        prime: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        nonlocal spent
        if spent + TARGET_TOKENS + MAX_TOKENS + 2000 > args.cap:
            raise CapReached(f"token cap {args.cap} would be exceeded (spent {spent})")
        started = time.monotonic()
        row = call(args.url, model, messages, MAX_TOKENS)
        record = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "run": run_id,
            "role": role,
            "model": model,
            "prefix_id": prefix_id,
            **row,
        }
        if prime is not None:
            record["prime_model"] = prime["model"]
            record["prime_prompt"] = prime["prompt"]
            record["gap_s"] = round(started - prime["ended_at"], 1)
        spend(record)
        record["ended_at"] = time.monotonic()
        return record

    def prime_and_probe(tag: str, a: str, b: str, seed: int) -> None:
        """Prime model a with a fresh prefix, then immediately call b with the same messages."""
        nonce = f"{run_id}-{tag}"
        prefix = build_prefix(random.Random(seed), nonce, lines_state["lines"])
        messages = [prefix, ASK]
        prime = run_call("prime", a, tag, messages)
        run_call("repeat" if a == b else "cross", b, tag, messages, prime=prime)

    lines_state: dict[str, Any] = {"lines": CALIBRATION_LINES}

    # Calibration: measure tokens per line once, on the primary model, then size the prefix.
    cal_prefix = build_prefix(random.Random(1), f"{run_id}-calibration", CALIBRATION_LINES)
    cal = run_call("calibration", MODELS[0], "calibration", [cal_prefix, ASK])
    if cal["prompt"] > 0:
        per_line = cal["prompt"] / CALIBRATION_LINES
        lines_state["lines"] = max(1, round((TARGET_TOKENS - 40) / per_line))
        print(f"calibration: {per_line:.1f} tokens/line -> {lines_state['lines']} lines for ~{TARGET_TOKENS}", flush=True)

    stopped: str | None = None
    try:
        # Positive controls: same model, same messages, twice — the cache must hit here.
        for model in MODELS:
            prime_and_probe(f"control-{model}", model, model, seed=100 + MODELS.index(model))

        # The measurement: prime A, then B with identical content, within 60 s.
        for a, b in DIRECTIONS:
            for i in range(PREFIXES_PER_DIRECTION):
                prime_and_probe(f"{a}->{b}#{i + 1}", a, b, seed=1000 + 100 * DIRECTIONS.index((a, b)) + i)
    except CapReached as exc:
        stopped = str(exc)
        print(f"STOP: {stopped}; partial results kept", flush=True)
    out.close()

    # Summary: hit ratio of the second call against the prime's size, per pair.
    summary: dict[str, Any] = {
        "run": run_id,
        "spent_tokens": spent,
        "cap": args.cap,
        "stopped": stopped,
        "controls": {},
        "directions": {},
    }
    for row in rows:
        if row["role"] in ("cross", "repeat"):
            bucket = summary["controls" if row["role"] == "repeat" else "directions"].setdefault(
                f"{row.get('prime_model')}->{row['model']}", []
            )
            bucket.append(
                {
                    "prefix_id": row["prefix_id"],
                    "prime_prompt": row.get("prime_prompt"),
                    "second_cached": row["cached"],
                    "cached_reported": row["cached_reported"],
                    "gap_s": row.get("gap_s"),
                }
            )
    args.out.with_suffix(".summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
