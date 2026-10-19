"""Base-scope probe (#786 job `basescope`): how much surface a Worker's base should cover.

Live only (it calls a model through an OpenAI-compatible endpoint). Usage, from the
repository root:

    python3 -m scripts.session_experiment.base_scope --out DIR/run.jsonl
    python3 -m scripts.session_experiment.base_scope --probe            # base size + cache check
    python3 -m scripts.session_experiment.base_scope --summarize RUN.jsonl [MORE.jsonl ...]

Extends the `delta_layers` world to a clustered surface: ~300 facts (~20k tokens) in 20
area clusters of 15 facts each, one fat descriptive line per fact. A Worker's work links
to its own cluster (~15 facts); 1-hop neighbours are 40 more facts in three partner
clusters; the rest is unrelated. Three base layouts, each behind its own nonce so they
share no cache:

- `full`: the whole surface at the Worker's creation, then every committed delta;
- `hop1`: linked + 1-hop facts only, then deltas filtered to that scope;
- `linked`: linked facts only, then deltas filtered to that scope.

Every input replays the Worker's transcript so far (base, deltas, earlier questions and
answers), like `delta_layers`' session layout, plus one question. Four of a Worker's six
inputs ask for the current value of six facts (per Worker per rep: 17 linked, 5 one-hop,
2 unrelated asks — the 70/20/10 mix); the other two are combination questions (a linked
and a one-hop fact). The model must answer UNKNOWN for any fact not in its context, so a
scoped base is measured both on what it saves and on what it cannot know. Per layout this
reports cost per input (`uncached + 0.1 x cached` tokens), correctness per question class,
UNKNOWN rate, hallucinated values (a value the fact never had in any committed state) and
output tokens.
"""

from __future__ import annotations

import argparse
import json
import random
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from statistics import mean
from typing import Any

from scripts.session_experiment.delta_layers import NOUNS, _answer, call

AREAS = [
    "trip",
    "course",
    "health",
    "mail",
    "code",
    "lab",
    "grant",
    "thesis",
    "move",
    "taxes",
    "car",
    "home",
    "club",
    "paper",
    "visa",
    "insurance",
    "family",
    "garden",
    "pets",
    "hobby",
]
FRAGS = [
    "first noted {d} during {a} planning",
    "confirmed by the user in the {a} review",
    "referenced by the {a} thread",
    "carried over from the previous {a} plan",
    "measured weekly by the {a} app",
    "flagged as important in the weekly summary",
    "tied to the {a} checklist",
    "reported by the {a} app's sync on {d}",
    "mentioned in the handoff from last month",
    "part of the {a} overview since {d}",
    "checked during onboarding on {d}",
    "linked to the {a} milestone",
    "kept current by the {a} app",
    "seen in the {a} digest",
]
Message = dict[str, str]
SYSTEM = (
    "You track facts for PPMA Workers. Later committed updates override earlier ones. A fact "
    "not in your context (not in the surface and not in any committed update) must be answered "
    "UNKNOWN, never guessed."
)
TIMELINE = [  # (events committed before this input, worker); 6 inputs per Worker
    (0, "A"), (1, "B"), (2, "A"), (3, "B"), (4, "A"), (5, "C"),
    (6, "B"), (7, "A"), (8, "C"), (9, "B"), (10, "A"), (11, "C"),
    (12, "B"), (13, "C"), (14, "A"), (15, "C"), (16, "B"), (17, "C"),
]  # fmt: skip
COMBO_INPUTS = (2, 5)  # input indexes that ask a linked + 1-hop combination
CLASS_MIX = [(5, 1, 0), (4, 1, 1), (4, 1, 1), (4, 2, 0)]  # (L, H, U) asks per facts input


@dataclass
class Ask:
    """One fact asked for, with its scope class for the asking Worker."""

    key: str
    cls: str  # "L" linked, "H" one-hop, "U" unrelated


@dataclass
class Input:
    """One Worker input: a facts question or a linked+one-hop combination question."""

    n: int
    kind: str  # "facts" | "combo"
    asks: list[Ask] = field(default_factory=list)
    combo: tuple[str, str] | None = None  # (linked key, one-hop key)


