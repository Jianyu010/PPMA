"""Session-routing experiment on the owner's real PPMA data, kept on this machine (#785).

Replays the events PPMA ingested (SQLite data dir, opened read-only) and asks four routers
where each event should go: an existing session (a work lane) or a fresh one. Ground truth
comes from app identifiers the routers never see: a GitHub issue with its PRs, branches and
commits (joined by `#n` references and `<n>-` branch names), a Gmail thread, a calendar
event. An event is `fresh` when it is the first of its lane.

Routers: skeleton links (entries the event touches, as the Ingestor linked them), embedding
similarity to the lane's rolling summary (centroid of its events so far) or to a summary
frozen at the lane's first event, similarity to the lane's latest event, and the hybrid
(a unique skeleton link, else rolling summary). Embeddings are the fake bag-of-words or a
local Ollama model (`--embed ollama:bge-m3`). The fresh threshold is fitted on the earliest
`--calibrate` share of events and scored on the rest.

Privacy: the data never leaves this machine. The script reads the database read-only,
refuses a non-loopback Ollama URL, keeps its embedding cache under `--cache-dir` (mode 0600),
and prints only aggregate counts and rates, never event text, titles or identifiers.

Run: python scripts/session_routing_real.py [--db PATH] [--embed fake|ollama:bge-m3] [--json]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import operator
import os
import re
import sqlite3
import tempfile
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

FRESH = "fresh"
DEFAULT_DB = Path.home() / ".local/share/ppma/ppma.sqlite"
DEFAULT_CACHE = Path.home() / ".cache/ppma-routing-eval"
OLLAMA_URL = "http://127.0.0.1:11434"
LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
ISSUE_REF = re.compile(r"#(\d{1,5})\b")
BRANCH_REF = re.compile(r"(?:^|/)(\d{1,5})(?:-|$)")
AGE_BUCKETS: tuple[tuple[str, int, int], ...] = (
    ("1", 1, 1),
    ("2-4", 2, 4),
    ("5-9", 5, 9),
    ("10+", 10, 10**9),
)
Vector = Sequence[float] | Counter[str]


@dataclass(frozen=True)
class Event:
    """One ingested event: what a router may read, plus its hidden lane."""

    seq: int
    domain: str
    text: str
    touched: frozenset[str]
    lane: str


@dataclass
class Lane:
    """A session as the routers see it: anchors and embeddings of its events so far."""

    anchors: set[str] = field(default_factory=set)
    first: Vector | None = None
    latest: Vector | None = None
    total: list[float] | Counter[str] | None = None
    total_norm: float = 0.0
    count: int = 0


# --- loading -------------------------------------------------------------------------------


def _code_lane(payload: dict[str, Any], known: frozenset[tuple[str, str]]) -> str | None:
    """Join an issue, the PRs that cite it and the branches named after it.

    `known` holds the (repo, number) of every issue and PR the ledger reports. A PR joins
    the first issue its title cites that the ledger knows, else its own lane; a branch joins
    a number only when the ledger knows it, so dates or versions in branch names never
    invent a lane.
    """
    repo = str(payload.get("repo") or "")
    if "number" in payload:
        number = str(payload["number"])
        if payload.get("kind") == "pr":
            cited = ISSUE_REF.findall(str(payload.get("title") or ""))
            number = next((n for n in cited if (repo, n) in known and n != number), number)
        return f"code:{repo}#{number}"
    branch = str(payload.get("branch") or payload.get("to") or "")
    if not branch:
        return None
    named = BRANCH_REF.search(branch)
    if named and (repo, named.group(1)) in known:
        return f"code:{repo}#{named.group(1)}"
    return f"code:{repo}@{branch}"


def _lane_and_text(
    message: dict[str, Any], known: frozenset[tuple[str, str]]
) -> tuple[str, str, str] | None:
    """Return (domain, lane, router-visible text), or None for events with no lane."""
    kind = str(message.get("type") or "")
    payload: dict[str, Any] = message.get("payload") or {}
    if kind.startswith("code."):
        lane = _code_lane(payload, known)
        parts = (payload.get("title"), payload.get("subject"), payload.get("branch"))
        verb = kind.removeprefix("code.").replace("_", " ")
        return ("code", lane, " ".join([verb, *(str(p) for p in parts if p)])) if lane else None
    if kind == "gmail.message_received" and payload.get("thread_id"):
        headers = payload.get("headers") or {}
        text = f"{headers.get('subject') or ''} {payload.get('snippet') or ''}"
        return "mail", f"mail:{payload['thread_id']}", text
    if kind == "gcal.event_changed" and payload.get("upstream_id"):
        return "calendar", f"cal:{payload['upstream_id']}", str(payload.get("title") or "")
    return None


def _touched(db: sqlite3.Connection) -> dict[str, set[str]]:
    """Entries each event touches: entries citing it as evidence, and entries its
    decisions produced (the links the Ingestor committed)."""
    kinds: dict[str, str] = {}
    links: list[tuple[str, str, str]] = []
    for key, value in db.execute("select key, value_json from state where key like 'skeleton/%'"):
        data = json.loads(value)
        if not isinstance(data, dict):
            continue
        parts = key.split("/")
        if parts[1] == "nodes" and "node_id" in data and "kind" in data:
            kinds[data["node_id"]] = data["kind"]
        elif parts[1] == "links" and len(parts) == 5 and "kind" in data and "to" in data:
            links.append((parts[2], data["kind"], data["to"]))
    caused: dict[str, set[str]] = defaultdict(set)
    touched: dict[str, set[str]] = defaultdict(set)
    for src, kind, dst in links:
        if kind == "caused" and kinds.get(src) == "decision" and kinds.get(dst) == "event":
            caused[src].add(dst)
        elif kind == "evidence" and kinds.get(src) == "entry":
            touched[dst].add(src)
    for src, kind, dst in links:
        if kind == "produced" and kinds.get(dst) == "entry":
            for event in caused.get(src, ()):
                touched[event].add(dst)
    touched["__event_nodes__"] = {n for n, k in kinds.items() if k == "event"}
    return touched


def load_events(db_path: Path) -> tuple[list[Event], Counter[str]]:
    """Ingested events with a lane, in ledger order, and counts of what was left out."""
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        touched = _touched(db)
        ingested = touched.pop("__event_nodes__")
        events: list[Event] = []
        skipped: Counter[str] = Counter()
        rows = [
            (seq, message_id, json.loads(raw))
            for seq, message_id, raw in db.execute(
                "select seq, message_id, message_json from events order by seq"
            )
        ]
        known = frozenset(
            (str(payload.get("repo") or ""), str(payload["number"]))
            for _, _, message in rows
            if str(message.get("type") or "").startswith("code.")
            and "number" in (payload := message.get("payload") or {})
        )
        for seq, message_id, message in rows:
            if message_id not in ingested:
                skipped["not ingested"] += 1
                continue
            found = _lane_and_text(message, known)
            if found is None:
                skipped["no lane"] += 1
                continue
            domain, lane, text = found
            events.append(Event(seq, domain, text[:600], frozenset(touched[message_id]), lane))
        return events, skipped
    finally:
        db.close()


# --- embeddings ----------------------------------------------------------------------------


def fake_embed(texts: Sequence[str]) -> list[Counter[str]]:
    """Deterministic lexical stand-in, not a semantic model."""
    return [Counter(re.findall(r"[a-z0-9]+", text.lower())) for text in texts]


def ollama_embedder(model: str, url: str, cache_dir: Path) -> Callable[[Sequence[str]], list[Any]]:
    """Embed through a loopback Ollama, caching vectors locally with owner-only access."""
    host = urllib.parse.urlparse(url).hostname or ""
    if host not in LOOPBACK:
        raise SystemExit(f"refusing non-loopback embedding host {host!r}: data stays local")
    try:
        cache_dir.mkdir(parents=True, mode=0o700, exist_ok=True)  # an existing dir keeps its mode
    except (FileExistsError, NotADirectoryError):
        raise SystemExit(f"--cache-dir {cache_dir} is not a directory") from None
    cache_path = cache_dir / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', model)}.json"
    cache: dict[str, list[float]] = (
        json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    )

    def embed(texts: Sequence[str]) -> list[Any]:
        keys = [hashlib.sha256(t.encode()).hexdigest() for t in texts]
        missing = sorted({k: t for k, t in zip(keys, texts, strict=True) if k not in cache}.items())
        for start in range(0, len(missing), 64):
            batch = missing[start : start + 64]
            body = json.dumps({"model": model, "input": [t for _, t in batch]}).encode()
            request = urllib.request.Request(
                f"{url}/api/embed", body, {"Content-Type": "application/json"}
            )
            with urllib.request.urlopen(request, timeout=600) as response:
                vectors = json.load(response)["embeddings"]
            cache.update({k: v for (k, _), v in zip(batch, vectors, strict=True)})
        if missing:
            _write_private(cache_path, cache)
        return [cache[k] for k in keys]

    return embed


def _write_private(path: Path, data: object) -> None:
    """Write owner-only, through a temporary file, so an interrupted run keeps the old copy."""
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            os.fchmod(out.fileno(), 0o600)
            json.dump(data, out)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
    os.chmod(path, 0o600)


def _norm(vector: Vector) -> float:
    values = vector.values() if isinstance(vector, Counter) else vector
    return math.sqrt(sum(v * v for v in values))


def _unit(vector: Vector) -> Vector:
    """Dense vectors are normalised once so similarity is a plain dot product."""
    if isinstance(vector, Counter):
        return vector
    norm = _norm(vector)
    return [v / norm for v in vector] if norm else list(vector)


def _dot(left: Vector, right: Vector) -> float:
    if isinstance(left, Counter) and isinstance(right, Counter):
        return float(sum(n * right.get(t, 0) for t, n in left.items()))
    return float(sum(map(operator.mul, left, right)))


def cosine(left: Vector, right: Vector, right_norm: float | None = None) -> float:
    """Cosine similarity for dense vectors or bag-of-words counters."""
    norms = _norm(left) * (_norm(right) if right_norm is None else right_norm)
    return _dot(left, right) / norms if norms else 0.0


def _add(total: list[float] | Counter[str] | None, vector: Vector) -> list[float] | Counter[str]:
    if isinstance(vector, Counter):
        merged: Counter[str] = Counter(total if isinstance(total, Counter) else {})
        merged.update(vector)
        return merged
    if total is None or isinstance(total, Counter):
        return list(vector)
    return [a + b for a, b in zip(total, vector, strict=True)]


# --- routing -------------------------------------------------------------------------------


def skeleton_route(event: Event, lanes: dict[str, Lane]) -> tuple[str, str]:
    """(prediction, reason): the one lane whose anchors the event touches, else fresh."""
    if not event.touched:
        return FRESH, "no links"
    hits = [lane for lane, state in lanes.items() if event.touched & state.anchors]
    if len(hits) == 1:
        return hits[0], "unique"
    return FRESH, ("conflict" if hits else "no match")


def similarity_route(vector: Vector, lanes: dict[str, Lane], which: str) -> tuple[str, float]:
    """The most similar lane by its rolling, frozen or latest embedding, with the score."""
    best, score = FRESH, -1.0
    for lane, state in lanes.items():
        other = {"rolling": state.total, "frozen": state.first, "latest": state.latest}[which]
        if other is None:
            continue
        value = cosine(vector, other, state.total_norm if which == "rolling" else None)
        if value > score:
            best, score = lane, value
    return best, score


def replay(events: Sequence[Event], vectors: Sequence[Vector]) -> list[dict[str, Any]]:
    """Route every event against the lanes seen before it; record raw decisions."""
    lanes: dict[str, Lane] = {}
    rows: list[dict[str, Any]] = []
    for event, raw in zip(events, vectors, strict=True):
        vector = _unit(raw)
        expected = event.lane if event.lane in lanes else FRESH
        skeleton, reason = skeleton_route(event, lanes)
        row: dict[str, Any] = {
            "index": len(rows),
            "domain": event.domain,
            "expected": expected,
            "age": lanes[event.lane].count if event.lane in lanes else 0,
            "skeleton": skeleton,
            "skeleton_reason": reason,
        }
        for which in ("rolling", "frozen", "latest"):
            row[which] = similarity_route(vector, lanes, which)
        rows.append(row)
        state = lanes.setdefault(event.lane, Lane())
        state.anchors |= event.touched
        state.first = state.first if state.first is not None else vector
        state.latest = vector
        state.total = _add(state.total, vector)
        state.total_norm = _norm(state.total)
        state.count += 1
    return rows


def decide(row: dict[str, Any], method: str, thresholds: dict[str, float]) -> str:
    """Turn a replayed row into one method's prediction."""
    if method == "skeleton":
        return str(row["skeleton"])
    if method == "hybrid":
        if row["skeleton_reason"] == "unique":
            return str(row["skeleton"])
        method = "rolling"
    lane, score = row[method]
    return str(lane) if score >= thresholds[method] else FRESH


