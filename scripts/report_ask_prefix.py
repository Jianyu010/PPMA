"""Measure the cacheable prefix of every Core ask, offline (#783).

Runs the synthetic soak night in process on the fake agent -- no model call, no network -- and
reports, per repeated ask, how much of its wire text repeats the start of an earlier ask of the
same task. That repeated start is what a provider's byte-prefix cache can serve at its cached
rate, so a stable-first context order (#804) shows up here as a larger share, without paying for
a live comparison.

The wire is the text ``openai_compat`` sends, in message order: the instructions as the system
message, each replayed history message, then the rendered body (context sections, attachments,
tools, the question). Characters, not provider tokens: the ratio is a proxy for a byte-prefix
cache, never the provider's reported hit rate.

The night plays differently from run to run (its operations go out in parallel), so a task may be
asked a different number of times; each repeated ask's share is stable, the count is not. This
reports both, and takes the median over ``--runs`` nights for the ref-level number, saying how
many nights asked the task and how many repeated it, so a night that never repeated it is visibly
dropped rather than read as zero reuse. Run it once per ref and compare, since only the checked-out
code is measured:

    # on the ref before the change
    uv run python -m scripts.report_ask_prefix --out before.json
    # on the ref after it
    uv run python -m scripts.report_ask_prefix --out after.json --before before.json

No prompt text, event text or ids are written: the report holds lengths and ratios only.
"""

import argparse
import asyncio
import json
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ppma.bootstrap import build
from ppma.hyper_agent.adapters.agents._render import render_body
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports import AskRequest
from tests.soak import driver
from tests.soak.report import git_head

SEPARATOR = "\x1e"
"""The record separator between the messages whose text the model reads in order."""

CLEARED = ("health", "financial", "personal")
"""The night's data is synthetic: the agent may see every label (ADR-0033)."""


def wire_text(request: AskRequest) -> str:
    """The text of the messages ``openai_compat`` sends, joined in order.

    ``history`` is read with ``getattr``: this tool is run at older refs too, and a ref before
    #913 has no replayed history at all.
    """
    parts = [request.instructions]
    parts.extend(message.text for message in getattr(request, "history", ()))
    parts.append(render_body(request))
    return SEPARATOR.join(parts)


def _lcp(left: str, right: str) -> int:
    """The length of the longest common prefix of two strings."""
    limit = min(len(left), len(right))
    index = 0
    while index < limit and left[index] == right[index]:
        index += 1
    return index


