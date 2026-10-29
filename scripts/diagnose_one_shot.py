"""Read-only, content-free PPMA/Obsidian duplicate-action evidence (#1851).

This is deliberately a local command: neither GitHub CI nor the dashboard may collect
an owner's PPMA database. Output is correlation metadata, never prompts/note bodies.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

WRITE_TOOLS = frozenset({"obsidian.create_note", "obsidian.update_note"})
MAX_ITEMS = 250
_KEYS = (
    "commands/",
    "surface/work/",
    "surface/plans/",
    "scheduler/timers/",
    "receipts/",
)


def _object(raw: object) -> dict[str, Any]:
    """A malformed record means we cannot claim a command was absent."""
    if not isinstance(raw, str):
        raise ValueError("a selected PPMA record has no JSON text")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("a selected PPMA record was not a JSON object")
    return value


def _date(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("record timestamp has no timezone")
    return parsed.astimezone(UTC)


def _hash(value: object) -> str:
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _in_window(value: object, begin: datetime, end: datetime) -> bool:
    return isinstance(value, str) and begin <= _date(value) < end


def _limited(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if len(items) > MAX_ITEMS:
        raise ValueError("too many matching records; choose a smaller date window")
    return items


def diagnose(db: Path, *, start: date, days: int = 2, space: str = "me") -> dict[str, Any]:
    """Summarize one bounded UTC interval from the owner's existing SQLite file.

    It never creates a database, writes a WAL or returns any unfiltered JSON value.
    The caller must choose the exact database file and space.
    """
    if days not in (1, 2, 3) or not space:
        raise ValueError("days must be 1-3 and space must be non-empty")
    if not db.is_file():
        raise ValueError("the supplied database is not an existing regular file")
    begin = datetime.combine(start, datetime.min.time(), tzinfo=UTC)
    end = begin + timedelta(days=days)
    connection = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        connection.execute("PRAGMA query_only=ON")
        state_rows = connection.execute(
            "SELECT COUNT(*) FROM state WHERE space = ?", (space,)
        ).fetchone()[0]
        event_rows = connection.execute(
            "SELECT COUNT(*) FROM events WHERE space = ?", (space,)
        ).fetchone()[0]
        if not state_rows and not event_rows:
            raise ValueError("no records in selected space; verify database and --space")
        states: dict[str, dict[str, Any]] = {}
        provenance: dict[str, str] = {}
        for key, raw, provenance_raw in connection.execute(
            "SELECT key, value_json, provenance_json FROM state WHERE space = ?",
            (space,),
        ):
            if isinstance(key, str) and key.startswith(_KEYS):
                states[key] = _object(raw)
                writer = _object(provenance_raw)
                provenance[key] = _hash(writer.get("trigger"))
        events: list[dict[str, Any]] = []
        for (raw,) in connection.execute(
            "SELECT message_json FROM events WHERE space = ? ORDER BY seq", (space,)
        ):
            message = _object(raw)
            if _in_window(message.get("occurred_at"), begin, end):
                events.append(message)
                if len(events) > 20000:
                    raise ValueError("too many events; choose a smaller date window")
    finally:
        connection.close()

    requests = _limited(
        [
            {"id": event.get("id"), "at": event["occurred_at"]}
            for event in events
            if event.get("type") == "user.request"
        ]
    )
    outcomes: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        if event.get("type") != "command.outcome":
            continue
        cause = event.get("causation_id")
        if not isinstance(cause, str):
            continue
        payload = event.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        result = payload.get("result")
        result = result if isinstance(result, dict) else {}
        outcomes.setdefault(cause, []).append(
            {
                "id": event.get("id"),
                "at": event["occurred_at"],
                "status": payload.get("status") if isinstance(payload.get("status"), str) else None,
                "verified_on_disk": result.get("verified_on_disk") is True,
            }
        )

    writes: list[dict[str, Any]] = []
    notices: list[dict[str, Any]] = []
    receipt_counts = Counter(
        record.get("command_id")
        for key, record in states.items()
        if key.startswith("receipts/") and isinstance(record.get("command_id"), str)
    )
    # Actual Receipt records contain command_id (core/commander/receipts.py). The key
    # is event_id/digest, but the value links each receipt back to its issued command.
    for key, command in states.items():
        if not key.startswith("commands/"):
            continue
        command_id = key.removeprefix("commands/")
        operation = command.get("type")
        issued_at = command.get("issued_at")
        if not isinstance(issued_at, str):
            raise ValueError("stored command has no valid issued_at")
        issued_in_window = _in_window(issued_at, begin, end)
        has_window_outcome = command_id in outcomes
        if not issued_in_window and not has_window_outcome:
            continue
        if operation in WRITE_TOOLS and command.get("target") == "obsidian":
            work = states.get(f"surface/work/{command_id}", {})
            args = command.get("args")
            args = args if isinstance(args, dict) else {}
            writes.append(
                {
                    "command_id": command_id,
                    "decision_id": command.get("decision_id"),
                    "issued_at": issued_at,
                    "issued_in_window": issued_in_window,
                    "trigger_hash": provenance.get(key),
                    "operation": operation,
                    "resource_hash": _hash(
                        [args.get("vault_id"), args.get("path", args.get("note_id"))]
                    ),
                    "work_status": work.get("status"),
                    "waking_event_ids": list(work.get("event_ids") or [])[:20],
                    "event_receipts": receipt_counts.get(command_id, 0),
                    "outcomes": outcomes.get(command_id, []),
                }
            )
        elif operation == "ui.notify" and issued_in_window:
            args = command.get("args")
            args = args if isinstance(args, dict) else {}
            notices.append(
                {
                    "command_id": command_id,
                    "decision_id": command.get("decision_id"),
                    "issued_at": issued_at,
                    "trigger_hash": provenance.get(key),
                    "text_hash": _hash([args.get("title"), args.get("body")]),
                    "outcome_count": len(outcomes.get(command_id, [])),
                }
            )

    plans: list[dict[str, Any]] = []
    timers: list[dict[str, Any]] = []
    for key, value in states.items():
        if key.startswith("surface/plans/"):
            steps = value.get("steps")
            steps = steps if isinstance(steps, list) else []
            recurring = [
                step for step in steps if isinstance(step, dict) and step.get("every") is not None
            ]
            if recurring:
                plans.append(
                    {
                        "plan_hash": _hash(key),
                        "status": value.get("status"),
                        "recurring_steps": len(recurring),
                        "obsidian_effect": any(
                            isinstance(step.get("command"), dict)
                            and step["command"].get("type") in WRITE_TOOLS
                            for step in recurring
                        ),
                    }
                )
        if key.startswith("scheduler/timers/") and _in_window(value.get("due_at"), begin, end):
            timers.append(
                {
                    "timer_hash": _hash(key),
                    "status": value.get("status"),
                    "due_at": value["due_at"],
                }
            )

    writes.sort(key=lambda item: (_date(item["issued_at"]), item["command_id"]))
    notices.sort(key=lambda item: (_date(item["issued_at"]), item["command_id"]))
    signals = []
    if sum(item["issued_in_window"] for item in writes) > 1:
        signals.append("multiple_write_commands: compare resource hashes and new user requests")
    if any(not item["issued_in_window"] for item in writes):
        signals.append("older_write_command_has_window_outcome: check delayed completion or replay")
    if any(len(item["outcomes"]) > 1 for item in writes):
        signals.append("repeated_outcomes_for_one_command_id")
    if plans:
        signals.append("recurring_plan_present: check authorization and target")
    if notices:
        signals.append("notifications_present: body withheld; correlate the matching Feed item")
    return {
        "window_utc": [begin.isoformat(), end.isoformat()],
        "space": space,
        "coverage": {
            "state_rows_in_space": state_rows,
            "event_rows_in_space": event_rows,
            "recognized_state_records": len(states),
            "events_in_window": len(events),
            "commands_in_window": sum(
                1
                for key, value in states.items()
                if key.startswith("commands/") and _in_window(value.get("issued_at"), begin, end)
            ),
        },
        "user_requests": requests,
        "obsidian_writes": _limited(writes),
        "notifications": _limited(notices),
        "recurring_plans": _limited(plans),
        "timers_due": _limited(timers),
        "counts_per_day": {
            "writes": dict(
                Counter(
                    _date(item["issued_at"]).date().isoformat()
                    for item in writes
                    if item["issued_in_window"]
                )
            ),
            "notifications": dict(
                Counter(_date(item["issued_at"]).date().isoformat() for item in notices)
            ),
            "write_outcomes": dict(
                Counter(
                    _date(outcome["at"]).date().isoformat()
                    for item in writes
                    for outcome in item["outcomes"]
                )
            ),
        },
        "signals_not_verdicts": signals,
        "caution": (
            "This report cannot prove note content, physical file modification, command intent "
            "or recurrence authorization. Verify original request and disk metadata locally."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path, help="Exact local PPMA sqlite path")
    parser.add_argument("--start", required=True, type=date.fromisoformat, help="UTC YYYY-MM-DD")
    parser.add_argument("--days", type=int, default=2, choices=(1, 2, 3))
    parser.add_argument("--space", default="me")
    args = parser.parse_args()
    try:
        report = diagnose(args.database, start=args.start, days=args.days, space=args.space)
    except sqlite3.Error:
        parser.error("database read failed; use an intact PPMA SQLite backup with its WAL included")
    except ValueError as error:
        parser.error(f"cannot produce reliable evidence: {type(error).__name__}")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
