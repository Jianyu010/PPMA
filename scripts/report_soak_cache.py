"""Privacy-preserving per-task cache accounting from a recorded soak (#782).

Only `core ask completed` lines and optional `/_local/status` JSON are read. The log does
not identify event types or report money: leave those measures unknown rather than guess.
No model calls are made. Unknown provider cache fields are NOT zero hits.
"""

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

ASK = re.compile(
    r"core ask completed task=(?P<task>[a-z][a-z0-9_.-]*) "
    r"wall_s=(?P<wall>[0-9.]+) calls=(?P<calls>\d+) "
    r"input_tokens=(?P<input>\d+) output_tokens=(?P<output>\d+)(?=\s|$)"
)
# Cache fields can be omitted, reordered or separated by new diagnostic fields.
# Parse only the suffix of a matched Core completion, never arbitrary unrelated lines.
CACHE_FIELD = re.compile(r"(?:^|\s)(cache_read_tokens|cache_write_tokens)=(unknown|\d+)(?=\s|$)")


def _cache(value: str | None) -> int | None:
    """An omitted/unknown provider value is not evidence of zero usage."""
    return int(value) if value is not None and value.isdecimal() else None


def _ratio(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def report(log: str, *, status: dict[str, Any] | None = None) -> dict[str, Any]:
    """Fold completed asks by task, never retaining trace tokens or prompt content."""
    rows: dict[str, dict[str, int]] = defaultdict(
        lambda: {
            "asks": 0,
            "calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens_reported": 0,
            "cache_write_tokens_reported": 0,
            "cache_read_unknown_asks": 0,
            "cache_write_unknown_asks": 0,
            "cache_read_invalid_asks": 0,
        }
    )
    unparsed = 0
    for line in log.splitlines():
        match = ASK.search(line)
        if match is None:
            if "core ask completed " in line:
                unparsed += 1
            continue
        row = rows[match.group("task")]
        row["asks"] += 1
        row["calls"] += int(match.group("calls"))
        input_tokens = int(match.group("input"))
        row["input_tokens"] += input_tokens
        row["output_tokens"] += int(match.group("output"))
        fields = dict(CACHE_FIELD.findall(line[match.end() :]))
        for field in ("read", "write"):
            count = _cache(fields.get(f"cache_{field}_tokens"))
            if field == "read" and count is not None and count > input_tokens:
                row["cache_read_invalid_asks"] += 1
                count = None
            if count is None:
                row[f"cache_{field}_unknown_asks"] += 1
            else:
                row[f"cache_{field}_tokens_reported"] += count

    input_total = sum(row["input_tokens"] for row in rows.values())
    result: dict[str, dict[str, int | float | None]] = {}
    for task, row in sorted(rows.items()):
        reads = row["cache_read_tokens_reported"]
        read_known = row["cache_read_unknown_asks"] == 0 and reads <= row["input_tokens"]
        result[task] = {
            **row,
            "cache_miss_tokens": row["input_tokens"] - reads if read_known else None,
            "cache_hit_ratio": _ratio(reads, row["input_tokens"]) if read_known else None,
            "input_token_share": _ratio(row["input_tokens"], input_total),
        }
    inference = (status or {}).get("inference") or {}
    live = inference.get("live") or {}
    status_total = live.get("asks")
    log_total = sum(row["asks"] for row in rows.values())
    return {
        "format": 1,
        "tasks": result,
        "totals": {
            "asks": log_total,
            "unparsed_core_completed_lines": unparsed,
            "calls": sum(row["calls"] for row in rows.values()),
            "input_tokens": input_total,
            "output_tokens": sum(row["output_tokens"] for row in rows.values()),
            "status_live_asks": status_total,
            "status_consistent": (
                unparsed == 0 and log_total == status_total
                if isinstance(status_total, int)
                else None
            ),
        },
        "event_type_calls": None,
        "event_type_caveat": (
            "Core ask lines carry opaque trace tokens, not event types; "
            "status has aggregates only. "
            "Event-type attribution is impossible from these permitted inputs."
        ),
        "spend_usd_by_task": None,
        "spend_caveat": (
            "No per-task model price or dollar amounts are logged. input_token_share is not "
            "a monetary spend share."
        ),
        "privacy": "No prompts, event text, refs or trace tokens retained.",
    }


def compare(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Before/after cache reads by matching task, only when both providers reported them."""
    rows: dict[str, dict[str, float | None]] = {}
    for task in sorted(set(before.get("tasks", {})) | set(after.get("tasks", {}))):
        previous = before.get("tasks", {}).get(task, {})
        current = after.get("tasks", {}).get(task, {})
        first = previous.get("cache_hit_ratio")
        second = current.get("cache_hit_ratio")
        rows[task] = {
            "before_hit_ratio": first,
            "after_hit_ratio": second,
            "delta": round(second - first, 4)
            if isinstance(first, (int, float)) and isinstance(second, (int, float))
            else None,
        }
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=Path, required=True, help="soak console log (no prompts)")
    parser.add_argument("--status", type=Path, help="optional saved /_local/status JSON")
    parser.add_argument("--out", type=Path, help="write privacy-safe report to this JSON file")
    parser.add_argument("--before", type=Path, help="compare to a prior JSON report")
    args = parser.parse_args()
    snapshot = json.loads(args.status.read_text(encoding="utf-8")) if args.status else None
    result = report(args.log.read_text(encoding="utf-8"), status=snapshot)
    if args.before:
        result["comparison"] = compare(json.loads(args.before.read_text(encoding="utf-8")), result)
    output = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(output, encoding="utf-8")
    else:
        print(output, end="")


if __name__ == "__main__":
    main()
