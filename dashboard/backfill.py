#!/usr/bin/env python3
"""Read the repository's whole history into the per-day store, once.

A collection reads only the newest minutes of a busy repository, so the lane
calendar and the Issue / PR trend cards start out empty. This walks every Actions
run and every pull request / issue back to the repository's first day and writes
the per-day store ``publish.py`` keeps reading and extending afterwards.

The store lives in ``dashboard/.cache/<owner>_<name>/history.json``, one per
repository (never committed), and can be built again at any time; only one full read
is ever needed per repository.

Modified by PPMA (#1468): see dashboard/NOTICE and UPSTREAM.md for the change.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re

from gsb import daily_history, history_sync
from gsb.github import GitHub, GitHubError, discover_token

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default="Jianyu010/PPMA")
    parser.add_argument("--history", default=None,
                        help="per-day store, one per repository "
                             "(default: dashboard/.cache/<owner>_<name>/history.json)")
    parser.add_argument("--settings", default=str(ROOT / "board-config.json"))
    parser.add_argument("--run-pages", type=int, default=600, help="Actions pages (100 runs each) the read may spend")
    parser.add_argument("--item-pages", type=int, default=200, help="pages for the pull request and issue lists")
    args = parser.parse_args()
    if args.history is None:
        # One store per repository: a store built for another one would claim its days.
        args.history = str(ROOT / ".cache" / re.sub(r"[^A-Za-z0-9_.-]+", "_", args.repo) / "history.json")

    token, _ = discover_token()
    if not token:
        raise SystemExit("a token is required: export GITHUB_TOKEN, or run gh auth login")
    try:
        settings = json.loads(Path(args.settings).read_text(encoding="utf-8"))
        gh = GitHub(token, timeout=30)
        default_branch = gh.get(f"/repos/{args.repo}").get("default_branch", "main")
        store = daily_history.load(args.history)
        summary = history_sync.sync(gh, args.repo, store, rules=settings.get("workflows", {}),
                                    default_branch=default_branch, full=True,
                                    run_pages=args.run_pages, item_pages=args.item_pages,
                                    now=datetime.now(timezone.utc))
    except (GitHubError, OSError, ValueError) as error:
        # API messages can carry request context; report only a stable category.
        failure = {"ok": False, "error": getattr(error, "kind", type(error).__name__)}
        if isinstance(error, GitHubError):
            failure["status"] = error.status
        print(json.dumps(failure))
        return 1
    # A read that stopped early (``complete`` false) still keeps the days it covered, so the
    # calendar is better than before; it exits non-zero because the history is not whole yet.
    daily_history.save(args.history, store)
    print(json.dumps({"ok": summary["complete"], **summary, "store": daily_history.totals(store),
                      "requests": getattr(gh, "calls", None)}, ensure_ascii=False))
    return 0 if summary["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
