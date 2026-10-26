"""Actions runs for the displayed lanes, back to the calendar window.

The global run list is a snapshot of the repository's *most recent* activity: on a
busy repository one page covers minutes, because every PR push fans out into
several workflows. A lane's own trigger is rare by construction — one schedule a
night — so paging by trigger is what reaches back across the calendar. A lane is
read back as far as the trigger it exists for (``LANE_CADENCE``), so "no cell that
night" can mean "the night did not run" instead of "the night was not read".

Modified by PPMA (#1468): see dashboard/NOTICE and UPSTREAM.md for the change.
"""
from __future__ import annotations

import re

from .ci_lanes import WINDOW_DAYS, parse, window_start
from .github import GitHubError

# (event, pages): how far each trigger's own history is paged. A lane whose
# slices all reach the window start has nothing left to mark as uncollected.
SLICES = (("schedule", 3), ("workflow_dispatch", 2), ("push", 6), ("merge_group", 1))
RECENT_PAGES = 1
PAGE_SIZE = 100
# The trigger that sets each lane's cadence: a lane is read back as far as the trigger
# it exists for. A night's lane follows the schedule, so a night that was read and did
# not run stays an empty cell instead of being hatched as unread.
LANE_CADENCE = {"pr": "recent", "main": "push", "merge_queue": "merge_group",
                "daily": "schedule", "release": "push"}


def _oldest(rows):
    stamps = [stamp for stamp in (parse(row.get("created_at")) for row in rows) if stamp]
    return min(stamps) if stamps else None


def _page(gh, repo, *, event, since, pages, page_size, optional):
    """Page one trigger's runs, newest first, and say whether the window was reached.

    ``optional`` slices (the per-trigger ones) degrade to a gap when GitHub
    refuses them; the repository's newest runs are required for the PR lane.
    """
    rows, complete = [], False
    for page in range(1, pages + 1):
        params = {"per_page": page_size, "page": page}
        if event:
            params["event"] = event
        try:
            found = gh.get(f"/repos/{repo}/actions/runs", params).get("workflow_runs") or []
        except GitHubError:
            if optional:
                return rows, False
            raise
        rows.extend(found)
        if len(found) < page_size:
            complete = True
            break
        oldest = _oldest(found)
        if oldest is not None and oldest < since:
            complete = True
            break
    return rows, complete


def _displayed(row, patterns):
    """A push run only reaches a lane when its workflow is one the board draws."""
    name = row.get("name") or ""
    return any(re.search(pattern, name, re.I) for pattern in patterns)


def collect(gh, repo, now, *, days=WINDOW_DAYS, slices=SLICES, recent_pages=RECENT_PAGES,
            page_size=PAGE_SIZE, patterns=()):
    """Return ``(runs, coverage)``.

    ``runs`` maps run id to the raw run record; the caller sorts and slims them.
    ``coverage`` maps a lane key to the instant before which that lane has no
    data, or ``None`` when the lane's window is fully read. ``patterns`` are the
    board's lane patterns: the push slice keeps only the workflows they name, so
    a branch pushing an unrelated workflow file does not drown the main lane.
    """
    since = window_start(now, days)
    runs, reach = {}, {}
    for event, pages in slices:
        rows, complete = _page(gh, repo, event=event, since=since, pages=pages,
                               page_size=page_size, optional=True)
        reach[event] = None if complete else _oldest(rows)
        for row in rows:
            if event == "push" and patterns and not _displayed(row, patterns):
                continue
            if row.get("id") is not None:
                runs.setdefault(row["id"], row)
    rows, complete = _page(gh, repo, event=None, since=since, pages=recent_pages,
                           page_size=page_size, optional=False)
    reach["recent"] = None if complete else _oldest(rows)
    for row in rows:
        if row.get("id") is not None:
            runs.setdefault(row["id"], row)
    coverage = {}
    for lane, cadence in LANE_CADENCE.items():
        bound = reach.get(cadence)
        # ISO text keeps the snapshot JSON-ready and matches the incremental path's input.
        coverage[lane] = bound.isoformat() if bound else None
    return runs, coverage
