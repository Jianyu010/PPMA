"""Offline, synthetic session-routing comparison for issue #785.

Run: python scripts/evaluate_session_routing.py [--json]
The deterministic bag-of-words adapter is a *fake* embedding, not evidence about
provider embedding quality or real-session latency. No model, network, or user data.
"""

import argparse
import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

Phase = Literal["baseline", "drift"]
Method = Literal["skeleton", "summary", "latest", "hybrid"]
METHODS: tuple[Method, ...] = ("skeleton", "summary", "latest", "hybrid")
PHASES: tuple[Phase, ...] = ("baseline", "drift")
FRESH = "fresh"
# Fixed before looking at the evaluation labels: do not optimize on test cases.
MIN_COSINE = 0.15
MIN_MARGIN = 0.05
STOPWORDS = frozenset({"a", "an", "and", "at", "for", "in", "is", "of", "on", "the", "to", "with"})
FIXTURE = Path(__file__).resolve().parents[1] / "tests/runtime/fixtures/session_routing.json"


@dataclass(frozen=True)
class Session:
    """One session's skeleton anchors and two candidate embedding inputs."""

    id: str
    anchors: frozenset[str]
    summary: str
    latest: str
    drift_summary: str
    drift_latest: str


@dataclass(frozen=True)
class Case:
    """A labeled, synthetic incoming event (expected is never passed to a router)."""

    id: str
    phase: Phase
    text: str
    touched: tuple[str, ...]
    expected: str


def load_fixture(path: Path = FIXTURE) -> tuple[tuple[Session, ...], tuple[Case, ...]]:
    """Reject malformed fixtures and accidental label leakage or duplicate cases."""
    raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    for item in raw["sessions"]:
        if (
            not isinstance(item.get("id"), str)
            or not item["id"].strip()
            or not isinstance(item.get("anchors"), list)
            or not item["anchors"]
            or any(not isinstance(anchor, str) or not anchor.strip() for anchor in item["anchors"])
        ):
            raise ValueError("sessions need a nonempty id and anchors")
    sessions = tuple(
        Session(
            id=item["id"],
            anchors=frozenset(item["anchors"]),
            summary=item.get("summary"),
            latest=item.get("latest"),
            drift_summary=item.get("drift_summary"),
            drift_latest=item.get("drift_latest"),
        )
        for item in raw["sessions"]
    )
    cases = tuple(
        Case(
            id=item["id"],
            phase=item["phase"],
            text=item["text"],
            touched=tuple(item["touched"]),
            expected=item["expected"],
        )
        for item in raw["cases"]
    )
    ids = {s.id for s in sessions}
    if not sessions or len(ids) != len(sessions) or FRESH in ids:
        raise ValueError("session IDs must be unique, nonempty, and not 'fresh'")
    if len({c.id for c in cases}) != len(cases) or not cases:
        raise ValueError("case IDs must be unique and nonempty")
    if any(c.phase not in PHASES or c.expected not in ids | {FRESH} for c in cases):
        raise ValueError("unknown phase or expected session")
    if any(
        not s.anchors
        or any(
            not isinstance(value, str) or not value.strip()
            for value in (s.summary, s.latest, s.drift_summary, s.drift_latest)
        )
        for s in sessions
    ):
        raise ValueError("sessions need nonempty anchors and summary/latest/drift fields")
    return sessions, cases


def fake_embedding(text: str) -> Counter[str]:
    """Deterministic lexical stand-in, deliberately not a real embedding model."""
    return Counter(
        token for token in re.findall(r"[a-z0-9]+", text.lower()) if token not in STOPWORDS
    )


def cosine(left: Counter[str], right: Counter[str]) -> float:
    """Cosine similarity for the fake bag-of-words embedding."""
    dot = sum(count * right.get(token, 0) for token, count in left.items())
    norm = math.sqrt(sum(v * v for v in left.values()) * sum(v * v for v in right.values()))
    return dot / norm if norm else 0.0


def _best(scores: dict[str, float], *, minimum: float, margin: float) -> str:
    """Abstain on weak or ambiguous evidence rather than force a wrong session."""
    ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
    if not ranked or ranked[0][1] < minimum:
        return FRESH
    if len(ranked) > 1 and ranked[0][1] - ranked[1][1] < margin:
        return FRESH
    return ranked[0][0]


def _linked_sessions(touched: tuple[str, ...], sessions: tuple[Session, ...]) -> tuple[str, ...]:
    """Return every linked session; evidence for two sessions is a conflict."""
    touched_set = set(touched)
    return tuple(session.id for session in sessions if touched_set & session.anchors)


def skeleton_route(touched: tuple[str, ...], sessions: tuple[Session, ...]) -> str:
    """Return a single linked session; abstain on missing or conflicting anchors."""
    matches = _linked_sessions(touched, sessions)
    return matches[0] if len(matches) == 1 else FRESH


