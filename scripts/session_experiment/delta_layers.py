"""Layered-delta cost probe (#784 follow-up): what a Worker's next input costs per prompt layout.

Live only (it calls a model through an OpenAI-compatible endpoint). Usage:

    python3 -m scripts.session_experiment.delta_layers --url http://127.0.0.1:18081/v1 \\
        --model GLM-5.3 --reps 3 --out OUT.jsonl

A surface of facts changes through a timeline of events, each a small committed delta. Three
Workers each own a set of facts and get inputs at different times, so each needs a different
number of deltas since its watermark. Every input asks for the current values of the Worker's
facts, including facts several deltas overwrote, and the Worker's note states the old values
(a stale trap). Three layouts, each with its own nonce so they never share cache:

- `session`: a live conversation per Worker: the surface at creation, then for each input the
  new deltas (one message each), the question and the model's answer appended.
- `track`: a fresh call: the surface at the oldest live watermark, every delta after it (one
  message each, shared by all Workers), then the Worker's note and the question. A delta drops
  out once every Worker's watermark is past it (the base moves forward).
- `fresh`: a fresh call: the current full surface, the note and the question.
"""

from __future__ import annotations

import argparse
import json
import random
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

NOUNS = [
    "budget",
    "deadline",
    "owner",
    "status",
    "venue",
    "rate",
    "quota",
    "room",
    "slot",
    "score",
    "limit",
    "target",
]
AREAS = ["trip", "course", "health", "mail", "code", "lab", "grant", "thesis"]
Message = dict[str, str]
SYSTEM = "You track facts for PPMA Workers. Later committed updates override earlier ones."


@dataclass
class World:
    """The surface's facts and the timeline of deltas."""

    base: dict[str, str]
    deltas: list[dict[str, str]]

    def at(self, n: int) -> dict[str, str]:
        state = dict(self.base)
        for delta in self.deltas[:n]:
            state.update(delta)
        return state


@dataclass
class Worker:
    """A Worker's checkpoint: its facts, its watermark and what it last answered."""

    name: str
    keys: list[str]
    watermark: int = -1  # -1: not created yet
    last: dict[str, str] = field(default_factory=dict)
    history: list[Message] = field(default_factory=list)


def build_world(rng: random.Random, n_facts: int, n_events: int) -> tuple[World, list[Worker]]:
    keys = [f"{rng.choice(AREAS)}.{rng.choice(NOUNS)}.{i:03d}" for i in range(n_facts)]
    base = {k: str(rng.randint(100, 9999)) for k in keys}
    workers = [Worker(n, rng.sample(keys, 12)) for n in ("A", "B", "C")]
    owned = list(dict.fromkeys(k for w in workers for k in w.keys))
    deltas = []
    for _ in range(n_events):
        picks = rng.sample(owned, 2)
        picks += rng.sample([k for k in keys if k not in picks], 1)
        deltas.append({k: str(rng.randint(100, 9999)) for k in picks})
    return World(base, deltas), workers


TIMELINE = [  # (events committed before this input, worker)
    (0, "A"), (1, "B"), (2, "A"), (3, "C"), (5, "B"), (6, "A"),
    (8, "C"), (9, "A"), (11, "B"), (11, "C"), (13, "A"), (14, "B"),
]  # fmt: skip


def render_surface(state: dict[str, str], label: str) -> Message:
    lines = [f"{label}. Each line is `fact: value`; this is committed memory."]
    for k, v in state.items():
        area, noun, idx = k.split(".")
        lines.append(f"{k}: {v}  ({noun} for {area} item {idx}, recorded by the {area} app)")
    return {"role": "user", "content": "\n".join(lines)}


def render_delta(i: int, delta: dict[str, str]) -> Message:
    body = "; ".join(f"{k} is now {v}" for k, v in delta.items())
    return {"role": "user", "content": f"Committed update #{i + 1}: {body}."}


def question(world: World, w: Worker, n: int) -> tuple[Message, dict[str, str]]:
    state = world.at(n)
    changed = [k for k in w.keys if any(k in d for d in world.deltas[max(w.watermark, 0) : n])]
    ask = (changed + [k for k in w.keys if k not in changed])[:6]
    msg = (
        f"Worker {w.name}: give the current value of each of these facts, after every committed "
        f"update: {', '.join(ask)}. Reply with a JSON object fact -> value only."
    )
    return {"role": "user", "content": msg}, {k: state[k] for k in ask}


def note(w: Worker) -> Message:
    if not w.last:
        return {"role": "user", "content": f"Worker {w.name} note: no earlier work."}
    used = ", ".join(f"{k}={v}" for k, v in w.last.items())
    return {"role": "user", "content": f"Worker {w.name} note from its last mission: used {used}."}


