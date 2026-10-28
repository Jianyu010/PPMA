"""The morning brief: one read-only decision for the person watching the nightly.

The board already carries every run, issue and release. This module turns them
into the four things a release manager actually needs before coffee:

- a verdict (red / amber / green) with the handful of reasons behind it;
- last night's Nightly, including check / soak / live evidence and failed jobs;
- release readiness: the next scheduled release, the proved candidate and the
  release PR;
- a deduplicated action list, with a stable fingerprint per problem and a
  ``kind`` (infra / flake / regression / model / config) so a rerun is not
  mistaken for a code regression.

It is a pure projection over the snapshot; it reads no API and writes nothing.
Every missing input degrades to ``None``/an empty list, never to a false green.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone
import re

from .ci_lanes import outcome as lane_outcome

DISPLAY = timezone(timedelta(hours=8), "Asia/Shanghai")
DEFAULT_ANCHOR = date(2026, 10, 23)
DEFAULT_PERIOD_DAYS = 14
PROOF_STEPS = ("Soak night (make soak)", "Live tests (make live)")
FAILED = ("failure", "timed_out", "startup_failure")
SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}
FINDING_TITLE = re.compile(r"^Nightly finding \((critical|high|medium|low)\):\s*(.+)$", re.I)
FAILURE_TITLE = re.compile(r"^Nightly failed\b", re.I)
FINDING_MARKER = re.compile(r"<!-- nightly-finding: ([0-9a-f]{16}) -->")
KIND_NAMES = {
    "infra": "基础设施",
    "flake": "不稳定",
    "regression": "回归",
    "model": "模型/网关",
    "config": "配置",
    "test": "测试缺口",
    "security": "安全",
    "perf": "性能",
    "docs": "文档",
    "unknown": "待定",
}
TYPE_KINDS = {
    "bug": "regression",
    "test": "test",
    "perf": "perf",
    "ci": "infra",
    "security": "security",
    "refactor": "regression",
    "docs": "docs",
}


def _parse(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")) if value else None
    except (TypeError, ValueError):
        return None


def _iso(value):
    return value.isoformat() if value else None


def _order(run):
    return (_parse(run.get("created_at")) or datetime.min.replace(tzinfo=timezone.utc), run.get("id") or 0)


def latest_attempts(runs):
    """The latest attempt of every run id, newest first."""
    latest = {}
    for run in runs or ():
        if not isinstance(run, dict) or run.get("id") is None:
            continue
        previous = latest.get(run["id"])
        if previous is None or (run.get("attempt") or 1) >= (previous.get("attempt") or 1):
            latest[run["id"]] = run
    return sorted(latest.values(), key=_order, reverse=True)


def _matches(name, patterns):
    return any(re.search(pattern, name or "", re.I) for pattern in patterns or ())


def _outcome(run):
    return lane_outcome(run) if run else None


def _jobs(run):
    jobs = (run or {}).get("jobs") or []
    return jobs if isinstance(jobs, list) else []


def _steps(run):
    """Every step name -> conclusion in a run, or None when jobs were not read."""
    if (run or {}).get("jobs_status") == "unavailable" or not _jobs(run):
        return None
    found = {}
    for job in _jobs(run):
        for step in job.get("steps") or []:
            if step.get("name"):
                found[step["name"]] = step.get("conclusion")
    return found


def proof(run):
    """Whether the night actually ran the soak and the live tests.

    ``None`` means the job detail was not collected, so the board must say
    "unknown" rather than "off"; ``False`` for a step means it did not pass.
    """
    steps = _steps(run)
    if steps is None:
        return {"soak": None, "live": None, "proved": None}
    soak, live = steps.get(PROOF_STEPS[0]) == "success", steps.get(PROOF_STEPS[1]) == "success"
    return {"soak": soak, "live": live, "proved": soak and live}


def failed_jobs(run):
    """Jobs that failed. A green job with a failed optional step is not one.

    ``continue-on-error`` steps leave a failure conclusion behind while the job and
    the run still conclude success; counting those would turn a green night red.
    """
    return [job for job in _jobs(run) if job.get("conclusion") in FAILED]


def optional_step_jobs(run):
    """Jobs that passed but contain a step left at a failure conclusion."""
    return [job for job in _jobs(run)
            if job.get("conclusion") not in FAILED and job.get("failed_steps")]


def _job_brief(job):
    return {
        "name": job.get("name"),
        "conclusion": job.get("conclusion"),
        "url": job.get("url"),
        "failed_steps": list(job.get("failed_steps") or []),
        "steps": [{"name": step.get("name"), "conclusion": step.get("conclusion")}
                  for step in (job.get("steps") or [])],
    }


def nightly_runs(runs, rules=None):
    """The Nightly workflow, latest attempt per run, newest first.

    The configured ``daily`` patterns are used when they name something; an
    exact ``Nightly`` workflow wins over a looser match such as ``Nightly
    watch``, which is a different workflow and not the nightly build. The
    scheduled fallback is cancelled by the duplicate guard when the external
    nightly timer already dispatched that Beijing-calendar night's run; that
    guard-only cancellation is not another Nightly result.
    """
    patterns = (rules or {}).get("daily") or (r"^Nightly$",)
    candidates = [run for run in latest_attempts(runs or ())
                  if run.get("event") != "workflow_call" and _matches(run.get("name"), patterns)]
    exact = [run for run in candidates if (run.get("name") or "").strip().lower() == "nightly"]
    selected = exact or candidates

    def night_slot(run):
        stamp = _parse(run.get("created_at"))
        if not stamp or stamp.tzinfo is None:
            return None  # Missing/ambiguous dates cannot authorize deduplication.
        return (run.get("branch"), stamp.astimezone(DISPLAY).date())

    # The scheduled fallback sometimes starts hours *after* the real nightly,
    # sees that the dispatch already ran, then cancels itself (#1304). Only a
    # resolved, same-branch, same-local-night dispatch proves a duplicate. A
    # cancelled night without such proof stays visible as a cancelled night.
    dispatched = {night_slot(run) for run in selected
                  if run.get("event") == "workflow_dispatch"
                  and _outcome(run) in ("success", "failure") and night_slot(run) is not None}
    return [run for run in selected if not (
        run.get("event") == "schedule" and _outcome(run) == "cancelled"
        and night_slot(run) in dispatched)]


def _run_brief(run):
    if not run:
        return None
    return {
        "id": run.get("id"),
        "name": run.get("name"),
        "event": run.get("event"),
        "status": run.get("status"),
        "conclusion": run.get("conclusion"),
        "outcome": _outcome(run),
        "created_at": run.get("created_at"),
        "updated_at": run.get("updated_at"),
        "sha": (run.get("sha") or "")[:7],
        "url": run.get("url"),
        "attempt": run.get("attempt") or 1,
        "duration_s": run.get("duration_s"),
        "manual": run.get("event") == "workflow_dispatch",
        "jobs_status": run.get("jobs_status"),
        "jobs": [_job_brief(job) for job in _jobs(run)],
        "failed_jobs": [_job_brief(job) for job in failed_jobs(run)],
        "optional_step_jobs": [_job_brief(job) for job in optional_step_jobs(run)],
        "proof": proof(run),
    }


def nightly_summary(runs, now):
    """Last night's run, how late it is, and whether it proved a release candidate."""
    latest = runs[0] if runs else None
    local = now.astimezone(DISPLAY)
    expected_today = local.replace(hour=2, minute=0, second=0, microsecond=0)
    next_expected = expected_today if local < expected_today else expected_today + timedelta(days=1)
    last_expected = expected_today if local >= expected_today else expected_today - timedelta(days=1)
    created = _parse((latest or {}).get("created_at"))
    missing = created is None or created < last_expected - timedelta(hours=2)
    current = _run_brief(latest)
    if current:
        current["age_hours"] = round((now - created).total_seconds() / 3600, 1) if created else None
    result = {
        "workflow": (latest or {}).get("name") or "Nightly",
        "latest": current,
        "outcome": _outcome(latest) if latest else "missing",
        "missing": missing,
        "last_expected": _iso(last_expected.astimezone(timezone.utc)),
        "next_expected": _iso(next_expected.astimezone(timezone.utc)),
        "proof": proof(latest) if latest else {"soak": None, "live": None, "proved": None},
        "notes": [],
    }
    if latest and current.get("jobs_status") == "unavailable":
        result["notes"].append("Nightly 的 job 明细暂不可读，soak/live 证据未知。")
    elif latest and not current.get("jobs"):
        result["notes"].append("Nightly 运行未采集 job 明细，soak/live 证据未知。")
    if missing:
        result["notes"].append("最近一次 Nightly 早于本期 02:00 的计划时间。")
    return result


