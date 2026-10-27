"""OpenCode review rounds per merged PR — how often a PR comes back after review.

Every OpenCode review carries ``<!-- opencode-review:sha=<head> -->`` and one verdict
line (``Verdict: ⛔ …`` / ``Verdict: ✅ …``). One review of one head commit is one
round: a push that makes the reviewer look again is what a "打回" costs, while a
workflow re-run of the same commit is not a new round and is not counted twice.

The sample is the merged PRs of the last ``WINDOW_DAYS``, read by a single GraphQL
search so the board costs one request instead of one per PR. Statistics are taken
over PRs that were actually reviewed: a PR merged without review did not take zero
rounds, it has no round count at all.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
import re
import statistics

from .github import GitHubError

SHA_MARK = re.compile(r"opencode-review:sha=([0-9a-f]{7,40})")
VERDICT = re.compile(r"Verdict:\s*(⛔|✅)")
HEADING = "OpenCode review"
WINDOW_DAYS = 30
MAX_PRS = 40
MAX_ROWS = 60
MAX_REVIEWS = 100  # one GraphQL page; a PR past it is flagged rather than silently undercounted
FALLBACK_PRS = 8

SEARCH = """
query($q: String!, $first: Int!) {
  search(query: $q, type: ISSUE, first: $first) {
    nodes {
      ... on PullRequest {
        number title url mergedAt additions deletions changedFiles
        author { login }
        reviews(last: %d) { nodes { submittedAt body } }
      }
    }
  }
}
""" % MAX_REVIEWS


def _time(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def _rounds(reviews) -> tuple[int, int, str | None]:
    """Distinct reviewed commits and how many of them came back blocking."""
    latest: dict[str, tuple[str, bool]] = {}
    for review in reviews or ():
        if not isinstance(review, dict):
            continue
        body = str(review.get("body") or "")
        if HEADING not in body:
            continue
        match = SHA_MARK.search(body)
        if not match:
            continue
        verdict = VERDICT.search(body)
        blocking = bool(verdict and verdict.group(1) == "⛔")
        at = str(review.get("submittedAt") or "")
        sha = match.group(1)
        # A re-run of the same commit replaces its verdict instead of adding a round.
        if sha not in latest or at >= latest[sha][0]:
            latest[sha] = (at, blocking)
    if not latest:
        return 0, 0, None
    rejections = sum(1 for _, blocking in latest.values() if blocking)
    times = sorted(at for at, _ in latest.values() if at)
    return len(latest), rejections, (times[0] if times else None)


def _percentile(values: list[int], fraction: float) -> int | None:
    """Nearest-rank percentile, the same definition the soak P95 uses."""
    ordered = sorted(values)
    if not ordered:
        return None
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


def _row(node: dict) -> dict | None:
    number = node.get("number")
    merged = node.get("mergedAt")
    if not isinstance(number, int) or not merged:
        return None
    reviews = (node.get("reviews") or {}).get("nodes") or []
    rounds, rejections, first = _rounds(reviews)
    additions, deletions = node.get("additions"), node.get("deletions")
    return {
        "number": number,
        "title": str(node.get("title") or "")[:160],
        "url": node.get("url"),
        "author": ((node.get("author") or {}).get("login")),
        "merged_at": merged,
        "rounds": rounds,
        "rejections": rejections,
        "first_review_at": first,
        # A full page may hide older commits; the collector says so instead of undercounting silently.
        "truncated": len(reviews) >= MAX_REVIEWS,
        "additions": additions if isinstance(additions, int) and additions >= 0 else None,
        "deletions": deletions if isinstance(deletions, int) and deletions >= 0 else None,
        "files": node.get("changedFiles") if isinstance(node.get("changedFiles"), int) else None,
    }


def summarize(rows: list[dict], *, days: int, since: str, until: str, source: str,
              notes: list[str]) -> dict:
    reviewed = [row["rounds"] for row in rows if row["rounds"] > 0]
    buckets = []
    for rounds in (1, 2, 3, 4, 5):
        buckets.append({"rounds": str(rounds), "count": reviewed.count(rounds)})
    buckets.append({"rounds": "6+", "count": sum(1 for value in reviewed if value >= 6)})
    ordered = sorted(rows, key=lambda row: (row["rounds"], row["rejections"],
                                            (row["additions"] or 0) + (row["deletions"] or 0)),
                     reverse=True)
    return {
        "window": {"days": days, "since": since, "until": until, "prs": len(rows),
                   "reviewed": len(reviewed), "source": source},
        "stats": {
            "mean": round(statistics.fmean(reviewed), 2) if reviewed else None,
            "median": statistics.median(reviewed) if reviewed else None,
            "p95": _percentile(reviewed, 0.95),
            "max": max(reviewed) if reviewed else None,
            "rejections_mean": round(statistics.fmean(row["rejections"] for row in rows
                                                      if row["rounds"] > 0), 2) if reviewed else None,
        },
        "distribution": buckets,
        "rows": ordered[:MAX_ROWS],
        "notes": notes[:6],
        "generated_at": until,
    }


def _rest_fallback(gh, repo: str, query: str, notes: list) -> list[dict]:
    """No GraphQL: one search plus a bounded number of per-PR review reads."""
    hits = gh.get("/search/issues", {"q": query, "per_page": FALLBACK_PRS}).get("items") or []
    rows = []
    for hit in hits[:FALLBACK_PRS]:
        number = hit.get("number")
        stub = hit.get("pull_request") or {}
        merged = hit.get("closed_at") if stub.get("merged_at") else None
        if not isinstance(number, int) or not merged:
            continue
        try:
            reviews = gh.get(f"/repos/{repo}/pulls/{number}/reviews", {"per_page": 100})
        except GitHubError as error:
            notes.append(f"PR #{number} 的评审读取失败（{error.kind}）")
            continue
        rounds, rejections, first = _rounds([{"submittedAt": r.get("submitted_at"), "body": r.get("body")}
                                             for r in reviews if isinstance(r, dict)])
        rows.append({"number": number, "title": str(hit.get("title") or "")[:160],
                     "url": hit.get("html_url"), "author": (hit.get("user") or {}).get("login"),
                     "merged_at": merged, "rounds": rounds, "rejections": rejections,
                     "first_review_at": first, "truncated": len(reviews) >= 100,
                     "additions": None, "deletions": None, "files": None})
    notes.append(f"GraphQL 不可用，改读最近 {FALLBACK_PRS} 个合并 PR（REST）")
    return rows


def collect(gh, cfg, now: datetime, *, days: int = WINDOW_DAYS, limit: int = MAX_PRS) -> dict:
    if cfg is None:
        raise ValueError("review rounds need a config")
    if now.tzinfo is None:
        raise ValueError("review rounds need an aware clock")
    until = now.astimezone(timezone.utc)
    since = until - timedelta(days=days)
    query = (f"repo:{cfg.repo} is:pr is:merged merged:>={since:%Y-%m-%d} "
             f"sort:updated")
    notes: list[str] = []
    source = "GraphQL search"
    try:
        data = gh.graphql(SEARCH, {"q": query, "first": min(limit, 100)}) or {}
        nodes = ((data.get("search") or {}).get("nodes")) or []
    except GitHubError as error:
        notes.append(f"GraphQL 搜索失败（{error.kind}）")
        nodes = []
        source = "REST fallback"
        rows = _rest_fallback(gh, cfg.repo, query, notes)
    else:
        rows = []
        for node in nodes:
            row = _row(node if isinstance(node, dict) else {})
            merged = _time((row or {}).get("merged_at"))
            if row and merged and merged >= since:
                rows.append(row)
        rows.sort(key=lambda row: str(row.get("merged_at") or ""), reverse=True)
        rows = rows[:limit]
    if not rows:
        notes.append(f"最近 {days} 天没有可读的已合并 PR")
    elif not any(row["rounds"] for row in rows):
        notes.append("窗口内的 PR 都没有 OpenCode 评审记录")
    reviewed = sum(1 for row in rows if row["rounds"])
    if rows and reviewed < len(rows):
        notes.append(f"{len(rows)} 个合并 PR 中 {len(rows) - reviewed} 个没有 OpenCode 评审记录，不计入平均与 P95")
    if any(row.get("truncated") for row in rows):
        numbers = ", ".join(f"#{row['number']}" for row in rows if row.get("truncated"))
        notes.append(f"{numbers} 的评审超过 {MAX_REVIEWS} 条，更早的轮次没有计入")
    return summarize(rows, days=days, since=since.isoformat().replace("+00:00", "Z"),
                     until=until.isoformat(), source=source, notes=notes)