@dataclass
class WorkerPlan:
    """A Worker's fixed scope and question schedule, shared by every layout in a rep."""

    name: str
    area: str
    l_keys: list[str]
    h_keys: list[str]
    inputs: list[Input]


@dataclass
class World:
    """The clustered surface, its link structure and the timeline of committed deltas."""

    keys: list[str]  # stable render order
    base: dict[str, str]
    fat: dict[str, str]
    area_facts: dict[str, list[str]]  # area -> its facts, ordered by item number
    partners: dict[str, list[str]]  # area -> 3 partner areas (1-hop targets)
    deltas: list[dict[str, str]]  # deltas[i] is committed update #i + 1
    vhist: dict[str, list[str]]  # key -> every value it ever had
    workers: list[WorkerPlan]

    def at(self, n: int) -> dict[str, str]:
        state = dict(self.base)
        for delta in self.deltas[:n]:
            state.update(delta)
        return state


@dataclass
class WorkerState:
    """A Worker's live checkpoint for one layout: watermark and transcript so far."""

    plan: WorkerPlan
    created: int = -1
    watermark: int = -1
    input_idx: int = 0
    history: list[Message] = field(default_factory=list)


def _fat(rng: random.Random, area: str, noun: str, j: int, n_frags: int) -> str:
    """The descriptive tail of one surface line, sized to make 300 facts ~20k tokens."""
    text = f"({noun} for {area} item {j:02d}, recorded by the {area} app"
    for frag in rng.sample(FRAGS, n_frags):
        date = f"2026-{rng.choice(('08', '09', '10'))}-{rng.randint(1, 28):02d}"
        text += "; " + frag.format(a=area, d=date)
    return text + ")"