def _duration(run):
    if run.get("duration_s") is not None:
        return run["duration_s"]
    start, end = _parse(run.get("started_at")), _parse(run.get("updated_at"))
    return max(0, int((end - start).total_seconds())) if start and end else None


def _median(values):
    values = sorted(value for value in values if value is not None)
    if not values:
        return None
    middle = len(values) // 2
    return int(values[middle]) if len(values) % 2 else int((values[middle - 1] + values[middle]) / 2)


def _percentile(values, share):
    values = sorted(value for value in values if value is not None)
    if not values:
        return None
    index = min(len(values) - 1, max(0, round((len(values) - 1) * share)))
    return int(values[index])


def trend(runs, now):
    """Counts, green streak and recovery time for one workflow's runs."""
    chrono = sorted(runs or (), key=_order)
    outcomes = [_outcome(run) for run in chrono]
    counts = Counter(outcomes)
    decided = counts["success"] + counts["failure"]
    streak = 0
    for run in reversed(chrono):
        value = _outcome(run)
        if value == "success":
            streak += 1
        elif value == "failure":
            break
        # A cancelled or running night is not a result and breaks no streak.
    gaps = []
    for index, run in enumerate(chrono):
        if _outcome(run) != "failure":
            continue
        start = _parse(run.get("created_at"))
        recover = next((other for other in chrono[index + 1:] if _outcome(other) == "success"), None)
        end = _parse((recover or {}).get("created_at"))
        if start and end:
            gaps.append((end - start).total_seconds() / 3600)
    durations = [_duration(run) for run in chrono if _outcome(run) in ("success", "failure")]
    successes = [run for run in reversed(chrono) if _outcome(run) == "success"]
    failures = [run for run in reversed(chrono) if _outcome(run) == "failure"]
    detailed = [run for run in chrono if _steps(run) is not None]
    return {
        "total": len(chrono),
        "success": counts["success"],
        "failure": counts["failure"],
        "cancelled": counts["cancelled"],
        "running": counts["running"],
        "other": counts["other"],
        "success_rate": round(counts["success"] * 100 / decided, 1) if decided else None,
        "green_streak": streak,
        "mttr_hours": round(sorted(gaps)[len(gaps) // 2], 1) if gaps else None,
        "median_duration_s": _median(durations),
        "p95_duration_s": _percentile(durations, 0.95),
        "last_success": _run_brief(successes[0]) if successes else None,
        "last_failure": _run_brief(failures[0]) if failures else None,
        "proved_nights": sum(1 for run in detailed if proof(run)["proved"] is True),
        "soak_off_nights": sum(1 for run in detailed if _outcome(run) == "success" and proof(run)["soak"] is False),
        "detail_nights": len(detailed),
    }


def _job_previous(job_name, older):
    for run in older:
        for job in _jobs(run):
            if job.get("name") == job_name:
                return job.get("conclusion")
    return None


def classify_job(job, older=()):
    """Name the likeliest cause from the job, its steps and the previous night."""
    step_names = [step.get("name") or "" for step in (job.get("steps") or []) if isinstance(step, dict)]
    text = " ".join([job.get("name") or "", *(job.get("failed_steps") or []), *step_names]).lower()
    if job.get("conclusion") in ("timed_out", "startup_failure"):
        return "infra"
    if re.search(r"runner|network|dns|curl|fetch|proxy|rate limit|429|403|artifact|cache|setup|install|permission|connection|checkout|timeout", text):
        return "infra"
    if re.search(r"soak|live|model|llm|gateway|prompt|\bask\b", text):
        return "model"
    if _job_previous(job.get("name"), older) == "success":
        return "flake"
    if re.search(r"test|pytest|unit|e2e|gate|build|lint|type|check|coverage", text):
        return "regression"
    return "unknown"


def _fingerprint(*parts):
    text = " ".join(str(part or "") for part in parts).lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:120] or "unknown"


def _failed_job_items(run, older, source="nightly"):
    items = []
    for job in failed_jobs(run):
        kind = classify_job(job, older)
        name = job.get("name") or "job"
        history = []
        for other in [run, *older]:
            match = next((row for row in _jobs(other) if row.get("name") == name), None)
            if match and match.get("conclusion") in FAILED:
                history.append(other)
        first = min((_parse(other.get("created_at")) for other in history if _parse(other.get("created_at"))),
                    default=None)
        last = max((_parse(other.get("created_at")) for other in history if _parse(other.get("created_at"))),
                   default=None)
        steps = "、".join(job.get("failed_steps") or [])
        items.append({
            "fingerprint": _fingerprint(source, job.get("name")),
            "source": source,
            # A red trunk is a stop-the-line event even when the CI section's streak is
            # unavailable (a dispatch is not counted in it), so it is critical here
            # rather than only when red_streak_main happens to be set.
            "severity": "critical",
            "kind": kind,
            "title": f"{'Nightly' if source == 'nightly' else '主干'} / {name} 失败",
            "detail": f"失败 step：{steps}" if steps else "没有可读的失败 step，打开运行查看日志。",
            "href": job.get("url") or run.get("url"),
            "count": max(1, len(history)),
            "first_seen": _iso(first),
            "last_seen": _iso(last),
            "action": {
                "infra": "先重跑该 job；复现再查 runner / 网络 / 配额",
                "flake": "先重跑确认；连续两晚复现再按回归处理",
                "model": "查模型网关配额与 soak/live 日志",
                "regression": "看失败 step 日志，定位首个失败断言",
                "unknown": "打开运行看失败 step",
            }.get(kind, "打开运行看失败 step"),
        })
    return items


def _labels(issue):
    return {label.get("name") if isinstance(label, dict) else label
            for label in issue.get("labels") or []}


def _symptom(body):
    match = re.search(r"^\*\*Symptom:\*\*\s*(.+)$", str(body or ""), re.MULTILINE)
    return match.group(1).strip() if match else ""


def _findings(issues):
    found, failure_issue = [], None
    for issue in issues:
        title = str(issue.get("title") or "")
        labels = _labels(issue)
        if FAILURE_TITLE.search(title):
            failure_issue = issue
            continue
        match = FINDING_TITLE.match(title)
        if not match:
            continue
        if "source/nightly" not in labels and not str(issue.get("body") or "").startswith("<!-- nightly-finding:"):
            continue
        severity, text = match.group(1).lower(), match.group(2).strip()
        marker = FINDING_MARKER.search(str(issue.get("body") or ""))
        # ``labels`` is a set: iterate it sorted so an issue with several type/*
        # labels keeps one kind across collections instead of following the hash seed.
        kind = next((TYPE_KINDS[name.split("/", 1)[1]] for name in sorted(labels)
                     if name.startswith("type/") and name.split("/", 1)[1] in TYPE_KINDS), "unknown")
        comments = int(issue.get("comments") or 0)
        found.append({
            "fingerprint": marker.group(1) if marker else f"issue-{issue.get('number')}",
            "source": "finding",
            "severity": severity,
            "kind": kind,
            "title": text,
            "detail": _symptom(issue.get("body")) or f"Nightly findings issue #{issue.get('number')}",
            "href": issue.get("url"),
            "issue": issue.get("number"),
            "count": 1 + comments,
            "first_seen": issue.get("created_at"),
            "last_seen": issue.get("updated_at"),
            "action": f"处理 issue #{issue.get('number')}" + ("（已再次出现）" if comments else ""),
        })
    return found, failure_issue


def _dedupe(items):
    merged = {}
    for item in items:
        key = item["fingerprint"]
        if key not in merged:
            merged[key] = item
            continue
        kept = merged[key]
        kept["count"] = max(kept.get("count") or 1, item.get("count") or 1)
        if SEVERITY_RANK.get(item.get("severity"), 9) < SEVERITY_RANK.get(kept.get("severity"), 9):
            kept["severity"] = item["severity"]
        if (item.get("last_seen") or "") > (kept.get("last_seen") or ""):
            kept["last_seen"] = item.get("last_seen")
            kept["href"] = item.get("href") or kept.get("href")
    return list(merged.values())


def _open_items(doc, name):
    section = ((doc.get("sections") or {}).get(name) or {}).get("data") or {}
    return list(section.get("items") or [])


def _ppma_releases(doc):
    """PPMA's published stable releases, newest first.

    A pre-release (``ppma-vX.Y.Z-rcN``) is a rehearsal, not the version the schedule
    is measured from: counting one as the last release would silence a stable release
    that is still owed and move the candidate watermark past it.
    """
    releases = [release for release in doc.get("releases") or []
                if str(release.get("tag") or "").startswith("ppma-v")
                and not release.get("prerelease") and not release.get("draft")]
    return sorted(releases, key=lambda release: release.get("published_at") or "", reverse=True)


def _version_parts(tag):
    match = re.fullmatch(r"ppma-v(\d+)\.(\d+)\.(\d+)", str(tag or ""))
    return tuple(int(part) for part in match.groups()) if match else None


def next_version(tags):
    versions = sorted(parts for tag in tags if (parts := _version_parts(tag)))
    return f"{versions[-1][0]}.{versions[-1][1] + 1}.0" if versions else "0.1.0"


def release_day(today, anchor=DEFAULT_ANCHOR, period_days=DEFAULT_PERIOD_DAYS):
    if today < anchor:
        return None
    return anchor + timedelta(days=period_days * ((today - anchor).days // period_days))


def _release_pr(prs):
    """The open release PR of the PPMA train, if there is one.

    The repository runs more than one release train and they share the branch and
    title shape, so a contracts PR would otherwise be shown as PPMA's, and a red
    check on it would block the wrong release. A PR naming a ``ppma-v`` version
    wins; a PR naming another train is never used, and the generic match is only a
    fallback for a PR that names no train at all.
    """
    generic = [item for item in prs
               if str(item.get("head") or "").startswith("release-pr/")
               or str(item.get("title") or "").startswith("chore(release):")]
    def named(item, train):
        return re.search(rf"{train}-v\d", f"{item.get('head') or ''} {item.get('title') or ''}", re.I)
    own = [item for item in generic if named(item, "ppma")]
    if own:
        return own[0]
    return next((item for item in generic if not named(item, "contracts")), None)


def release_state(doc, nightly, now, anchor=DEFAULT_ANCHOR, period_days=DEFAULT_PERIOD_DAYS,
                  branch="main"):
    releases = _ppma_releases(doc)
    last = releases[0] if releases else None
    last_at = _parse((last or {}).get("published_at"))
    today = now.astimezone(DISPLAY).date()
    period_days = max(1, period_days)
    due = release_day(today, anchor, period_days)
    owed = due is not None and (last_at is None or last_at.astimezone(DISPLAY).date() < due)
    # A proved Nightly only proves a candidate when it ran on the default branch and
    # after the last stable release; an older proved run adds nothing to that tag. The
    # run itself has to be green: a failed or cancelled night that still finished its
    # soak and live steps is not something a release can be cut from.
    candidate = next((run for run in nightly
                      if run.get("branch") in (None, "", branch)
                      and _outcome(run) == "success"
                      and proof(run)["proved"] is True
                      and (last_at is None or (_parse(run.get("created_at")) or datetime.min.replace(tzinfo=timezone.utc)) > last_at)),
                     None)
    prs = _open_items(doc, "prs")
    pr = _release_pr(prs)
    checks = ((pr or {}).get("ci") or {}).get("state")
    if pr and checks == "failure":
        status = "pr_failing"
    elif pr:
        status = "pr_open"
    elif owed and candidate:
        status = "ready"
    elif owed:
        status = "blocked"
    else:
        status = "not_due"
    blockers = []
    if owed and not candidate:
        blockers.append("没有通过 soak + live 的 Nightly 候选")
    if pr and checks == "failure":
        blockers.append(f"Release PR #{pr.get('number')} 的检查失败")
    if owed and candidate and not pr:
        blockers.append("等待 Release PPMA 打开 release PR（每日 09:00）")
    summaries = {
        "not_due": "本期没有到期；下一次按日程发版",
        "blocked": "发版已到期，但没有可用的 Nightly 候选",
        "ready": "候选已就绪，等 Release PPMA 打开 release PR",
        "pr_open": f"Release PR #{pr.get('number')} 待合并" if pr else "Release PR 待合并",
        "pr_failing": f"Release PR #{pr.get('number')} 的检查失败" if pr else "Release PR 检查失败",
    }
    return {
        "owed": owed,
        "status": status,
        "summary": summaries[status],
        "due": due.isoformat() if due else None,
        "next_due": (due + timedelta(days=period_days)).isoformat() if due else anchor.isoformat(),
        "last_tag": (last or {}).get("tag"),
        "last_published_at": (last or {}).get("published_at"),
        "last_url": (last or {}).get("url"),
        "next_version": next_version([release.get("tag") for release in releases]),
        "candidate": _run_brief(candidate),
        "pr": ({"number": pr.get("number"), "title": pr.get("title"), "url": pr.get("url"),
                "draft": pr.get("draft"), "checks": checks, "updated_at": pr.get("updated_at")}
               if pr else None),
        "blockers": blockers,
    }


def _main_runs(runs, rules, default_branch):
    from .ci_lanes import lane_of
    return [run for run in latest_attempts(runs or ())
            if lane_of(run, rules, default_branch) == "main"]


def _verdict(nightly, triage, release, main_trend, main_red_streak, now):
    critical = [item for item in triage if item.get("severity") == "critical"]
    high = [item for item in triage if item.get("severity") == "high"]
    level, reasons = "good", []
    if critical or nightly.get("outcome") == "failure" or nightly.get("missing") or main_red_streak:
        level = "critical"
    elif high or nightly.get("outcome") in ("running", "cancelled") or release.get("status") == "pr_failing":
        level = "warn"
    if nightly.get("outcome") == "failure":
        names = "、".join(job.get("name") for job in (nightly.get("latest") or {}).get("failed_jobs") or []) or "job 明细未采集"
        reasons.append({"severity": "critical", "text": f"Nightly 失败：{names}",
                        "href": (nightly.get("latest") or {}).get("url") or "#ci"})
    elif nightly.get("missing"):
        reasons.append({"severity": "critical", "text": "最近一期 Nightly 没有按时运行",
                        "href": "#ci"})
    elif nightly.get("outcome") == "running":
        reasons.append({"severity": "warn", "text": "Nightly 正在运行，结果还没出来", "href": "#ci"})
    elif nightly.get("outcome") == "cancelled":
        reasons.append({"severity": "warn", "text": "最近一次 Nightly 被取消，没有结果", "href": "#ci"})
    if main_red_streak:
        reasons.append({"severity": "critical", "text": f"主干 CI 连续失败 {main_red_streak} 次",
                        "href": "#ci"})
    for item in critical[:2]:
        if item.get("source") != "nightly" or item.get("title") not in {reason["text"] for reason in reasons}:
            reasons.append({"severity": "critical", "text": item["title"], "href": item.get("href") or "#ci"})
    if not reasons and high:
        reasons.append({"severity": "warn", "text": high[0]["title"], "href": high[0].get("href") or "#ci"})
    if not nightly.get("missing") and nightly.get("outcome") == "success":
        evidence = nightly.get("proof") or {}
        if evidence.get("proved") is False:
            level = "warn" if level == "good" else level
            reasons.append({"severity": "warn", "text": "Nightly 通过，但 soak/live 没有运行，不能作为发版候选",
                            "href": (nightly.get("latest") or {}).get("url") or "#ci"})
        elif evidence.get("proved") is None:
            level = "warn" if level == "good" else level
            reasons.append({"severity": "warn", "text": "Nightly 通过，但 job 明细未采集，无法确认 soak/live",
                            "href": (nightly.get("latest") or {}).get("url") or "#ci"})
    if release.get("status") == "pr_failing":
        level = "critical" if release.get("owed") else level
        reasons.append({"severity": "critical", "text": release.get("summary"), "href": (release.get("pr") or {}).get("url") or "#"})
    elif release.get("status") == "blocked":
        # A due release with no proved candidate is a hard stop, not a hint.
        level = "critical"
        reasons.append({"severity": "critical", "text": release.get("summary"), "href": "#"})
    # One line per problem. A release blocker is both a critical row and its own
    # reason, and a row title can repeat a reason already listed, so dedupe by text
    # before counting: the headline number is distinct problems, not messages.
    unique, seen = [], set()
    for reason in reasons:
        if reason["text"] in seen:
            continue
        seen.add(reason["text"])
        unique.append(reason)
    reasons = unique
    blockers = len({reason["text"] for reason in reasons if reason.get("severity") == "critical"}
                   | {item["title"] for item in critical})
    headline = {
        "critical": f"今天先处理 {max(1, blockers)} 个阻塞项",
        "warn": "Nightly 通过，但有事项需要确认" if nightly.get("outcome") == "success" else "Nightly 还没有结论",
        "good": "Nightly 全绿，今天没有阻塞项",
    }[level]
    if release.get("status") == "ready":
        headline += " · 发版候选已就绪"
    elif release.get("status") == "pr_open":
        headline += " · Release PR 待合并"
    elif release.get("status") == "not_due" and release.get("next_due"):
        headline += f" · 下一次按日程 {release['next_due']}"
    elif release.get("status") == "blocked":
        headline += " · 发版被候选阻塞"
    return {"level": level, "headline": headline, "reasons": reasons[:4]}


def _findings_trend(items, now):
    """Severity counts over the findings triage also shows.

    A title alone does not make an issue a Nightly finding — ``_findings`` also wants
    the source label or the marker — so this reads the accepted rows instead of the
    raw issue list, or the KPI would count issues the action list rejects.
    """
    counts = Counter()
    ages = []
    for item in items:
        counts[item.get("severity") or "medium"] += 1
        created = _parse(item.get("first_seen"))
        if created:
            ages.append((now - created).days)
    return {"open": len(items), **{name: counts[name] for name in ("critical", "high", "medium", "low")},
            "oldest_age_days": max(ages) if ages else None}


def build_morning(doc, *, now, rules=None, default_branch="main", anchor=DEFAULT_ANCHOR,
                  period_days=DEFAULT_PERIOD_DAYS):
    """Project one snapshot into the morning brief. Never raises for missing data."""
    runs = (doc.get("quality") or {}).get("runs") or []
    nightly = [run for run in nightly_runs(runs, rules)
               if run.get("branch") in (None, "", default_branch)]
    summary = nightly_summary(nightly, now)
    issues = _open_items(doc, "issues")
    findings, failure_issue = _findings(issues)
    older = nightly[1:]
    triage = []
    if nightly:
        triage.extend(_failed_job_items(nightly[0], older, "nightly"))
        if _outcome(nightly[0]) == "failure" and not _jobs(nightly[0]):
            triage.append({
                "fingerprint": f"nightly-run-{nightly[0].get('id')}",
                "source": "nightly",
                "severity": "critical",
                "kind": "unknown",
                "title": "Nightly 失败，job 明细未采集",
                "detail": "打开运行查看失败 job；下一轮采集会补上明细。",
                "href": nightly[0].get("url"),
                "count": 1,
                "first_seen": nightly[0].get("created_at"),
                "last_seen": nightly[0].get("created_at"),
                "action": "打开运行看失败 job",
            })
        # A green job whose optional step failed is not a failure, but it is also not
        # nothing: keep it visible as a low-severity row instead of a red verdict.
        for job in optional_step_jobs(nightly[0]):
            steps = "、".join(job.get("failed_steps") or [])
            triage.append({
                "fingerprint": _fingerprint("nightly-optional", job.get("name")),
                "source": "nightly",
                "severity": "low",
                "kind": "flake",
                "title": f"Nightly / {job.get('name') or 'job'} 的可选 step 失败",
                "detail": f"job 结论为 {job.get('conclusion') or 'success'}，失败 step：{steps or '未知'}；"
                          "不阻塞本期，连续出现再看。",
                "href": job.get("url") or nightly[0].get("url"),
                "count": 1,
                "first_seen": nightly[0].get("created_at"),
                "last_seen": nightly[0].get("created_at"),
                "action": "确认该 step 是否 continue-on-error；连续两晚复现再按回归处理",
            })
    if summary.get("missing"):
        triage.append({
            "fingerprint": "nightly-missing",
            "source": "nightly",
            "severity": "critical",
            "kind": "infra",
            "title": "这一期 Nightly 没有按时运行",
            "detail": f"计划时间 {summary.get('last_expected') or '02:00'}，窗口内没有更晚的运行。",
            "href": "#ci",
            "count": 1,
            "first_seen": summary.get("last_expected"),
            "last_seen": summary.get("last_expected"),
            "action": "检查 Nightly 的 schedule 与仓库 Actions 状态",
        })
    if nightly and _outcome(nightly[0]) == "success":
        evidence = proof(nightly[0])
        if evidence["proved"] is False:
            triage.append({
                "fingerprint": "nightly-soak-off",
                "source": "nightly",
                "severity": "high",
                "kind": "config",
                "title": "Nightly 通过，但 soak/live 没有真正运行",
                "detail": "job 成功不代表跑过；以 proof step 的结论为准。",
                "href": nightly[0].get("url"),
                "count": 1,
                "first_seen": nightly[0].get("created_at"),
                "last_seen": nightly[0].get("created_at"),
                "action": "确认 SOAK_NIGHTLY / FINDINGS_NIGHTLY 开关；本期不能作为发版候选",
            })
        elif evidence["proved"] is None:
            triage.append({
                "fingerprint": "nightly-proof-unknown",
                "source": "nightly",
                "severity": "medium",
                "kind": "unknown",
                "title": "Nightly 通过，但没有采集到 soak/live 的 proof step",
                "detail": "下一轮采集会补上 job 明细；在此之前不能确认可发版。",
                "href": nightly[0].get("url"),
                "count": 1,
                "first_seen": nightly[0].get("created_at"),
                "last_seen": nightly[0].get("created_at"),
                "action": "确认采集到的 run 带 job steps",
            })
    triage.extend(findings)
    if failure_issue and not any(item.get("source") == "nightly" for item in triage):
        triage.append({
            "fingerprint": "nightly-failure-issue",
            "source": "issue",
            "severity": "critical",
            "kind": "unknown",
            "title": str(failure_issue.get("title") or "Nightly failed"),
            "detail": "Nightly 报告 issue，包含各 job 摘要。",
            "href": failure_issue.get("url"),
            "issue": failure_issue.get("number"),
            "count": 1,
            "first_seen": failure_issue.get("created_at"),
            "last_seen": failure_issue.get("updated_at"),
            "action": f"看 report issue #{failure_issue.get('number')}",
        })
    main = _main_runs(runs, rules, default_branch)
    ci_section = (doc.get("sections") or {}).get("ci") or {}
    ci = ci_section.get("data") or {}
    main_red_streak = ci.get("red_streak_main") or 0
    decided_at = next((index for index, run in enumerate(main)
                       if _outcome(run) in ("success", "failure")), None)
    decided = main[decided_at] if decided_at is not None else None
    if decided and _outcome(decided) == "failure":
        # ``decided`` is the newest *decided* run, not necessarily main[0]: a running or
        # cancelled run above it must not make the failure its own "previous" run.
        triage.extend(_failed_job_items(decided, main[decided_at + 1:], "main"))
        if not any(item.get("source") == "main" for item in triage):
            # The run's jobs were not collected (a newer running run took the lane's
            # detail slot, or the jobs API failed). A red trunk is still a red trunk:
            # say so without waiting for red_streak_main, which does not count every
            # trigger and is 0 when the CI section could not be read.
            triage.append({
                "fingerprint": f"main-failed-{decided.get('id')}",
                "source": "main",
                "severity": "critical",
                "kind": "unknown",
                "title": f"主干 {decided.get('sha', '')[:7] or ''} 运行失败，job 明细未采集".strip(),
                "detail": "打开运行查看失败 job；下一轮采集会补上明细。",
                "href": decided.get("url"),
                "count": 1,
                "first_seen": decided.get("created_at"),
                "last_seen": decided.get("created_at"),
                "action": "打开最近一次主干运行看失败 job",
            })
    if main_red_streak and not any(item.get("source") == "main" for item in triage):
        triage.append({
            "fingerprint": "main-red-streak",
            "source": "main",
            "severity": "critical",
            "kind": "unknown",
            "title": f"主干 CI 连续失败 {main_red_streak} 次",
            "detail": "最近一次主干运行的 job 明细未采集。",
            "href": (decided or {}).get("url") or "#ci",
            "count": main_red_streak,
            "first_seen": (decided or {}).get("created_at"),
            "last_seen": (decided or {}).get("created_at"),
            "action": "打开最近一次主干运行",
        })
    release = release_state(doc, nightly, now, anchor, period_days, default_branch)
    # A release that is owed and cannot be cut is a blocker in the action list too: the
    # verdict upgrades to critical for it, so leaving it out of triage would print a
    # critical headline above an empty "今天要做".
    if release.get("owed") and release.get("status") in ("blocked", "pr_failing"):
        triage.append({
            "fingerprint": f"release-{release['status']}",
            "source": "release",
            "severity": "critical",
            "kind": "config" if release["status"] == "blocked" else "infra",
            "title": release.get("summary") or "发版被阻塞",
            "detail": "、".join(release.get("blockers") or []) or "打开 Release 看板查看阻塞原因。",
            "href": (release.get("pr") or {}).get("url") or "#release",
            "count": 1,
            "first_seen": None,
            "last_seen": now.isoformat(),
            "action": ("找到通过 soak + live 的 Nightly 候选后再发版"
                       if release["status"] == "blocked" else "修好 Release PR 的检查"),
        })
    triage = sorted(_dedupe(triage), key=lambda item: (SEVERITY_RANK.get(item.get("severity"), 9),
                                                       -(_parse(item.get("last_seen")) or datetime.min.replace(tzinfo=timezone.utc)).timestamp()))
    main_trend = trend(main, now)
    verdict = _verdict(summary, triage, release, main_trend, main_red_streak, now)
    notes = list(summary.get("notes") or [])
    for name, label in (("ci", "CI"), ("issues", "Issue"), ("prs", "PR")):
        if ((doc.get("sections") or {}).get(name) or {}).get("status") == "error":
            notes.append(f"{label} 区块暂不可读，晨报里的相应判断可能不完整。")
    return {
        "generated_at": now.isoformat(),
        "window_days": 30,
        "verdict": verdict,
        "nightly": summary,
        "release": release,
        "triage": triage,
        "trends": {"nightly": trend(nightly, now), "main": main_trend,
                   # After the dedupe: two issues sharing a marker are one row in the
                   # action list, so they must be one finding in the KPI too.
                   "findings": _findings_trend([item for item in triage
                                                if item.get("source") == "finding"], now)},
        "notes": notes,
    }
