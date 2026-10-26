"""Per-day history kept between collections.

One collection reads the newest minutes of a busy repository, so the lane chart and
the Issue/PR trend cards need the days *earlier* collections read. This store keeps
exactly what those two views need, on disk under ``dashboard/.cache``:

- ``runs``: per local day, per lane, per outcome counts. A day's bucket is written
  only from a batch that read the day completely (every run newer than its start),
  so a short window can never shrink a day that is already stored;
- ``items``: one row per pull request and issue with its created, closed and merged
  days, so ``work_trend.daily_trend`` builds the series the template's trend cards
  expect — the same series upstream builds from its incremental aggregate.

Item rows are keyed by number and replaced on every read, so re-reading an item is
idempotent. Nothing here talks to GitHub; ``history_sync`` does that.

Modified by PPMA (#1468): see dashboard/NOTICE and UPSTREAM.md for the change.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import re

from .ci_lanes import DISPLAY_ZONE, lane_of, outcome, parse, workflow_name
from .work_trend import daily_trend

SCHEMA = 1
OUTCOMES = ("success", "failure", "cancelled", "running", "other")
KINDS = ("prs", "issues")
FIELDS = {"prs": ("created", "closed", "merged"), "issues": ("created", "closed")}


def empty():
    return {"schema": SCHEMA, "first_day": None, "final_through": None, "backfilled": False,
            "items_complete": False, "runs_exhausted": False, "runs": {}, "items": {kind: {} for kind in KINDS},
            "synced": {}}


def load(path):
    """Read the store, or an empty one when the file is missing or unreadable."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty()
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        return empty()
    store = empty()
    for key in ("first_day", "final_through"):
        if isinstance(data.get(key), str):
            store[key] = data[key]
    store["backfilled"] = bool(data.get("backfilled"))
    store["items_complete"] = bool(data.get("items_complete"))
    store["runs_exhausted"] = bool(data.get("runs_exhausted"))
    # A store is re-creatable, so a container of the wrong type reads as empty instead of
    # aborting the collection with an AttributeError.
    runs = data.get("runs")
    for day, lanes in (runs.items() if isinstance(runs, dict) else ()):
        if not isinstance(lanes, dict):
            continue
        store["runs"][str(day)] = {
            str(lane): {name: int(count) for name, count in counts.items() if isinstance(count, int)}
            for lane, counts in lanes.items() if isinstance(counts, dict)}
    items = data.get("items") if isinstance(data.get("items"), dict) else {}
    for kind in KINDS:
        rows = items.get(kind) if isinstance(items.get(kind), dict) else {}
        store["items"][kind] = {str(number): row for number, row in rows.items()
                                if isinstance(row, dict) and isinstance(row.get("created"), str)}
    synced = data.get("synced") if isinstance(data.get("synced"), dict) else {}
    store["synced"] = {str(key): str(value) for key, value in synced.items()}
    return store