def call(url: str, model: str, messages: list[Message], max_tokens: int) -> dict[str, Any]:
    body = {"model": model, "max_tokens": max_tokens, "messages": messages}
    req = urllib.request.Request(
        f"{url}/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    for attempt in range(4):
        start = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=600) as resp:
                data = json.load(resp)
            break
        except urllib.error.HTTPError as exc:
            if (exc.code != 429 and exc.code < 500) or attempt == 3:
                raise  # a 4xx (bad url, model or key) will not pass on a retry
        except OSError:
            if attempt == 3:
                raise  # rows so far are flushed; a fourth connection failure is not transient
        time.sleep(10 * (attempt + 1))
    # A 200 was billed: a malformed body raises here instead of buying another completion.
    text = data["choices"][0]["message"].get("content") or ""
    usage = data.get("usage") or {}
    return {
        "text": text,
        "prompt": int(usage.get("prompt_tokens") or 0),
        "cached": int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0),
        "completion": int(usage.get("completion_tokens") or 0),
        "wall_s": round(time.monotonic() - start, 1),
    }


def _answer(text: str) -> dict[str, Any]:
    start, end = text.find("{"), text.rfind("}")
    try:
        got = json.loads(text[start : end + 1]) if start >= 0 else {}
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


def score(text: str, want: dict[str, str]) -> int:
    """How many asked facts the answer gives their current value."""
    got = _answer(text)
    return sum(str(got.get(k)) == v for k, v in want.items())


def run(url: str, model: str, reps: int, n_facts: int, out: Path, max_tokens: int) -> None:
    with out.open("x") as fh:  # never merge two runs into one file
        for rep in range(reps):
            nonce = f"{random.randrange(10**9)}"
            world, _ = build_world(random.Random(f"{nonce}"), n_facts, max(t for t, _ in TIMELINE))
            layouts = {name: build_world(random.Random(nonce), n_facts, 1)[1] for name in
                       ("session", "track", "fresh")}  # fmt: skip
            for n, wname in TIMELINE:
                for layout, workers in layouts.items():
                    w = next(x for x in workers if x.name == wname)
                    sys_msg = {"role": "system", "content": f"[{layout} {nonce}] {SYSTEM}"}
                    q, want = question(world, w, n)
                    k = n - max(w.watermark, 0) if w.watermark >= 0 else n
                    if layout == "session":
                        if not w.history:
                            w.history = [sys_msg, render_surface(world.at(n), "Surface")]
                            new: list[Message] = []
                        else:
                            new = [render_delta(i, world.deltas[i]) for i in range(w.watermark, n)]
                        msgs = w.history + new + [q]
                    elif layout == "track":
                        live = [x.watermark for x in workers if x.watermark >= 0]
                        base_n = min([*live, n])
                        msgs = [
                            sys_msg,
                            render_surface(world.at(base_n), f"Surface as of update #{base_n}"),
                        ]
                        msgs += [render_delta(i, world.deltas[i]) for i in range(base_n, n)]
                        msgs += [note(w), q]
                    else:
                        msgs = [sys_msg, render_surface(world.at(n), "Current surface"), note(w), q]
                    res = call(url, model, msgs, max_tokens)
                    right = score(res["text"], want)
                    stale = _stale(res["text"], want, w.last)
                    if layout == "session":
                        w.history = [*msgs, {"role": "assistant", "content": res["text"]}]
                    w.watermark, w.last = n, want
                    row = {
                        "nonce": nonce,
                        "rep": rep,
                        "n": n,
                        "worker": wname,
                        "layout": layout,
                        "k": k,
                        "right": right,
                        "asked": len(want),
                        "stale": stale,
                    } | res
                    row.pop("text")
                    fh.write(json.dumps(row) + "\n")
                    fh.flush()
                    print(json.dumps(row), flush=True)


def _stale(text: str, want: dict[str, str], last: dict[str, str]) -> int:
    """How many changed facts the answer gives the old value the Worker used last time."""
    got = _answer(text)
    return sum(
        1 for k, v in want.items() if k in last and last[k] != v and str(got.get(k)) == last[k]
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--model", default="GLM-5.3")
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--facts", type=int, default=300)
    parser.add_argument("--max-tokens", type=int, default=4096)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.facts < 12:
        parser.error("--facts must be at least 12 (each Worker owns 12 facts)")
    run(args.url, args.model, args.reps, args.facts, args.out, args.max_tokens)


if __name__ == "__main__":
    main()
