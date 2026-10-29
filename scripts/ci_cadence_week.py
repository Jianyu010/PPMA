"""Which tier this Tuesday's cadence run executes: Weekly, or the release-week Biweekly.

#1283 D11 fixes the two cadences on release Fridays: ``2026-10-23`` is the first,
every ``PERIOD_DAYS`` days after it is another, and the Tuesday before one is that
release cycle's biweekly candidate week (:mod:`scripts.ci_cadence_candidate`).
Every other Tuesday is a weekly week, so the two cadences alternate on the same
Tuesday slot instead of running two lanes.

GitHub starts a scheduled run late -- #1284 measured 4h58m on 2026-10-27 -- so the
week is decided from the Tuesday the run was *scheduled* for (the most recent
Tuesday 15:00 UTC, this lane's own cron, inside :data:`WINDOW`), never from the
wall clock at which the job happened to start. Only a ``schedule`` event may be
that Tuesday's run, and only a time inside the window: a manual dispatch pays for
nothing but the Weekly tier, because no release week was anchored to it and the
expensive tier would spend the D8 cap twice (#1284 F1).

Nothing here reads an artifact, writes a ref or authorizes a release or a
candidate freeze; the lane it feeds stays report-only (#1284).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

ANCHOR = date(2026, 10, 23)
"""The first release Friday (#1283 D11)."""

PERIOD_DAYS = 14
"""Release Fridays, and so the two cadences, repeat every two weeks."""

TUESDAY = 1
"""The weekday ``cadence-evidence.yml``'s cron fires on (``0 15 * * 2``)."""

SCHEDULED_UTC = time(15, 0)
"""The cron's UTC time of day, so a delayed run still knows which Tuesday it is."""

WINDOW = timedelta(hours=36)
"""How late a scheduled run may start and still be that Tuesday's run.

The largest delay #1284 observed on the gate box was under six hours; 36 hours
leaves room for a whole missed night without mistaking a manual dispatch for a
scheduled run, because the next Tuesday is a week away.
"""

TIERS = ("weekly", "biweekly")

NO_WEEKLY_CHECKPOINT = "biweekly week: no weekly checkpoint is due"
"""The checkpoint observer's reason for a release week: it has no Weekly run to prove.

The ``weekly-YYYY-MM-DD`` tag is a Weekly rollback point (#1283 D11), so a Tuesday
that ran the biweekly lane must not produce one; the observer reports this reason
and stays green instead of reading the biweekly artifacts as a failed Weekly proof.
"""


def scheduled_tuesday(at: datetime, *, window: timedelta = WINDOW) -> date | None:
    """The Tuesday ``15:00`` UTC the run at ``at`` was scheduled for, if any."""
    if at.tzinfo is None:
        raise ValueError("a cadence run time must be timezone-aware")
    moment = at.astimezone(UTC)
    boundary = datetime.combine(
        (moment - timedelta(days=(moment.weekday() - TUESDAY) % 7)).date(),
        SCHEDULED_UTC,
        tzinfo=UTC,
    )
    if boundary > moment:
        boundary -= timedelta(days=7)
    return boundary.date() if moment - boundary <= window else None


def week(
    at: datetime,
    *,
    anchor: date = ANCHOR,
    period_days: int = PERIOD_DAYS,
    window: timedelta = WINDOW,
    scheduled: bool = True,
) -> dict[str, Any]:
    """Classify one cadence run: ``weekly``, or the release week's ``biweekly``.

    ``release_friday`` is only named for a biweekly week, so a caller cannot read
    a Friday out of an interval week and treat it as a release.  ``scheduled`` is
    the run's own event: a dispatch inside the window was never anchored to that
    Tuesday, so it pays for nothing but the weekly tier (#1284 F1).
    """
    if period_days <= 0:
        raise ValueError("the cadence period must be a positive number of days")
    if not scheduled:
        return {
            "tier": "weekly",
            "week": None,
            "release_friday": None,
            "reason": "not a scheduled run",
        }
    tuesday = scheduled_tuesday(at, window=window)
    if tuesday is None:
        return {
            "tier": "weekly",
            "week": None,
            "release_friday": None,
            "reason": "not a scheduled Tuesday run",
        }
    release_friday = tuesday + timedelta(days=3)
    if tuesday <= anchor or (release_friday - anchor).days % period_days != 0:
        return {
            "tier": "weekly",
            "week": tuesday.isoformat(),
            "release_friday": None,
            "reason": "interval week",
        }
    return {
        "tier": "biweekly",
        "week": tuesday.isoformat(),
        "release_friday": release_friday.isoformat(),
        "reason": "release week",
    }


def _moment(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not an ISO-8601 time: {value}") from exc
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError("the run time must carry a UTC offset")
    return parsed


def main(argv: list[str] | None = None) -> int:
    """Print the tier for one run time; append GitHub output lines when asked."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--at",
        type=_moment,
        default=None,
        help="the run's authenticated created_at; defaults to now in UTC",
    )
    parser.add_argument("--github-output", type=str, default=None)
    parser.add_argument(
        "--event",
        type=str,
        default="schedule",
        help="the run's own event name; only a schedule may be the release week",
    )
    parser.add_argument(
        "--anchor", type=date.fromisoformat, default=ANCHOR, help="first release Friday"
    )
    parser.add_argument("--period-days", type=int, default=PERIOD_DAYS)
    parser.add_argument("--json", action="store_true", help="print the whole classification")
    args = parser.parse_args(argv)
    at = args.at if args.at is not None else datetime.now(UTC)
    result = week(
        at,
        anchor=args.anchor,
        period_days=args.period_days,
        scheduled=args.event == "schedule",
    )
    if args.json:
        print(json.dumps(result, sort_keys=True))
    else:
        print(f"tier={result['tier']}")
        print(f"week={result['week'] or 'none'}")
        print(f"release_friday={result['release_friday'] or 'none'}")
        print(f"reason={result['reason']}")
    if args.github_output:
        lines = [f"tier={result['tier']}", f"week={result['week'] or ''}"]
        with open(args.github_output, "a", encoding="utf-8") as output:
            output.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