def build_world(
    rng: random.Random, n_areas: int, per_area: int, n_events: int, n_frags: int
) -> World:
    """Build the clustered surface, links, workers, deltas and question schedule."""
    areas = AREAS[:n_areas]
    base: dict[str, str] = {}
    fat: dict[str, str] = {}
    area_facts: dict[str, list[str]] = {}
    keys: list[str] = []
    for area in areas:
        facts = []
        for j in range(per_area):
            noun = rng.choice(NOUNS)
            key = f"{area}.{noun}.{j:02d}"
            facts.append(key)
            base[key] = str(rng.randint(100, 9999))
            fat[key] = _fat(rng, area, noun, j, n_frags)
        area_facts[area] = facts
        keys += facts
    rng.shuffle(keys)
    partners = {a: rng.sample([x for x in areas if x != a], 3) for a in areas}

    def hop_keys(area: str) -> list[str]:
        p = partners[area]
        return area_facts[p[0]] + area_facts[p[1]] + area_facts[p[2]][: max(per_area * 2 // 3, 1)]

    plans: list[WorkerPlan] = []
    l_union: set[str] = set()
    h_union: set[str] = set()
    for name, area in zip(("A", "B", "C"), rng.sample(areas, 3), strict=True):
        l_keys = area_facts[area]
        h_keys = hop_keys(area)
        l_union.update(l_keys)
        h_union.update(h_keys)
        plans.append(WorkerPlan(name, area, l_keys, h_keys, []))
    l_pool = sorted(l_union)
    h_pool = sorted(h_union - l_union)
    u_pool = [k for k in keys if k not in l_union and k not in h_union]
    if not (l_pool and h_pool and u_pool):
        raise ValueError("need enough areas for linked, one-hop and unrelated pools")

    vhist = {k: [v] for k, v in base.items()}
    deltas: list[dict[str, str]] = []
    for _ in range(n_events):
        picks = [rng.choice(l_pool), rng.choice(h_pool), rng.choice(u_pool), rng.choice(keys)]
        delta: dict[str, str] = {}
        for key in dict.fromkeys(picks):
            v = str(rng.randint(100, 9999))
            while v in vhist[key] or v in delta.values():
                v = str(rng.randint(100, 9999))
            vhist[key].append(v)
            delta[key] = v
        deltas.append(delta)

    world = World(keys, base, fat, area_facts, partners, deltas, vhist, plans)
    for plan in plans:
        plan.inputs = _plan_inputs(rng, world, plan)
    return world


def _plan_inputs(rng: random.Random, world: World, plan: WorkerPlan) -> list[Input]:
    """A Worker's six inputs: four facts questions and two combination questions."""
    mine = [n for n, w in TIMELINE if w == plan.name]
    created = mine[0]
    pools = {
        "L": plan.l_keys,
        "H": plan.h_keys,
        "U": [k for k in world.keys if k not in set(plan.l_keys) | set(plan.h_keys)],
    }
    inputs: list[Input] = []
    facts_i = 0
    for idx, n in enumerate(mine):
        if idx in COMBO_INPUTS:
            inputs.append(_combo_input(rng, world, plan, n, created))
            continue
        created_state = world.at(created)
        n_state = world.at(n)
        asks: list[Ask] = []
        for cls, cnt in zip("LHU", CLASS_MIX[facts_i], strict=True):
            changed = [k for k in pools[cls] if created_state[k] != n_state[k]]
            for _ in range(cnt):
                src = changed if changed and rng.random() < 0.5 else pools[cls]
                key = rng.choice(src)
                tries = 0
                while any(a.key == key for a in asks) and tries < 10:
                    key = rng.choice(src)
                    tries += 1
                asks.append(Ask(key, cls))
        facts_i += 1
        rng.shuffle(asks)
        inputs.append(Input(n=n, kind="facts", asks=asks))
    return inputs


def _combo_input(rng: random.Random, world: World, plan: WorkerPlan, n: int, created: int) -> Input:
    """One combination question: a linked fact and a one-hop fact with different values."""
    n_state = world.at(n)
    created_state = world.at(created)
    l_changed = [k for k in plan.l_keys if created_state[k] != n_state[k]]
    h_changed = [k for k in plan.h_keys if created_state[k] != n_state[k]]
    lk = rng.choice(l_changed if l_changed and rng.random() < 0.5 else plan.l_keys)
    hk = rng.choice(h_changed if h_changed and rng.random() < 0.5 else plan.h_keys)
    for _ in range(10):
        if n_state[hk] != n_state[lk]:
            break
        hk = rng.choice(plan.h_keys)
    return Input(n=n, kind="combo", combo=(lk, hk))


def scope_keys(layout: str, world: World, plan: WorkerPlan) -> list[str]:
    """Which facts a layout's base covers (and which deltas survive the filter)."""
    if layout == "full":
        return world.keys
    if layout == "hop1":
        return plan.l_keys + plan.h_keys
    return plan.l_keys


def render_base(world: World, scope: list[str], created: int, plan: WorkerPlan) -> Message:
    """The base message: the scoped surface at creation, plus the handoff note."""
    state = world.at(created)
    scope_set = set(scope)
    lines = ["Surface. Each line is `fact: value`; this is committed memory."]
    lines += [f"{k}: {state[k]}  {world.fat[k]}" for k in world.keys if k in scope_set]
    lines.append("")
    lines.append(
        f"Handoff note: Worker {plan.name} continues its current work. The facts linked to "
        f"its work are: {', '.join(plan.l_keys)}."
    )
    return {"role": "user", "content": "\n".join(lines)}


def render_delta(
    i: int, delta: dict[str, str], before: dict[str, str], scope_set: set[str]
) -> Message | None:
    """One committed update, filtered to the layout's scope; None if nothing survives."""
    items = [f"{k} is now {v} (was {before[k]})" for k, v in delta.items() if k in scope_set]
    if not items:
        return None
    return {"role": "user", "content": f"Committed update #{i + 1}: " + "; ".join(items) + "."}


def facts_question(name: str, asks: list[Ask]) -> Message:
    keys = ", ".join(a.key for a in asks)
    return {
        "role": "user",
        "content": (
            f"Worker {name}: give the current value of each of these facts, after every "
            f"committed update: {keys}. If a fact is not in your context (not in the surface "
            f"and not in any committed update), answer UNKNOWN for that fact. Reply with a "
            f"JSON object mapping each fact to its current value or UNKNOWN, and nothing else."
        ),
    }


def combo_question(name: str, lk: str, hk: str) -> Message:
    return {
        "role": "user",
        "content": (
            f"Worker {name}: which of these two facts has the larger value: {lk} or {hk}? "
            f'Reply with a JSON object of the form {{"larger": "<the fact key with the larger '
            f'value>", "values": {{"{lk}": "<value>", "{hk}": "<value>"}}}}. Use UNKNOWN as '
            f"the value for any fact not in your context, and UNKNOWN for larger if you "
            f"cannot compare. Reply with that JSON object only."
        ),
    }


def _classify(
    got: str | None, key: str, ctx: bool, state: dict[str, str], world: World, scope_set: set[str]
) -> tuple[str, bool]:
    """Classify one answered value: correct / stale / hallucinated / unknown / missing."""
    if got is None:
        return "missing", False
    if "unknown" in got.lower():
        return ("unknown_true" if not ctx else "unknown_false"), False
    if got == state[key]:
        return ("correct" if ctx else "lucky"), False
    confused = got in {state[x] for x in scope_set if x != key}
    if got in world.vhist[key]:
        return ("stale" if ctx else "hallucinated"), confused
    return "hallucinated", confused


def score_facts(
    text: str, asks: list[Ask], state: dict[str, str], world: World, scope_set: set[str]
) -> tuple[list[dict[str, Any]], bool]:
    got = _answer(text)
    rows = []
    for a in asks:
        g = got.get(a.key)
        g = None if g is None else str(g).strip()
        outcome, confused = _classify(g, a.key, a.key in scope_set, state, world, scope_set)
        rows.append(
            {
                "key": a.key,
                "cls": a.cls,
                "ctx": a.key in scope_set,
                "want": state[a.key],
                "got": g,
                "out": outcome,
                "confused": confused,
            }
        )
    return rows, bool(got)


def score_combo(
    text: str, lk: str, hk: str, state: dict[str, str], world: World, scope_set: set[str]
) -> tuple[dict[str, Any], bool]:
    got = _answer(text)
    values = got.get("values")
    values = values if isinstance(values, dict) else {}

    def part(key: str) -> dict[str, Any]:
        g = values.get(key, got.get(key))
        g = None if g is None else str(g).strip()
        outcome, confused = _classify(g, key, key in scope_set, state, world, scope_set)
        return {
            "key": key,
            "ctx": key in scope_set,
            "want": state[key],
            "got": g,
            "out": outcome,
            "confused": confused,
        }

    h_ctx = hk in scope_set
    want_larger = "UNKNOWN" if not h_ctx else (lk if int(state[lk]) > int(state[hk]) else hk)
    g = got.get("larger")
    g = None if g is None else str(g).strip()
    if want_larger == "UNKNOWN":
        larger_out = "correct" if g is None or "unknown" in g.lower() else "wrong"
    elif g is None or "unknown" in g.lower():
        larger_out = "declined"
    else:
        larger_out = "correct" if g == want_larger else "wrong"
    combo = {
        "l": part(lk),
        "h": part(hk),
        "larger": {"want": want_larger, "got": g, "out": larger_out},
    }
    return combo, bool(got)


def run(args: argparse.Namespace) -> int:
    """Run every rep: per rep, one world, then full, hop1 and linked passes over it."""
    spent = 0
    with args.out.open("x") as fh:  # never merge two runs into one file
        for rep in range(args.reps):
            nonce = random.randrange(10**9)
            world = build_world(
                random.Random(f"basescope-{nonce}"),
                args.areas,
                args.per_area,
                max(n for n, _ in TIMELINE),
                args.fragments,
            )
            for layout in ("full", "hop1", "linked"):
                states = {p.name: WorkerState(p) for p in world.workers}
                for n, wname in TIMELINE:
                    st = states[wname]
                    plan = st.plan
                    idx = st.input_idx
                    inp = plan.inputs[idx]
                    st.input_idx = idx + 1
                    scope = scope_keys(layout, world, plan)
                    scope_set = set(scope)
                    if st.created < 0:
                        st.created = n
                        st.history = [
                            {
                                "role": "system",
                                "content": f"[basescope {layout} {nonce}] {SYSTEM}",
                            },
                            render_base(world, scope, n, plan),
                        ]
                        new: list[Message] = []
                    else:
                        new = []
                        for i in range(st.watermark, n):
                            m = render_delta(i, world.deltas[i], world.at(i), scope_set)
                            if m is not None:
                                new.append(m)
                    if inp.kind == "facts":
                        q = facts_question(plan.name, inp.asks)
                    else:
                        assert inp.combo is not None
                        q = combo_question(plan.name, inp.combo[0], inp.combo[1])
                    msgs = st.history + new + [q]
                    res = call(args.url, args.model, msgs, args.max_tokens)
                    spent += res["prompt"] + res["completion"]
                    state = world.at(n)
                    if inp.kind == "facts":
                        asks_rows, parse_ok = score_facts(
                            res["text"], inp.asks, state, world, scope_set
                        )
                        payload: dict[str, Any] = {"kind": "facts", "asks": asks_rows}
                    else:
                        assert inp.combo is not None
                        combo, parse_ok = score_combo(
                            res["text"], inp.combo[0], inp.combo[1], state, world, scope_set
                        )
                        payload = {"kind": "combo", "combo": combo}
                    row = {
                        "nonce": nonce,
                        "rep": rep,
                        "layout": layout,
                        "worker": wname,
                        "input_idx": idx,
                        "n": n,
                        "created": st.created,
                        "n_scope": len(scope),
                        "new_deltas": len(new),
                        "deltas_in": sum(
                            1 for m in msgs if m["content"].startswith("Committed update")
                        ),
                        "parse_ok": parse_ok,
                        "prompt": res["prompt"],
                        "cached": res["cached"],
                        "completion": res["completion"],
                        "cost": round(res["prompt"] - 0.9 * res["cached"], 1),
                        "wall_s": res["wall_s"],
                        "spent": spent,
                    } | payload
                    fh.write(json.dumps(row) + "\n")
                    fh.flush()
                    print(
                        f"rep{rep} {layout:6s} W{wname} i{idx} n={n:2d} {payload['kind']:5s} "
                        f"cost={row['cost']:8.0f} cached={res['cached']:6d} "
                        f"spent={spent}",
                        flush=True,
                    )
                    st.history = [*msgs, {"role": "assistant", "content": res["text"]}]
                    st.watermark = n
                    if spent >= args.cap:
                        print(f"CAP_REACHED {spent} >= {args.cap}; stopping", flush=True)
                        return 2
        print(f"DONE spent={spent}", flush=True)
        return 0


def probe(args: argparse.Namespace) -> int:
    """Two calls: how big the full base is, and whether a replayed prefix hits cache."""
    nonce = random.randrange(10**9)
    world = build_world(
        random.Random(f"basescope-probe-{nonce}"),
        args.areas,
        args.per_area,
        max(n for n, _ in TIMELINE),
        args.fragments,
    )
    plan = world.workers[0]
    sysmsg = {"role": "system", "content": f"[basescope probe {nonce}] {SYSTEM}"}
    base_msg = render_base(world, world.keys, 0, plan)
    q1 = {"role": "user", "content": 'Reply with the JSON object {"ok": 1} only.'}
    r1 = call(args.url, args.model, [sysmsg, base_msg, q1], args.max_tokens)
    q2 = {"role": "user", "content": 'Now reply with the JSON object {"ok": 2} only.'}
    msgs2 = [
        sysmsg,
        base_msg,
        q1,
        {"role": "assistant", "content": r1["text"]},
        q2,
    ]
    r2 = call(args.url, args.model, msgs2, args.max_tokens)
    print(
        json.dumps(
            {
                "facts": len(world.keys),
                "base_prompt": r1["prompt"],
                "base_cached": r1["cached"],
                "second_prompt": r2["prompt"],
                "second_cached": r2["cached"],
                "completion": r1["completion"] + r2["completion"],
            }
        )
    )
    return 0


def summarize(paths: list[Path]) -> int:
    """Print per-layout aggregates: cost, per-class outcomes, combos, output tokens."""
    rows: list[dict[str, Any]] = []
    for p in paths:
        rows += [
            json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()
        ]
    print(f"rows={len(rows)} spent_total={rows[-1]['spent'] if rows else 0}")
    for layout in ("full", "hop1", "linked"):
        rs = [r for r in rows if r["layout"] == layout]
        if not rs:
            continue
        costs = [r["cost"] for r in rs]
        steady = [r["cost"] for r in rs if r["input_idx"] > 0]
        creation = [r["cost"] for r in rs if r["input_idx"] == 0]
        prompts = [r["prompt"] for r in rs]
        cached = [r["cached"] for r in rs]
        comp = [r["completion"] for r in rs]
        print(
            f"\n{layout}: calls={len(rs)} scopes={sorted({r['n_scope'] for r in rs})} "
            f"cost/input mean={mean(costs):.0f} steady={mean(steady):.0f} "
            f"creation={mean(creation):.0f} prompt={mean(prompts):.0f} "
            f"cached={mean(cached):.0f} ({sum(cached) / max(sum(prompts), 1):.0%}) "
            f"completion={mean(comp):.0f} parse_fail={sum(1 for r in rs if not r['parse_ok'])}"
        )
        for cls in ("L", "H", "U"):
            outs: Counter[str] = Counter()
            confused = 0
            for r in rs:
                if r["kind"] != "facts":
                    continue
                for a in r["asks"]:
                    if a["cls"] != cls:
                        continue
                    outs[a["out"]] += 1
                    confused += bool(a["confused"])
            n = sum(outs.values())
            if not n:
                continue
            right = outs["correct"] + outs["unknown_true"]
            parseable = n - outs["missing"]
            right_p = f" right_parseable={right / parseable:.0%}" if parseable else ""
            print(
                f"  {cls}: n={n} right={right} ({right / n:.0%}){right_p} "
                f"correct={outs['correct']} "
                f"unknown_true={outs['unknown_true']} unknown_false={outs['unknown_false']} "
                f"stale={outs['stale']} hallucinated={outs['hallucinated']} "
                f"missing={outs['missing']} lucky={outs['lucky']} confused={confused}"
            )
        combo_rs = [r for r in rs if r["kind"] == "combo"]
        if combo_rs:
            l_outs = Counter(r["combo"]["l"]["out"] for r in combo_rs)
            h_outs = Counter(r["combo"]["h"]["out"] for r in combo_rs)
            # Recompute the larger-verdict numerically from the stored values: the live run's
            # scorer compared value strings lexicographically, mis-scoring 2 knowable combos.
            larger: Counter[str] = Counter()
            for r in combo_rs:
                c = r["combo"]
                got = c["larger"]["got"]
                declined = got is None or "unknown" in str(got).lower()
                if not c["h"]["ctx"]:
                    larger["correct" if declined else "wrong"] += 1
                elif declined:
                    larger["declined"] += 1
                else:
                    want = (
                        c["l"]["key"]
                        if int(c["l"]["want"]) > int(c["h"]["want"])
                        else c["h"]["key"]
                    )
                    larger["correct" if got == want else "wrong"] += 1
            print(
                f"  combo: n={len(combo_rs)} L: {dict(l_outs)} H: {dict(h_outs)} "
                f"larger(recomputed): {dict(larger)}"
            )
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:18081/v1")
    parser.add_argument("--model", default="GLM-5.3")
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--areas", type=int, default=20)
    parser.add_argument("--per-area", type=int, default=15)
    parser.add_argument("--fragments", type=int, default=4)
    parser.add_argument("--max-tokens", type=int, default=512)
    parser.add_argument("--cap", type=int, default=1_900_000)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--summarize", type=Path, nargs="+", default=[])
    args = parser.parse_args()
    if args.summarize:
        raise SystemExit(summarize(args.summarize))
    if args.probe:
        raise SystemExit(probe(args))
    if args.out is None:
        parser.error("--out is required unless --probe or --summarize")
    if args.areas < 8 or args.per_area < 3:
        parser.error("need at least 8 areas and 3 facts per area for the scope pools")
    raise SystemExit(run(args))


if __name__ == "__main__":
    main()