def save(path, store):
    """Write the store back, replacing the file in one rename."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text(json.dumps(store, ensure_ascii=False, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    temporary.replace(target)


def local_day(value, zone=DISPLAY_ZONE):
    stamp = parse(value)
    return stamp.astimezone(zone).date() if stamp else None


def _attempt(run):
    return run.get("attempt") or run.get("run_attempt") or 1


def _view(run):
    """One record shape for a raw Actions run and for an already slimmed one."""
    return {"id": run.get("id"), "name": run.get("name") or "", "event": run.get("event"),
            "status": run.get("status"), "conclusion": run.get("conclusion"),
            "created_at": run.get("created_at"), "branch": run.get("branch") or run.get("head_branch"),
            "pull_requests": run.get("pull_requests") or [], "attempt": _attempt(run),
            "workflow_id": run.get("workflow_id")}


def freeze(store, runs, *, through, since=None, rules=None, default_branch="main", zone=DISPLAY_ZONE):
    """Store the buckets of the days from ``since`` to ``through``; other days are left alone.

    ``runs`` has to be the complete run list from ``since`` to now — the caller paged
    past the start of ``since`` or read the list to its end. ``since`` is the first day
    the read covered whole: the day a page stopped inside is not passed, so a day an
    earlier read stored completely is never replaced by the tail of one page. Replacing
    a frozen day is what keeps a rerun from counting the same run twice.

    The frontier (``final_through``) only moves over days that are stored: a read that
    stopped above it keeps the days it covered and leaves the gap for the next read,
    instead of claiming days nobody read. Totals are read as "the days from
    ``first_day`` to ``final_through`` were each read whole".
    """
    if since is not None and since > through:
        return {}
    # GitHub names a run after its workflow file when the file fails to parse; resolve the
    # workflow's real name first, exactly as the calendar does.
    names = {run.get("workflow_id"): run["name"] for run in runs
             if run.get("name") and not re.search(r"\.ya?ml$", run["name"])}
    latest = {}
    for run in runs:
        view = _view(run)
        view["name"] = workflow_name(view, names)
        if view["id"] is None:
            continue
        previous = latest.get(view["id"])
        if previous is None or view["attempt"] >= previous["attempt"]:
            latest[view["id"]] = view
    buckets = {}
    for view in latest.values():
        day = local_day(view["created_at"], zone)
        if day is None or day > through or (since is not None and day < since):
            continue
        key = lane_of(view, rules, default_branch)
        if key is None:
            continue
        bucket = buckets.setdefault(day.isoformat(), {}).setdefault(key, dict.fromkeys(OUTCOMES, 0))
        bucket[outcome(view)] += 1
    for day, lanes in buckets.items():
        store["runs"][day] = lanes
    start = since if since is not None else (datetime.fromisoformat(min(buckets)).date() if buckets else None)
    if start is not None:
        first = start.isoformat()
        store["first_day"] = min(store["first_day"] or first, first)
    stored = through.isoformat()
    previous = parse(store.get("final_through"))
    if since is None or previous is None or since <= previous.date() + timedelta(days=1):
        store["final_through"] = max(store["final_through"] or stored, stored)
    return buckets


def record_items(store, kind, items, *, zone=DISPLAY_ZONE):
    """Replace the rows of the given pull requests / issues; returns how many changed."""
    rows, changed = store["items"][kind], 0
    for item in items:
        number, created = item.get("number"), local_day(item.get("created_at"), zone)
        if number is None or created is None:
            continue
        row = {"created": created.isoformat()}
        for field in FIELDS[kind][1:]:
            day = local_day(item.get(f"{field}_at"), zone)
            if day is not None:
                row[field] = day.isoformat()
        if rows.get(str(number)) != row:
            rows[str(number)] = row
            changed += 1
    return changed


def aggregate(store, kind):
    """The ``<kind>:<field>:<day>`` counts ``work_trend.daily_trend`` reads."""
    counts = {}
    for row in store["items"][kind].values():
        for field in FIELDS[kind]:
            day = row.get(field)
            if day:
                key = f"{kind}:{field}_at:{day}"
                counts[key] = counts.get(key, 0) + 1
    return counts


def trend(store, kind, today, *, zone=DISPLAY_ZONE):
    """The series the trend cards read: complete once the item history was read to its end
    (``backfilled`` also requires the run days, which PPMA's fan-out makes slow to page)."""
    series = daily_trend(aggregate(store, kind), kind, today,
                         complete=bool(store.get("backfilled") or store.get("items_complete")))
    if series:
        # The store keeps its days in the board's display zone, not in UTC as upstream does.
        series["timezone"] = zone.tzname(None)
    return series


def totals(store):
    """What the store holds, for the board's own note about where its history ends."""
    return {"first_day": store.get("first_day"), "final_through": store.get("final_through"),
            "backfilled": bool(store.get("backfilled")), "items_complete": bool(store.get("items_complete")),
            "run_days": len(store["runs"]),
            "runs": sum(sum(counts.values()) for lane in store["runs"].values() for counts in lane.values()),
            "prs": len(store["items"]["prs"]), "issues": len(store["items"]["issues"])}