def _ratio(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def _blank() -> dict[str, Any]:
    """One task's running counts, before the ratios are folded."""
    return {
        "asks": 0,
        "wire_chars": 0,
        "repeat_asks": 0,
        "repeat_wire_chars": 0,
        "repeat_prefix_chars": 0,
        "same_task_prefix_chars": 0,
        "any_prefix_chars": 0,
        "same_task_ratios": [],
    }


def _fold(row: dict[str, Any]) -> dict[str, Any]:
    """The running counts of one task, as the report states them."""
    return {
        "asks": row["asks"],
        "wire_chars": row["wire_chars"],
        "repeat_asks": row["repeat_asks"],
        "repeat_ratio": _ratio(row["repeat_prefix_chars"], row["repeat_wire_chars"]),
        "same_task_ratio": _ratio(row["same_task_prefix_chars"], row["wire_chars"]),
        "any_prefix_ratio": _ratio(row["any_prefix_chars"], row["wire_chars"]),
        "same_task_ratios": row["same_task_ratios"],
    }


def report(asks: Sequence[tuple[str, str]]) -> dict[str, Any]:
    """One night's per-task prefix shares, from its asks in order.

    A *repeated* ask is one with an earlier ask of the same task: ``repeat_ratio`` is the
    character share of repeated asks that repeats their predecessor's start, which is the share a
    prefix cache can reuse. ``same_task_ratio`` folds the first ask in as no reuse; ``any`` also
    matches asks of other tasks, so it counts what the shared preamble alone gives.
    """
    seen: list[tuple[str, str]] = []
    asked: set[str] = set()
    rows: dict[str, dict[str, Any]] = {}
    for task, text in asks:
        same = max((_lcp(text, earlier) for other, earlier in seen if other == task), default=0)
        anywhere = max((_lcp(text, earlier) for _, earlier in seen), default=0)
        first_of_task = task not in asked
        row = rows.setdefault(task, _blank())
        row["asks"] += 1
        row["wire_chars"] += len(text)
        row["same_task_prefix_chars"] += same
        row["any_prefix_chars"] += anywhere
        row["same_task_ratios"].append(None if first_of_task else _ratio(same, len(text)))
        if not first_of_task:
            row["repeat_asks"] += 1
            row["repeat_wire_chars"] += len(text)
            row["repeat_prefix_chars"] += same
        seen.append((task, text))
        asked.add(task)

    totals = _blank()
    for row in rows.values():
        for key in (
            "asks",
            "wire_chars",
            "repeat_asks",
            "repeat_wire_chars",
            "repeat_prefix_chars",
            "same_task_prefix_chars",
            "any_prefix_chars",
        ):
            totals[key] += row[key]
    return {
        "format": 1,
        "measure": "longest common prefix with an earlier ask, over each ask's wire text",
        "caveat": "A character-level proxy for a byte-prefix cache, not a provider hit rate.",
        "tasks": {task: _fold(row) for task, row in sorted(rows.items())},
        "totals": {key: value for key, value in _fold(totals).items() if key != "same_task_ratios"},
    }


def _median(values: Sequence[Any]) -> float | None:
    """The median of the numbers in ``values``; ``None`` skips a run that had no such ask."""
    numbers = sorted(value for value in values if isinstance(value, (int, float)))
    if not numbers:
        return None
    middle = len(numbers) // 2
    if len(numbers) % 2:
        return round(numbers[middle], 4)
    return round((numbers[middle - 1] + numbers[middle]) / 2, 4)


def medians(runs: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Per task and overall, the median ``repeat_ratio`` over several nights of one ref.

    A median is taken only over nights that repeated the task, so each row also says how many
    nights asked it (``runs_asked``) and how many contributed a ratio (``runs_repeated``): a
    night that never repeated a task is dropped, not counted as zero reuse.
    """
    tasks: dict[str, dict[str, Any]] = {}
    names = sorted({task for run in runs for task in run["tasks"]})
    for task in names:
        rows = [run["tasks"][task] for run in runs if task in run["tasks"]]
        ratios = [row["repeat_ratio"] for row in rows]
        tasks[task] = {
            "repeat_ratio": _median(ratios),
            "runs_asked": len(rows),
            "runs_repeated": sum(1 for ratio in ratios if isinstance(ratio, (int, float))),
        }
    totals = [run["totals"]["repeat_ratio"] for run in runs]
    return {
        "tasks": tasks,
        "totals": {
            "repeat_ratio": _median(totals),
            "runs": len(runs),
            "runs_repeated": sum(1 for ratio in totals if isinstance(ratio, (int, float))),
        },
    }


def _summary(result: dict[str, Any]) -> dict[str, Any]:
    """The ref-level numbers of a report: its medians, or its one run."""
    return result.get("median") or {
        "tasks": result.get("tasks", {}),
        "totals": result.get("totals", {}),
    }


def _nights(row: dict[str, Any]) -> tuple[int | None, int | None]:
    """The nights a ratio rests on, and the nights asked, when the row carries that older count.

    A report written before ``runs_repeated`` exists says only how many nights asked the task,
    an upper bound on the nights the ratio rests on. The two counts stay apart, so the exact one
    is never replaced by the bound.
    """
    repeated = row.get("runs_repeated")
    asked = row.get("runs_asked", row.get("runs"))
    return (
        repeated if isinstance(repeated, int) else None,
        asked if isinstance(asked, int) else None,
    )


def compare(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """How the repeat-ask prefix share moved from one ref to the other, per task and overall."""
    previous = _summary(before)["tasks"]
    current = _summary(after)["tasks"]
    rows: dict[str, dict[str, Any]] = {}
    for task in sorted(set(previous) | set(current)):
        first_row = previous.get(task, {})
        second_row = current.get(task, {})
        first = first_row.get("repeat_ratio")
        second = second_row.get("repeat_ratio")
        # How many nights the median on each side rests on: a ratio from one repeated night is not
        # the same evidence as one from three. An older report has no repeated count, only an
        # asked one, which says how many nights could have contributed at most.
        before_nights, before_asked = _nights(first_row)
        after_nights, after_asked = _nights(second_row)
        rows[task] = {
            "before_ratio": first,
            "after_ratio": second,
            "delta": round(second - first, 4)
            if isinstance(first, (int, float)) and isinstance(second, (int, float))
            else None,
            "before_nights": before_nights,
            "after_nights": after_nights,
            "before_nights_asked": before_asked,
            "after_nights_asked": after_asked,
        }
    previous_totals = _summary(before)["totals"]
    current_totals = _summary(after)["totals"]
    first_total = previous_totals.get("repeat_ratio")
    second_total = current_totals.get("repeat_ratio")
    before_nights, before_asked = _nights(previous_totals)
    after_nights, after_asked = _nights(current_totals)
    return {
        "tasks": rows,
        "totals": {
            "before_ratio": first_total,
            "after_ratio": second_total,
            "delta": round(second_total - first_total, 4)
            if isinstance(first_total, (int, float)) and isinstance(second_total, (int, float))
            else None,
            "before_nights": before_nights,
            "after_nights": after_nights,
            "before_nights_asked": before_asked,
            "after_nights_asked": after_asked,
        },
    }


async def capture(
    *,
    stall_seconds: float = 600.0,
    phase_timeout: float = 3600.0,
    drain_timeout: float = 1800.0,
) -> list[tuple[str, str]]:
    """One synthetic night on the fake agent; every ask's task and wire text, in order.

    The slow defaults match one live night's (``tests/soak/__main__.py``): a test that runs a
    shorter night passes its own, as ``tests/soak/test_night.py`` does.
    """
    agent = FakeAgent()
    with tempfile.TemporaryDirectory(prefix="ppma-prefix-") as data:
        app = build(
            "default",
            data_dir=Path(data),
            agent_instance=agent,
            inference="live",
            agent_clear=CLEARED,
        )
        async with app.router.lifespan_context(app):
            seen = await driver.play(
                app,
                stall_seconds=stall_seconds,
                phase_timeout=phase_timeout,
                drain_timeout=drain_timeout,
            )
    if seen.problems:
        raise RuntimeError("the night did not play cleanly: " + "; ".join(seen.problems[:3]))
    return [(request.task, wire_text(request)) for request in agent.requests]


async def nights(count: int) -> list[dict[str, Any]]:
    """``count`` nights of this checkout, each reported on its own."""
    return [report(await capture()) for _ in range(count)]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=3, help="nights to play (median reported)")
    parser.add_argument("--out", type=Path, help="write the report to this JSON file")
    parser.add_argument("--before", type=Path, help="compare to a prior report from another ref")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    runs = asyncio.run(nights(args.runs))
    result: dict[str, Any] = {
        "format": 1,
        "git_head": git_head(),
        "measure": runs[0]["measure"],
        "caveat": runs[0]["caveat"],
        "runs": runs,
        "median": medians(runs),
    }
    if args.before is not None:
        prior = json.loads(args.before.read_text(encoding="utf-8"))
        result["comparison"] = compare(prior, result)
    output = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(output, encoding="utf-8")
    else:
        print(output, end="")


if __name__ == "__main__":
    main()