def semantic_route(
    text: str, sessions: tuple[Session, ...], phase: Phase, *, field: Literal["summary", "latest"]
) -> str:
    """Compare fake embeddings of event text with summary or latest output."""
    event_vector = fake_embedding(text)
    scores = {
        s.id: cosine(
            event_vector,
            fake_embedding(
                (s.drift_summary if phase == "drift" else s.summary)
                if field == "summary"
                else (s.drift_latest if phase == "drift" else s.latest)
            ),
        )
        for s in sessions
    }
    return _best(scores, minimum=MIN_COSINE, margin=MIN_MARGIN)


def route(method: Method, case: Case, sessions: tuple[Session, ...]) -> str:
    """Return one session or fresh; never consult case.expected."""
    if method in ("skeleton", "hybrid"):
        matches = _linked_sessions(case.touched, sessions)
        # A conflicting skeleton is positive *ambiguous* evidence, not absence
        # of evidence. Hybrid may fall back to text only when no links matched.
        if matches:
            return matches[0] if len(matches) == 1 else FRESH
        if method == "skeleton":
            return FRESH
    field: Literal["summary", "latest"] = "latest" if method == "latest" else "summary"
    return semantic_route(case.text, sessions, case.phase, field=field)


def score(
    cases: tuple[Case, ...], predictions: tuple[str, ...], labels: tuple[str, ...]
) -> dict[str, Any]:
    """Compute per-class precision/recall and macro metrics, including fresh."""
    if not cases or len(cases) != len(predictions):
        raise ValueError("nonempty cases and equal-length predictions required")
    if any(pred not in labels for pred in predictions):
        raise ValueError("prediction outside label set")
    if any(case.expected not in labels for case in cases):
        raise ValueError("expected label outside label set")
    by_class: dict[str, dict[str, float | int]] = {}
    for label in labels:
        tp = sum(
            c.expected == label and pred == label
            for c, pred in zip(cases, predictions, strict=True)
        )
        predicted = sum(pred == label for pred in predictions)
        actual = sum(c.expected == label for c in cases)
        by_class[label] = {
            "support": actual,
            "precision": round(tp / predicted, 4) if predicted else 0.0,
            "recall": round(tp / actual, 4) if actual else 0.0,
        }
    predicted_labels = set(predictions)
    precision_values = [
        float(metric["precision"])
        for label, metric in by_class.items()
        if label in predicted_labels
    ]
    recall_values = [float(metric["recall"]) for metric in by_class.values() if metric["support"]]
    return {
        "cases": len(cases),
        "accuracy": round(
            sum(c.expected == pred for c, pred in zip(cases, predictions, strict=True))
            / len(cases),
            4,
        ),
        "macro_precision": round(sum(precision_values) / len(precision_values), 4)
        if precision_values
        else 0.0,
        "macro_recall": round(sum(recall_values) / len(recall_values), 4),
        "classes": by_class,
    }


def evaluate(sessions: tuple[Session, ...], cases: tuple[Case, ...]) -> dict[str, Any]:
    """Evaluate all four methods on identical labeled cases, split by drift phase."""
    labels = (*sorted(s.id for s in sessions), FRESH)
    results: dict[str, Any] = {}
    for method in METHODS:
        phases: dict[str, Any] = {}
        for phase in PHASES:
            subset = tuple(c for c in cases if c.phase == phase)
            if not subset:
                raise ValueError(f"missing {phase} cases")
            phases[phase] = score(subset, tuple(route(method, c, sessions) for c in subset), labels)
        results[method] = {
            **phases,
            "drift_accuracy_delta": round(
                phases["drift"]["accuracy"] - phases["baseline"]["accuracy"], 4
            ),
        }
    return {
        "fixture": "synthetic, no real events",
        "embedding": "deterministic bag-of-words fake adapter; not a real semantic embedding",
        "thresholds": {"min_cosine": MIN_COSINE, "min_margin": MIN_MARGIN},
        "results": results,
    }


def markdown(report: dict[str, Any]) -> str:
    """Emit a pasteable comparison table without claiming provider quality."""
    lines = [
        "| Router | Baseline acc. | Drift acc. | Δ acc. | "
        "Baseline macro P/R | Drift macro P/R | Fresh recall (base/drift) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for method, result in report["results"].items():
        base, drift = result["baseline"], result["drift"]
        lines.append(
            f"| {method} | {base['accuracy']:.3f} | {drift['accuracy']:.3f} | "
            f"{result['drift_accuracy_delta']:+.3f} | "
            f"{base['macro_precision']:.3f}/{base['macro_recall']:.3f} | "
            f"{drift['macro_precision']:.3f}/{drift['macro_recall']:.3f} | "
            f"{base['classes'][FRESH]['recall']:.3f}/{drift['classes'][FRESH]['recall']:.3f} |"
        )
    lines.append(
        "\nSynthetic offline fake embeddings only; "
        "no live model calls, latency or real-world quality claim."
    )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, default=FIXTURE)
    parser.add_argument("--json", action="store_true", help="print machine-readable metrics")
    args = parser.parse_args()
    sessions, cases = load_fixture(args.fixture)
    report = evaluate(sessions, cases)
    print(json.dumps(report, indent=2, sort_keys=True) if args.json else markdown(report))


if __name__ == "__main__":
    main()
