"""Read the repository's history into the daily store, once and then incrementally.

The first read walks every Actions run and every pull request and issue back to the
repository's first day; later reads stop as soon as they reach what the store holds,
so a daily collection pays for the days since the previous one (a few run pages) and
nothing more.

Runs are paged without a trigger filter on purpose: a day is only stored once every
run newer than that day has been seen, and the unfiltered list newest-first is the
only reading where that is true for all lanes at once.

Modified by PPMA (#1468): see dashboard/NOTICE and UPSTREAM.md for the change.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from time import sleep

from .ci_lanes import DISPLAY_ZONE, WINDOW_DAYS, parse
from .daily_history import freeze, local_day, record_items
from .github import GitHubError

PAGE = 100
# A flaky link must not look like the end of a list: these kinds are retried, a refused
# request is not (a rate limit resets in minutes, a bad token never).
TRANSIENT = ("network", "server")
RETRIES = 3
BACKOFF = (0.5, 2.0)


def _day_start(day, zone=DISPLAY_ZONE):
    return datetime(day.year, day.month, day.day, tzinfo=zone).astimezone(timezone.utc)


def _stamps(rows, field):
    found = [stamp for stamp in (parse(row.get(field)) for row in rows) if stamp]
    return min(found) if found else None


def _page(gh, path, query, retries=RETRIES):
    """One list page, retried while the failure looks like a bad link."""
    for attempt in range(retries):
        try:
            return gh.get(path, query), None
        except GitHubError as error:
            if getattr(error, "kind", "error") not in TRANSIENT or attempt + 1 >= retries:
                return None, getattr(error, "kind", "error")
            sleep(BACKOFF[min(attempt, len(BACKOFF) - 1)])
    return None, "error"


def _pager(gh, path, params, key, *, pages, done=None):
    """Page a list newest-first; returns ``(rows, stop)``.

    ``stop`` is ``"end"`` (the list ran out), ``"done"`` (the caller's stop condition
    was reached), ``"pages"`` (the page budget ran out) or the error kind of a request
    that was refused after its retries. Only the first two mean the list was read as
    far as the caller needed; the rows of a partial read are still returned.
    """
    rows_out = []
    for page in range(1, pages + 1):
        data, error = _page(gh, path, {**params, "per_page": PAGE, "page": page})
        if error:
            return rows_out, error
        rows = (data.get(key) if key else data) or []
        if not rows:
            return rows_out, "end"
        rows_out.extend(rows)
        if len(rows) < PAGE:
            return rows_out, "end"
        if done and done(rows):
            return rows_out, "done"
    return rows_out, "pages"


def sync(gh, repo, store, *, rules=None, default_branch="main", zone=DISPLAY_ZONE, now=None,
         full=False, run_pages=600, item_pages=200):
    """Update ``store`` in place and return what was read.

    ``full`` walks the whole history (the backfill); otherwise the walk stops at what
    ``store`` already holds, and a store that holds nothing yet reads the displayed
    window back so the calendar can be filled without a backfill. Today is never
    stored: only a finished day is complete.
    """
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    today = now.astimezone(zone).date()
    target = today - timedelta(days=1)
    floor_day = today - timedelta(days=WINDOW_DAYS)
    floor = _day_start(floor_day, zone)
    since_day = store.get("final_through")
    if full:
        stop_at = None
    elif since_day:
        stop_at = _day_start(datetime.fromisoformat(since_day).date(), zone)
        # A first read can stop above the window floor (the page budget ran out, or a
        # page was refused) after the frontier has already moved to yesterday. Stopping
        # at the frontier from then on would never read the days below it, so keep
        # walking to the floor until a read has actually reached it — or until a read
        # ran off the end of the list, which means the repository holds nothing older
        # and the window can never be filled any further. Both comparisons are made in
        # the board's own days: ``floor`` is a UTC instant, its date is the day before.
        first_day = parse(store.get("first_day"))
        reached = first_day is not None and first_day.date() <= floor_day
        if not store.get("backfilled") and not store.get("runs_exhausted") and not reached:
            stop_at = floor
    else:
        stop_at = floor
    done = (lambda rows: (_stamps(rows, "created_at") or now) < stop_at) if stop_at else None
    runs, runs_stop = _pager(gh, f"/repos/{repo}/actions/runs", {}, "workflow_runs", pages=run_pages, done=done)
    if runs_stop == "end":
        # The list has no older run: the window is as complete as this repository allows.
        store["runs_exhausted"] = True
    summary = {"runs": len(runs), "runs_stop": runs_stop, "through": None, "prs": 0, "prs_stop": None,
               "prs_changed": 0, "issues": 0, "issues_stop": None, "issues_changed": 0, "complete": False}
    finished = runs_stop in ("end", "done")
    if runs:
        oldest = local_day((_stamps(runs, "created_at") or now).isoformat(), zone)
        # The list is newest-first, so every day after the one the oldest run sits in was
        # read whole; that day itself may be the page the walk stopped inside. Only a read
        # that reached the list's end has its oldest day whole too. Days below the covered
        # start keep what an earlier read stored: this page holds only their tail, and
        # freezing it would shrink a day that is already complete.
        covered_from = oldest if runs_stop == "end" else oldest + timedelta(days=1)
        covered = covered_from <= target
        if covered:
            freeze(store, runs, since=covered_from, through=target, rules=rules,
                   default_branch=default_branch, zone=zone)
            summary["through"] = target.isoformat()
        # "end" is the whole list, so its oldest day needs no day below it to be complete.
        summary["complete"] = bool(finished and (covered or runs_stop == "end"))
        store["synced"]["runs"] = target.isoformat()
    else:
        # An empty list that was read to its end is a completed read of a repository
        # that has run nothing; anything else read nothing at all.
        summary["complete"] = runs_stop == "end"
    # Pulls and issues are upserted by number, so a re-read of the same item is a no-op.
    since = None if full else store["synced"].get("prs")
    pr_done = (lambda rows: (_stamps(rows, "updated_at") or now) < parse(since)) if since else None
    pulls, prs_stop = _pager(gh, f"/repos/{repo}/pulls", {"state": "all", "sort": "updated", "direction": "desc"},
                             None, pages=item_pages, done=pr_done)
    summary["prs"], summary["prs_stop"] = len(pulls), prs_stop
    summary["prs_changed"] = record_items(store, "prs", pulls, zone=zone)
    if prs_stop in ("end", "done"):
        store["synced"]["prs"] = now.isoformat()
    since = None if full else store["synced"].get("issues")
    params = {"state": "all", "sort": "updated", "direction": "desc"}
    if since:
        params["since"] = since
    issues, issues_stop = _pager(gh, f"/repos/{repo}/issues", params, None, pages=item_pages)
    issues = [item for item in issues if "pull_request" not in item]
    summary["issues"], summary["issues_stop"] = len(issues), issues_stop
    summary["issues_changed"] = record_items(store, "issues", issues, zone=zone)
    if issues_stop in ("end", "done"):
        # A partial item read must be repeated, so the checkpoint only moves on a finished list.
        store["synced"]["issues"] = now.isoformat()
    # The history is only whole when the item lists were read too: the trend cards draw
    # them, and a refused or budget-limited pulls / issues read leaves series that a
    # later collection retries. So "complete" and the backfilled flag wait for both.
    items_finished = prs_stop in ("end", "done") and issues_stop in ("end", "done")
    # The trend cards draw these item rows, not the run days: a repository whose pull and issue
    # lists were read to the end has complete series even while the run history still pages (PPMA
    # fans out thousands of runs a day, so its run read needs many collections).
    store["items_complete"] = bool(store.get("items_complete") or items_finished)
    summary["complete"] = bool(summary["complete"] and items_finished)
    if full and summary["complete"]:
        store["backfilled"] = True
    return summary