def fit_thresholds(rows: Sequence[dict[str, Any]]) -> dict[str, float]:
    """Pick each similarity router's fresh threshold to maximise accuracy on these rows."""
    fitted: dict[str, float] = {}
    for method in ("rolling", "frozen", "latest"):
        grid = sorted({round(row[method][1], 3) for row in rows} | {0.0, 1.01})
        fitted[method] = max(
            grid,
            key=lambda t: sum(decide(r, method, {method: t}) == r["expected"] for r in rows),
        )
    return fitted


# --- local audit of disagreements ----------------------------------------------------------

AUDIT_PROMPT = (
    "You check a router for a personal assistant. A session is one ongoing piece of work. "
    "Below are the most recent items of a session, then a new item. Is the new item part of "
    "the same piece of work, so the session should handle it? Answer JSON only: "
    '{{"same_work": true}} or {{"same_work": false}}.\n\nSession items:\n{session}\n\n'
    "New item:\n{event}"
)


def ollama_judge(model: str, url: str) -> Callable[[str], bool | None]:
    """A loopback Ollama chat model answering one yes/no question; None when unparseable."""
    host = urllib.parse.urlparse(url).hostname or ""
    if host not in LOOPBACK:
        raise SystemExit(f"refusing non-loopback judge host {host!r}: data stays local")

    def judge(prompt: str) -> bool | None:
        body = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "think": False,
            "format": "json",
            "options": {"temperature": 0},
        }
        request = urllib.request.Request(
            f"{url}/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(request, timeout=600) as response:
            content = json.load(response)["message"]["content"]
        try:
            verdict = json.loads(content).get("same_work")
        except (ValueError, AttributeError):
            return None
        return verdict if isinstance(verdict, bool) else None

    return judge


def audit(
    events: Sequence[Event],
    rows: Sequence[dict[str, Any]],
    predictions: Sequence[str],
    judge: Callable[[str], bool | None],
    per_kind: int,
) -> dict[str, dict[str, int]]:
    """Ask a local judge whether routed-but-labelled-wrong events are really the same work.

    `routed_fresh`: the label says fresh (first of its lane) but the router chose a lane;
    `wrong_session`: the label names one lane and the router chose another. Only counts leave.
    """
    history: dict[str, list[int]] = defaultdict(list)
    for index, event in enumerate(events):
        history[event.lane].append(index)
    cases: dict[str, list[tuple[int, str]]] = {"routed_fresh": [], "wrong_session": []}
    for row, predicted in zip(rows, predictions, strict=True):
        if predicted == FRESH or predicted == row["expected"]:
            continue
        kind = "routed_fresh" if row["expected"] == FRESH else "wrong_session"
        cases[kind].append((row["index"], predicted))
    result: dict[str, dict[str, int]] = {}
    for kind, picked in cases.items():
        counts = Counter({"cases": len(picked)})
        step = max(1, len(picked) // per_kind) if per_kind else len(picked) + 1
        for index, lane in picked[::step][:per_kind]:
            prior = [i for i in history[lane] if i < index][-5:]
            prompt = AUDIT_PROMPT.format(
                session="\n".join(f"- {events[i].text[:300]}" for i in prior),
                event=events[index].text[:300],
            )
            verdict = judge(prompt)
            counts["judged"] += 1
            counts[
                "same_work" if verdict else ("unclear" if verdict is None else "other_work")
            ] += 1
        result[kind] = dict(counts)
    return result


# --- scoring -------------------------------------------------------------------------------


def score(rows: Sequence[dict[str, Any]], predictions: Sequence[str]) -> dict[str, Any]:
    """Accuracy, the fresh class, and the two ways of getting an existing session wrong."""
    pairs = list(zip((r["expected"] for r in rows), predictions, strict=True))
    existing = [(e, p) for e, p in pairs if e != FRESH]
    to_session = [(e, p) for e, p in pairs if p != FRESH]
    pred_fresh = sum(p == FRESH for _, p in pairs)
    true_fresh = sum(e == FRESH for e, _ in pairs)
    both_fresh = sum(e == p == FRESH for e, p in pairs)
    return {
        "n": len(pairs),
        "accuracy": _rate(sum(e == p for e, p in pairs), len(pairs)),
        "fresh_precision": _rate(both_fresh, pred_fresh),
        "fresh_recall": _rate(both_fresh, true_fresh),
        "session_precision": _rate(sum(e == p for e, p in to_session), len(to_session)),
        "session_recall": _rate(sum(e == p for e, p in existing), len(existing)),
        "wrong_session": _rate(sum(p not in (e, FRESH) for e, p in existing), len(existing)),
        "missed_to_fresh": _rate(sum(p == FRESH for _, p in existing), len(existing)),
    }


def _rate(hit: int, total: int) -> float | None:
    return round(hit / total, 3) if total else None


METHODS = ("skeleton", "rolling", "frozen", "latest", "hybrid")


def evaluate(
    events: Sequence[Event],
    vectors: Sequence[Vector],
    calibrate: float,
    judge: Callable[[str], bool | None] | None = None,
    audit_n: int = 0,
) -> dict[str, Any]:
    """Fit thresholds on the earliest events, then score every router on the rest."""
    if not 0.0 <= calibrate < 1.0:
        raise ValueError("calibrate must be in [0, 1)")
    rows = replay(events, vectors)
    cut = int(len(rows) * calibrate)
    fitted = fit_thresholds(rows[:cut])
    test = rows[cut:]
    report: dict[str, Any] = {"thresholds": fitted, "methods": {}, "skeleton_reasons": {}}
    for method in METHODS:
        predictions = [decide(r, method, fitted) for r in test]
        per_domain = {
            domain: score(
                [r for r in test if r["domain"] == domain],
                [p for r, p in zip(test, predictions, strict=True) if r["domain"] == domain],
            )
            for domain in sorted({r["domain"] for r in test})
        }
        by_age = {}
        for label, low, high in AGE_BUCKETS:
            picked = [
                (r, p) for r, p in zip(test, predictions, strict=True) if low <= r["age"] <= high
            ]
            by_age[label] = score([r for r, _ in picked], [p for _, p in picked])
        report["methods"][method] = {
            "all": score(test, predictions),
            "by_domain": per_domain,
            "by_lane_age": by_age,
        }
        if judge is not None and method in ("skeleton", "rolling", "hybrid"):
            report["methods"][method]["audit"] = audit(events, test, predictions, judge, audit_n)
    existing = [r for r in test if r["expected"] != FRESH]
    report["skeleton_reasons"] = dict(Counter(r["skeleton_reason"] for r in existing))
    report["skeleton_reasons_fresh"] = dict(
        Counter(r["skeleton_reason"] for r in test if r["expected"] == FRESH)
    )
    return report


def describe(events: Sequence[Event], skipped: Counter[str]) -> dict[str, Any]:
    """Shape of the replayed set, counts only."""
    lanes = Counter(e.lane for e in events)
    domains = Counter(e.domain for e in events)
    return {
        "events": len(events),
        "skipped": dict(skipped),
        "by_domain": dict(domains),
        "lanes": len(lanes),
        "lanes_by_domain": dict(Counter(lane.split(":", 1)[0] for lane in lanes)),
        "events_with_links": sum(bool(e.touched) for e in events),
        "lane_size_p50_max": _p50_max(list(lanes.values())),
    }


def _p50_max(values: list[int]) -> tuple[int, int]:
    values.sort()
    return (values[len(values) // 2], values[-1]) if values else (0, 0)


def markdown(report: dict[str, Any]) -> str:
    """Aggregate tables only."""
    out = [
        "| Router | Acc. | Session P | Session R | Wrong session | Missed → fresh | "
        "Fresh P | Fresh R |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for method, result in report["methods"].items():
        s = result["all"]
        out.append(
            f"| {method} | {s['accuracy']} | {s['session_precision']} | {s['session_recall']} | "
            f"{s['wrong_session']} | {s['missed_to_fresh']} | {s['fresh_precision']} | "
            f"{s['fresh_recall']} |"
        )
    out += ["", "Session recall by lane age (events already in the lane):", ""]
    out.append("| Router | " + " | ".join(b for b, _, _ in AGE_BUCKETS) + " |")
    out.append("| --- |" + " ---: |" * len(AGE_BUCKETS))
    for method, result in report["methods"].items():
        cells = [str(result["by_lane_age"][b]["session_recall"]) for b, _, _ in AGE_BUCKETS]
        out.append(f"| {method} | " + " | ".join(cells) + " |")
    out += ["", "Accuracy by domain:", ""]
    domains = sorted(next(iter(report["methods"].values()))["by_domain"])
    out.append("| Router | " + " | ".join(domains) + " |")
    out.append("| --- |" + " ---: |" * len(domains))
    for method, result in report["methods"].items():
        out.append(
            f"| {method} | "
            + " | ".join(str(result["by_domain"][d]["accuracy"]) for d in domains)
            + " |"
        )
    return "\n".join(out)


def _calibrate_share(value: str) -> float:
    share = float(value)
    if not 0.0 <= share < 1.0:
        raise argparse.ArgumentTypeError("must be in [0, 1)")
    return share


def _ollama_model(flag: str, value: str) -> str:
    """The model of an `ollama:<model>` value, or a usage error."""
    backend, _, model = value.partition(":")
    if backend != "ollama" or not model:
        raise SystemExit(f"{flag} must be ollama:<model>, got {value!r}")
    return model


def main(argv: Iterable[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--embed", default="fake", help="fake | ollama:<model>")
    parser.add_argument("--ollama-url", default=OLLAMA_URL)
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--calibrate", type=_calibrate_share, default=0.3)
    parser.add_argument("--audit", default="", help="ollama:<chat model> to judge disagreements")
    parser.add_argument("--audit-n", type=int, default=40, help="cases judged per kind and router")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)
    embed_model = None if args.embed == "fake" else _ollama_model("--embed", args.embed)
    judge = (
        ollama_judge(_ollama_model("--audit", args.audit), args.ollama_url) if args.audit else None
    )
    events, skipped = load_events(args.db)
    texts = [e.text for e in events]
    if embed_model is None:
        vectors: list[Any] = fake_embed(texts)
    else:
        vectors = ollama_embedder(embed_model, args.ollama_url, args.cache_dir)(texts)
    report = {
        "embedding": args.embed,
        "data": describe(events, skipped),
        **evaluate(
            events,
            vectors,
            args.calibrate,
            judge,
            args.audit_n,
        ),
    }
    print(json.dumps(report, indent=2) if args.json else markdown(report))
    if not args.json:
        print("\n" + json.dumps({k: report[k] for k in ("embedding", "data", "thresholds")}))
        audits = {m: r["audit"] for m, r in report["methods"].items() if "audit" in r}
        if audits:
            print(json.dumps({"audit": audits}))
        print(
            json.dumps(
                {
                    "skeleton_reasons_existing": report["skeleton_reasons"],
                    "skeleton_reasons_fresh": report["skeleton_reasons_fresh"],
                }
            )
        )


if __name__ == "__main__":
    main()
