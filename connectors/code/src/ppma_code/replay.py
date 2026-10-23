"""Replay a day of reported ``code.*`` events through settling (#1147): what PPMA would have heard.

``python -m ppma_code.replay EVENTS.json`` reads a JSON list of event envelopes as PPMA's ledger
keeps them (``type``, ``payload``, ``occurred_at``), polls them into a :class:`Settler` once a
minute in the order they happened, and prints how many events PPMA heard before and after, by
type; what was dropped as superseded or left out of a report's ``also`` list; and, from the
per-event rates measured on the live ledger, how many Core asks and surface entries that day
would have cost. Events of other apps (and ``app.holder``, which is never held) pass through
uncounted. Offline; it changes nothing.
"""

import argparse
import json
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ppma_code.changes import Change
from ppma_code.manifest import APP
from ppma_code.settle import URGENT, Folded, Settler

POLL = timedelta(minutes=1)
ASKS_PER_EVENT = 2.62
"""Core asks per ``code.*`` event on the owner's ledger, 2026-10-22 (2,176 asks, 831 events)."""
ENTRIES_PER_EVENT = 0.56
"""Surface entries created per ``code.*`` event on the same day (466 for 831 events)."""


@dataclass
class Replay:
    """What settling made of a list of events."""

    before: Counter[str] = field(default_factory=Counter)
    after: Counter[str] = field(default_factory=Counter)
    folded: Counter[str] = field(default_factory=Counter)
    """Changes that went out inside another report's ``also``, by type."""
    omitted: Counter[str] = field(default_factory=Counter)
    """Changes the ``also`` cap left out of a report's list (#1160), by type — an already-settled
    report's own recorded counts, under the types it names (``"unknown"`` when an older report
    never recorded them) (#1213, #1234)."""
    merged: Counter[str] = field(default_factory=Counter)
    """``commented`` changes merged into another ``commented``, by type."""
    dropped: list[Change] = field(default_factory=list)
    reports: list[Change] = field(default_factory=list)


def changes_of(events: Sequence[dict[str, Any]]) -> list[Change]:
    """The connector's own events, oldest first, as the changes it would have sensed."""
    out = [
        Change(e["type"], dict(e["payload"]), _time(e["occurred_at"]))
        for e in events
        if str(e.get("type", "")).startswith(f"{APP}.")
    ]
    return sorted(out, key=lambda change: change.occurred_at)


def replay(changes: Sequence[Change], settler: Settler | None = None) -> Replay:
    """Poll ``changes`` into a settler once a minute, each in the poll after it happened."""
    settler = settler or Settler()
    result = Replay(before=Counter(change.type for change in changes))
    if not changes:
        return result
    now = changes[0].occurred_at
    pending = list(changes)
    end = changes[-1].occurred_at + settler.max_hold + POLL
    while now <= end:
        now += POLL
        arrived = [change for change in pending if change.occurred_at < now]
        pending = pending[len(arrived) :]
        settler.add(arrived, now)
        for folded in settler.due(now):
            _count(result, folded)
    return result


def _count(result: Replay, folded: Folded) -> None:
    report = folded.report
    result.reports.append(report)
    result.after[report.type] += 1
    for also in report.payload.get("also", ()):
        result.folded[str(also["type"])] += 1
    result.omitted.update(change.type for change in folded.omitted)
    if not folded.omitted:
        # an already-settled report re-folded alone keeps its own count; a fresh fold's
        # payload count is its folded.omitted, already counted above (#1213). Its types
        # name what was left out, not the report's own type; an older report that never
        # recorded them counts under "unknown" (#1234).
        types = report.payload.get("also_omitted_types")
        if isinstance(types, dict) and types:
            for type_, count in types.items():
                result.omitted[str(type_)] += int(count)
        elif report.payload.get("also_omitted", 0):
            result.omitted["unknown"] += int(report.payload["also_omitted"])
    result.dropped.extend(folded.dropped)
    result.merged.update(change.type for change in folded.merged)


def _shown(type_: str) -> str:
    """How a type shows in the report; an older report's omissions recorded none (#1234)."""
    return "type not recorded" if type_ == "unknown" else f"`{type_}`"


def render(result: Replay, *, asks_per_event: float, entries_per_event: float) -> str:
    """The replay as a short Markdown report: a row for every type any column counted."""
    total_before = sum(result.before.values())
    total_after = sum(result.after.values())
    lines = [
        "| type | events before | reports after | in another's `also` | left out of `also` "
        "| merged comments | dropped as superseded |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    dropped = Counter(change.type for change in result.dropped)
    order = [type_ for type_, _ in result.before.most_common()]
    order += sorted(
        {*result.after, *result.folded, *result.omitted, *result.merged, *dropped}
        - set(result.before)
    )
    for type_ in order:
        lines.append(
            f"| {_shown(type_)} | {result.before[type_]} | {result.after[type_]} "
            f"| {result.folded[type_]} | {result.omitted[type_]} | {result.merged[type_]} "
            f"| {dropped[type_]} |"
        )
    lines.append(
        f"| **all** | **{total_before}** | **{total_after}** "
        f"| **{sum(result.folded.values())}** | **{sum(result.omitted.values())}** "
        f"| **{sum(result.merged.values())}** | **{len(result.dropped)}** |"
    )
    lost = [t for t in URGENT if dropped[t]]
    left_out = sorted(t for t in URGENT if result.omitted[t])
    counted = sorted(
        (type_ for type_, count in result.omitted.items() if count),
        key=lambda type_: (-result.omitted[type_], type_),
    )
    left_out_counts = (
        ", ".join(f"{_shown(type_)} {result.omitted[type_]}" for type_ in counted) or "none"
    )
    lines += [
        "",
        f"Core asks at {asks_per_event} per event: {total_before * asks_per_event:.0f} before, "
        f"{total_after * asks_per_event:.0f} after.",
        f"Surface entries at {entries_per_event} per event: {total_before * entries_per_event:.0f}"
        f" before, {total_after * entries_per_event:.0f} after.",
        f"Urgent changes dropped: {', '.join(lost) if lost else 'none'}; "
        f"left out of `also`: {', '.join(left_out) if left_out else 'none'}.",
        f"Left out of `also`: {left_out_counts}",
        "",
        "Dropped as superseded (a later change of the same item says it newer):",
    ]
    for type_, count in dropped.most_common():
        lines.append(f"- `{type_}`: {count}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("events", type=Path, help="a JSON list of event envelopes")
    parser.add_argument("--asks-per-event", type=float, default=ASKS_PER_EVENT)
    parser.add_argument("--entries-per-event", type=float, default=ENTRIES_PER_EVENT)
    args = parser.parse_args(argv)
    events = json.loads(args.events.read_text("utf-8"))
    result = replay(changes_of(events))
    sys.stdout.write(
        render(
            result,
            asks_per_event=args.asks_per_event,
            entries_per_event=args.entries_per_event,
        )
        + "\n"
    )
    return 0


def _time(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


if __name__ == "__main__":
    raise SystemExit(main())
