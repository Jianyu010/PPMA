"""Per-task session restarts from a recorded Core log (#1279, #1244).

An ask that carries a trace token seen earlier in the log resumed that session; one whose token
is new started a fresh one, and a fresh session is what throws away the provider's prompt cache.
The report answers one of #1279's "done when" measures — how often `ingest.jurisdiction` and
`command.decide` restart — with the cache reading of each group beside it.

Only `core ask completed` lines are read. An ask whose line carries no token (`token=none`, or an
older line without the field) counts as unknown and stays out of the share rather than reading as
a start. A token's first appearance in the window counts as a start, so a window that begins
mid-session over-counts starts: compare windows of the same kind. Tokens never reach the report,
and no prompt or event text is read or written.
"""

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

ASK = re.compile(
    r"core ask completed task=(?P<task>[a-z][a-z0-9_.-]*) "
    r"wall_s=(?P<wall>[0-9.]+) calls=(?P<calls>\d+) "
    r"input_tokens=(?P<input>\d+) output_tokens=(?P<output>\d+)(?=\s|$)"
)
# The token is the log's own session marker; ``none`` means the run recorded no session at all,
# which is unknown, not a start.
TOKEN = re.compile(r"(?:^|\s)token=(?P<token>\S+)(?=\s|$)")
CACHE_FIELD = re.compile(r"(?:^|\s)(cache_read_tokens|cache_write_tokens)=(unknown|\d+)(?=\s|$)")
UNKNOWN_TOKENS = frozenset({"none", "unknown", ""})
COMPLETION_HINT = "ask completed"
"""A stable fragment of the completion message: a line carrying it that ``ASK`` cannot read is a
Core log format this report does not know, counted rather than dropped (#1999 review F1)."""


def _group() -> dict[str, int]:
    """One group's asks and the cache reading of the asks that reported it."""
    return {"asks": 0, "input_tokens": 0, "cache_read_tokens": 0, "cache_unknown_asks": 0}


def _add(group: dict[str, int], line: str, match: re.Match[str]) -> None:
    group["asks"] += 1
    group["input_tokens"] += int(match.group("input"))
    read = dict(CACHE_FIELD.findall(line[match.end() :])).get("cache_read_tokens")
    if read is None or not read.isdecimal() or int(read) > int(match.group("input")):
        group["cache_unknown_asks"] += 1
        return
    group["cache_read_tokens"] += int(read)


def _hit_ratio(group: dict[str, int]) -> float | None:
    """The group's cache-hit ratio, ``None`` when any ask in it left the reading unknown."""
    if group["cache_unknown_asks"] or not group["input_tokens"]:
        return None
    return round(group["cache_read_tokens"] / group["input_tokens"], 4)


def _share(started: int, known: int) -> float | None:
    """The share of the asks that named a session which started a fresh one."""
    return round(started / known, 4) if known else None


def report(log: str) -> dict[str, Any]:
    """Fold completed asks by task into starts, resumptions and each group's cache reading."""
    rows: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "asks": 0,
            "sessions_started": 0,
            "resumed": 0,
            "unknown_token": 0,
            "started": _group(),
            "resumed_group": _group(),
        }
    )
    seen: set[str] = set()
    unparsed = 0
    for line in log.splitlines():
        match = ASK.search(line)
        if match is None:
            if COMPLETION_HINT in line:
                unparsed += 1
            continue
        row = rows[match.group("task")]
        row["asks"] += 1
        found = TOKEN.search(line[match.end() :])
        token = found.group("token") if found is not None else ""
        if token in UNKNOWN_TOKENS:
            row["unknown_token"] += 1
            continue
        if token in seen:
            row["resumed"] += 1
            _add(row["resumed_group"], line, match)
            continue
        seen.add(token)
        row["sessions_started"] += 1
        _add(row["started"], line, match)

    tasks: dict[str, dict[str, Any]] = {}
    for task, row in sorted(rows.items()):
        tasks[task] = {
            "asks": row["asks"],
            # An ask with no token is not a start: the share is over the asks that named one.
            "known_asks": row["asks"] - row["unknown_token"],
            "sessions_started": row["sessions_started"],
            "resumed": row["resumed"],
            "unknown_token": row["unknown_token"],
            "restarted_share": _share(row["sessions_started"], row["asks"] - row["unknown_token"]),
            "started_cache_hit_ratio": _hit_ratio(row["started"]),
            "resumed_cache_hit_ratio": _hit_ratio(row["resumed_group"]),
        }
    known = sum(row["asks"] - row["unknown_token"] for row in rows.values())
    started = sum(row["sessions_started"] for row in rows.values())
    return {
        "format": 1,
        "tasks": tasks,
        "totals": {
            "asks": sum(row["asks"] for row in rows.values()),
            "known_asks": known,
            "sessions_started": started,
            "resumed": sum(row["resumed"] for row in rows.values()),
            "unknown_token": sum(row["unknown_token"] for row in rows.values()),
            "restarted_share": _share(started, known),
            "unparsed_core_completed_lines": unparsed,
        },
        "caveat": (
            "A token's first appearance in the window counts as a start: a window that begins "
            "mid-session over-counts starts, so compare windows of the same length and kind."
        ),
        "privacy": "No prompts, event text, refs or trace tokens retained.",
    }


def compare(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Before/after restarted share by task, only where both windows reported asks."""
    rows: dict[str, dict[str, float | None]] = {}
    for task in sorted(set(before.get("tasks", {})) | set(after.get("tasks", {}))):
        first = before.get("tasks", {}).get(task, {}).get("restarted_share")
        second = after.get("tasks", {}).get(task, {}).get("restarted_share")
        rows[task] = {
            "before_restarted_share": first,
            "after_restarted_share": second,
            "delta": round(second - first, 4)
            if isinstance(first, (int, float)) and isinstance(second, (int, float))
            else None,
        }
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=Path, required=True, help="Core console log (no prompts)")
    parser.add_argument("--out", type=Path, help="write the privacy-safe report to this JSON file")
    parser.add_argument("--before", type=Path, help="compare to a prior JSON report")
    args = parser.parse_args()
    result = report(args.log.read_text(encoding="utf-8"))
    unparsed = result["totals"]["unparsed_core_completed_lines"]
    if unparsed:
        # A partial parse must not read as a complete one (#1999 review F2): the ratios would come
        # from whatever subset the parser still reads, and a before/after would look like a
        # behaviour change that is really a logging change.
        print(
            f"warning: {unparsed} completion line(s) did not parse; the report is partial",
            file=sys.stderr,
        )
    if not result["totals"]["asks"]:
        # Zero asks is never a measurement, however quiet the window (#1999 review F3): an empty
        # file, a window with no asks and a renamed message all read the same. Refuse before
        # writing ``--out``, so a failed run never replaces a good report.
        print(
            "warning: no ask line parsed; the Core's completion message may have changed",
            file=sys.stderr,
        )
        raise SystemExit(2)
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
