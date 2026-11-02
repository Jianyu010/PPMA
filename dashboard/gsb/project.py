"""Build a public, read-only project management snapshot from GitHub evidence."""
# Modified by PPMA (#1468): see dashboard/NOTICE and UPSTREAM.md for the change.
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
import json
import re
import zipfile
from urllib.parse import quote

from . import daily_history, history_sync
from .collection_health import collection_quality
from .ci_lanes import DISPLAY_ZONE, WINDOW_DAYS, build_lanes, lane_of, parse
from .ci_gates import parse_artifact as parse_gate_artifact, summary as gate_summary
from .morning import PROOF_STEPS, build_morning, nightly_runs
from .perf import collect as collect_perf
from .review_rounds import collect as collect_review_rounds
from .tagged import TaggedStore
from .collectors import Context, collect_issues, collect_prs, stable_release
from .config import Config
from .github import GitHubError
from .reports import artifact_layer, parse_report_zip
from .run_window import collect as collect_run_window
from .ci_pytest import CI_NAME, TEST_STEP
from .ppma_e2e import GUI_PROOF_STEPS

REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
# How many runs get jobs and artifacts read. Nightly is picked first.
DETAILED_RUNS = 16


def channel(run, rules):
    for kind in ("release", "daily"):
        if any(re.search(pattern, run.get("name", ""), re.I) for pattern in rules.get(kind, [])):
            return kind
    if run.get("event") == "release" or re.search(r"release|version|版本|发布", run.get("name", ""), re.I):
        return "release"
    if run.get("event") == "schedule" or re.search(r"nightly|daily|每日|夜间", run.get("name", ""), re.I):
        return "daily"
    return "gate"


COVERAGE_SUMMARY = re.compile(r"(node|python)-coverage-summary-")
GATE_REPORT = re.compile(r"ci-gates-reports", re.I)
REPORT_NAME = re.compile(r"results|junit|playwright|test.report|dashboard", re.I)
RAW_COVERAGE = re.compile(r"coverage|lcov|codecov", re.I)


def slim_run(run, rules):
    return {"id": run["id"], "name": run.get("name"), "workflow_id": run.get("workflow_id"),
            "channel": channel(run, rules), "event": run.get("event"), "status": run.get("status"),
            "conclusion": run.get("conclusion"), "branch": run.get("head_branch"), "sha": run.get("head_sha"),
            "attempt": run.get("run_attempt", 1), "created_at": run.get("created_at"),
            "started_at": run.get("run_started_at"), "updated_at": run.get("updated_at"), "url": run.get("html_url"),
            "pull_requests": [p["number"] for p in run.get("pull_requests", [])],
            # Fork PR runs carry no pull_requests; the head repository lets the
            # CI lanes match them to the right PR.
            "head_repo": (run.get("head_repository") or {}).get("full_name"),
            # The branch a same-repository PR run targets; fork PRs are matched later.
            "base_branch": ((run.get("pull_requests") or [{}])[0].get("base") or {}).get("ref"), "tests": [], "jobs": [],
            "reports_status": "not_inspected"}


def run_details(gh, cfg, run, *, cache=None, parser_version=None):
    base = f"/repos/{cfg.repo}/actions/runs/{run['id']}"
    try:
        jobs = gh.paginate(base + f"/attempts/{run['attempt']}/jobs", key="jobs", max_pages=2)
        run["jobs"] = [{"name": j.get("name"), "status": j.get("status"), "conclusion": j.get("conclusion"),
                        "url": j.get("html_url"), "failed_steps": [s["name"] for s in j.get("steps", []) if s.get("conclusion") == "failure"],
                        "started_at": j.get("started_at"), "completed_at": j.get("completed_at"),
                        # The nightly proof is a *step* conclusion, not a job conclusion: the soak
                        # and live jobs still succeed when the owner has turned the night off.
                        # Only the proof and failed steps are kept; the snapshot stays small.
                        "steps": [{"name": s.get("name"), "conclusion": s.get("conclusion")}
                                  for s in j.get("steps", [])
                                  if s.get("name") in PROOF_STEPS or s.get("name") in GUI_PROOF_STEPS
                                  or s.get("name") == TEST_STEP
                                  or s.get("conclusion") == "failure"][:60]}
                       for j in jobs]
        run["jobs_status"] = "available"
    except GitHubError:
        run["jobs_status"] = "unavailable"
    try:
        artifacts = gh.paginate(base + "/artifacts", key="artifacts", max_pages=3)
    except GitHubError:
        run["reports_status"] = "unavailable"
        return run
    run["reports_status"] = "missing"
    # PPMA's Nightly uploads run/attempt-named evidence, not the upstream
    # template's e2e-results archive. Keep bounded metadata even when its ZIP
    # contains no generic test-report format: the E2E tab links to real proof.
    run["artifacts"] = [{"id": a["id"], "name": a["name"],
                         "size": a.get("size_in_bytes"), "expired": a.get("expired"),
                         "created_at": a.get("created_at"),
                         "url": (run.get("url") or f"https://github.com/{cfg.repo}/actions/runs/{run['id']}")
                         + f"/artifacts/{a['id']}"}
                        for a in artifacts
                        if re.match(r"^(?:(?:soak|live|live-app-e2e|missions)-\d+-\d+(?:-|$)|gui-report-[a-f0-9]{40}-\d+-\d+$)", a.get("name") or "")
                        and (a.get("workflow_run") or {}).get("id", run["id"]) == run["id"]
                        and (a.get("workflow_run") or {}).get("head_sha", run.get("sha")) == run.get("sha")
                        and (run.get("attempt", 1) <= 1 or
                             (a.get("created_at") or "") >= (run.get("started_at") or "") or
                             # GitHub's re-run-failed-jobs preserves successful GUI/app jobs
                             # and their earlier exact-run proof artifacts (#1293).
                             re.fullmatch(r"(?:live-app-e2e-\d+-\d+|gui-report-[a-f0-9]{40}-\d+-\d+)",
                                          a.get("name") or ""))][:40]
    cached = {str(t["artifact_id"]): t for t in (cache or {}).get("tests", [])}
    # Artifacts already read that held no test counts; the same artifact is not downloaded again.
    inspected = dict((cache or {}).get("inspected") or {})
    run["tests"] = []
    # A run that publishes coverage summaries needs none of its raw coverage data.
    summarized = any(COVERAGE_SUMMARY.match(artifact["name"]) for artifact in artifacts)
    for artifact in artifacts:
        name = artifact["name"]
        if GATE_REPORT.search(name):
            if artifact.get("expired") or artifact.get("size_in_bytes", 0) > cfg.artifact_max_bytes:
                continue
            try:
                parsed = parse_gate_artifact(gh.download_artifact(cfg.repo, artifact["id"], max_bytes=cfg.artifact_max_bytes))
                if parsed:
                    run["gates"] = parsed
            except (GitHubError, ValueError):
                pass
            continue
        if not (REPORT_NAME.search(name) or RAW_COVERAGE.search(name)):
            continue
        # Coverage summaries hold no test reports; the coverage view reads them once through its store.
        if COVERAGE_SUMMARY.match(name) or (summarized and not REPORT_NAME.search(name)):
            continue
        if run.get("next_started_at") and artifact.get("created_at", "") >= run["next_started_at"]:
            continue
        association = artifact.get("workflow_run") or {}
        if association.get("head_sha") and association["head_sha"] != run["sha"]:
            continue
        # Artifacts survive reruns. Never attribute an earlier attempt to this one.
        if run["attempt"] > 1 and artifact.get("created_at", "") < (run.get("started_at") or ""):
            continue
        previous = cached.get(str(artifact["id"]))
        identity = [run["id"], run["attempt"], artifact["id"], artifact.get("digest"), artifact.get("updated_at"), parser_version]
        if previous and previous.get("counts") is not None and (previous.get("cache_key") == identity or artifact.get("expired")):
            run["tests"].append({**previous, "expired": bool(artifact.get("expired"))})
            continue
        if inspected.get(str(artifact["id"])) == identity:
            if previous:
                run["tests"].append(previous)
            continue
        entry = {"cache_key": identity, "name": name, "layer": artifact_layer(name), "artifact_id": artifact["id"],
                  "created_at": artifact.get("created_at"), "url": run["url"] + f"/artifacts/{artifact['id']}",
                  "expired": bool(artifact.get("expired")),
                 "status": "expired" if artifact.get("expired") else "unavailable", "counts": None, "cases": []}
        if not artifact.get("expired"):
            try:
                if artifact.get("size_in_bytes", 0) > cfg.artifact_max_bytes:
                    raise ValueError("artifact over budget")
                parsed = parse_report_zip(gh.download_artifact(cfg.repo, artifact["id"], max_bytes=cfg.artifact_max_bytes))
                if parsed:
                    # Frozen test catalogs are large; callers move them out of the run record.
                    run.setdefault("tagged", []).extend(parsed.get("tagged") or [])
                    if parsed.get("coverage"):
                        # A new parser version reads the artifact again; replace, never duplicate.
                        run["coverage"] = [c for c in run.get("coverage", []) if c.get("artifact") != name]
                    for coverage in parsed.get("coverage", []):
                        run.setdefault("coverage", []).append({**coverage, "artifact": name, "run_id": run["id"], "sha": run["sha"], "attempt": run["attempt"], "url": run["url"]})
                    if parsed.get("scores"):
                        entry["scores"] = parsed["scores"]
                    if parsed.get("tests") is None:
                        if parsed.get("scores"):
                            entry.update(status="available", format="scores")
                            run["tests"].append(entry)
                        inspected[str(artifact["id"])] = identity
                        continue
                    entry.update(status="available", counts={k: parsed[k] for k in ("tests", "passed", "failed", "skipped", "flaky")},
                                 cases=parsed["cases"], format=parsed["format"])
                    for key in ("commands", "packages"):
                        if key in parsed:
                            entry[key] = parsed[key]
                else:
                    entry["status"] = "no_counts"
                    inspected[str(artifact["id"])] = identity
            except (ValueError, zipfile.BadZipFile) as error:
                # Over budget or malformed: the same artifact fails the same way, so it is not read again.
                entry.update(status="unreadable", error=type(error).__name__)
                inspected[str(artifact["id"])] = identity
            except (GitHubError, OSError, RuntimeError) as error:
                entry["error"] = getattr(error, "kind", type(error).__name__)
        run["tests"].append(entry)
    # Deleting/expiring an artifact must not erase previously observed counts.
    for key, previous in cached.items():
        if previous.get("counts") is not None and not any(str(t["artifact_id"]) == key for t in run["tests"]):
            run["tests"].append({**previous, "expired": True})
    if inspected:
        run["inspected"] = inspected
    if run["tests"]:
        run["reports_status"] = "available" if all(t["counts"] is not None for t in run["tests"]) else "partial"
    return run


def collect_releases(gh, repo, runs=()):
    """The newest releases (one page), plus the newest stable one when that page holds none.

    A nightly publishes a prerelease every night (#1896), so a fortnight of them pushes the
    newest stable release out of the window; ``gsb.morning`` would then read "no stable release
    yet" and owe one every night. One more read keeps the newest stable in the window.
    """
    def entry(release):
        tag = release["tag_name"]
        try:
            sha = gh.get(f"/repos/{repo}/commits/{quote(tag, safe='')}")["sha"]
        except GitHubError:
            sha = None
        matched = [r for r in runs if sha and r["sha"] == sha and r["channel"] == "release"]
        return {"tag": tag, "name": release.get("name") or tag, "prerelease": release.get("prerelease"),
                "published_at": release.get("published_at"), "url": release["html_url"], "sha": sha,
                "validation_run_ids": [r["id"] for r in matched]}

    found = [entry(release) for release in gh.get(f"/repos/{repo}/releases", {"per_page": 15})
             if not release.get("draft")]
    if any(stable_release(r["tag"], r["prerelease"]) for r in found):
        return found
    try:
        stable = next((release for release in gh.get(f"/repos/{repo}/releases", {"per_page": 100})
                       if not release.get("draft")
                       and stable_release(release.get("tag_name"), release.get("prerelease"))), None)
    except GitHubError:
        return found
    return found + ([entry(stable)] if stable is not None else [])


def select_detailed_runs(runs, rules, default_branch, limit=DETAILED_RUNS):
    """Pick the runs whose jobs and artifacts are worth reading.

    The newest runs are all PR-gate fan-out. Detail is spent first on the
    Nightly (the morning decision), the latest run of every lane, and the
    latest Nightly with soak/live proof, then on the newest distinct
    workflow/lane. Without this order a busy repository never inspects the
    nightly at all.
    """
    latest = {}
    for run in runs:
        if run.get("id") is None:
            continue
        previous = latest.get(run["id"])
        if previous is None or (run.get("attempt") or 1) >= (previous.get("attempt") or 1):
            latest[run["id"]] = run
    runs = sorted(latest.values(), key=lambda run: run.get("created_at") or "", reverse=True)
    picked, seen = [], set()

    def add(run):
        if run and run.get("id") not in seen:
            seen.add(run.get("id"))
            picked.append(run)

    # The card reads the default-branch Nightly (a manual run on a feature branch is not
    # "last night"), so the budget goes there first rather than to whichever branch
    # happened to dispatch a Nightly in the newest runs.
    nightly = nightly_runs(runs, rules)
    on_default = [run for run in nightly if run.get("branch") in (None, "", default_branch)]
    nightly = on_default or nightly
    for run in nightly[:4]:
        add(run)
    for run in nightly:
        if run.get("conclusion") == "success":
            add(run)
            break
    for run in nightly:
        if run.get("conclusion") in ("failure", "timed_out", "startup_failure"):
            add(run)
            break
    # Case counts must use the exact latest CI attempt in each scope, even on a
    # busy PR day where several workflows would otherwise exhaust the budget.
    for event in ("push", "pull_request"):
        add(next((run for run in runs if run.get("name") == CI_NAME and run.get("event") == event
                  and (event != "push" or run.get("branch") == default_branch)), None))
    lanes = set()
    for run in runs:
        lane = lane_of(run, rules, default_branch)
        if lane and lane not in lanes:
            lanes.add(lane)
            add(run)
    workflows = set()
    for run in runs:
        key = (run.get("workflow_id"), lane_of(run, rules, default_branch) or run.get("channel"))
        if key not in workflows:
            workflows.add(key)
            add(run)
        if len(picked) >= limit:
            break
    return picked[:limit]


def build_project(gh, repo, settings=None, *, history=None):
    if not REPO_RE.fullmatch(repo):
        raise ValueError("expected owner/repository")
    settings = settings or {}
    meta = gh.get(f"/repos/{repo}")
    cfg = Config.from_env(repo=repo, review_sla_days=int(settings.get("review_sla_days", 3)),
                          stale_days=int(settings.get("stale_days", 30)))
    if (meta.get("private") or meta.get("visibility", "public") != "public") and not cfg.allow_private:
        raise ValueError("public dashboard export only accepts public source repositories")
    now = datetime.now(timezone.utc)
    today = now.astimezone(DISPLAY_ZONE).date()
    # The calendar never starts before the repository existed: an empty cell then means
    # "nothing ran", not "nothing existed".
    created = parse(meta.get("created_at"))
    window_days = min(WINDOW_DAYS, (today - created.astimezone(DISPLAY_ZONE).date()).days + 1) if created else WINDOW_DAYS
    window_days = max(1, window_days)
    context = Context(gh, cfg, now, meta)
    doc = {"schema_version": 1, "generated_at": now.isoformat(), "repository": {
        "name": repo, "url": meta["html_url"], "description": meta.get("description"),
        "default_branch": meta["default_branch"], "stars": meta.get("stargazers_count", 0)},
        "issues": None, "prs": None, "quality": {"runs": [], "workflows": [], "required_checks": None},
        "releases": [], "notices": [], "limits": {"open_issues": 500, "open_prs": 200, "runs": 100, "detailed_runs": DETAILED_RUNS}}
    # Reuse the existing metadata collectors. No private ops, traffic, auth or security data is exported.
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = {"issues": pool.submit(collect_issues, context), "prs": pool.submit(collect_prs, context)}
        for section, future in pending.items():
            try:
                value = future.result()
                notes = value.pop("notes", [])
                doc[section] = value
                if notes:
                    doc["notices"].append({"section": section, "message": "部分补充信息不可读取，请以 GitHub 原页面为准。"})
            except GitHubError:
                doc["notices"].append({"section": section, "message": "GitHub 数据读取失败；未将缺失数据计为零。"})
    rules = settings.get("workflows", {})
    # The CI aggregate classifies runs into the same lanes as the calendar.
    context.rules = rules
    tagged = TaggedStore()
    raw_runs, coverage = {}, {}
    try:
        # Every displayed lane's own trigger is paged back over the calendar window; the
        # repository's newest runs stay in the list so the PR lane and live activity match.
        raw_runs, coverage = collect_run_window(gh, repo, now,
                                                patterns=[pattern for values in rules.values() for pattern in values])
        runs = sorted([slim_run(r, rules) for r in raw_runs.values()], key=lambda r: r.get("created_at") or "", reverse=True)
        workflows = gh.get(f"/repos/{repo}/actions/workflows").get("workflows", [])
        doc["quality"]["workflows"] = [{k: w.get(k) for k in ("id", "name", "path", "state", "html_url")} for w in workflows]
        # Inspect latest per lane/workflow first, then fill remaining slots with recent runs.
        selected = select_detailed_runs(runs, rules, meta["default_branch"])
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(lambda r: run_details(gh, cfg, r), selected))
        for run in runs:
            tagged.observe(run, run.pop("tagged", None) or [], meta["default_branch"])
        doc["quality"]["runs"] = runs
        doc["quality"]["status"] = "available"
    except GitHubError:
        doc["quality"]["status"] = "unavailable"
        doc["notices"].append({"section": "quality", "message": "Actions 数据不可读取，构建与测试结果未知。"})
    # The daily store carries the days this collection did not re-read; the walk stops at
    # what it already holds, so a collection only pays for the days since the last one.
    history_store, history_note, history_summary = None, None, None
    if history:
        try:
            history_store = daily_history.load(history)
            summary = history_sync.sync(gh, repo, history_store, rules=rules,
                                        default_branch=meta["default_branch"], now=now,
                                        run_pages=int(settings.get("history_run_pages", 600)))
            daily_history.save(history, history_store)
            history_summary = summary
            notes = []
            if summary["runs_stop"] not in ("end", "done"):
                # The stored days are still drawn; the note says where the history ends.
                notes.append(f"历史采集停在 {summary['runs_stop']}"
                             f"{'（已存到 ' + summary['through'] + '）' if summary['through'] else ''}；"
                             "可在 board-config 调大 history_run_pages，或运行 make dashboard-backfill 往回补。")
            # The item lists feed the Issue / PR trend cards: a short one is a gap in those
            # cards, not a finished history, so say it instead of letting the cards lie.
            if summary["prs_stop"] not in ("end", "done") or summary["issues_stop"] not in ("end", "done"):
                notes.append("PR / Issue 列表没有读完"
                             f"（PR {summary['prs_stop']}、Issue {summary['issues_stop']}），"
                             "趋势卡可能缺项，再采集一次会补上。")
            history_note = "".join(notes) or None
        except (OSError, ValueError) as error:
            history_store = None
            history_note = f"本地历史不可读写（{type(error).__name__}），看板只显示这次采集的窗口。"
    try:
        branch = quote(meta["default_branch"], safe="")
        branch_meta = gh.get(f"/repos/{repo}/branches/{branch}")
        doc["quality"]["branch_protected"] = branch_meta.get("protected")
        if branch_meta.get("protected"):
            protection = gh.get(f"/repos/{repo}/branches/{branch}/protection")
            checks = protection.get("required_status_checks") or {}
            doc["quality"]["required_checks"] = list(dict.fromkeys(checks.get("contexts", []) + [c["context"] for c in checks.get("checks", [])]))
    except GitHubError:
        pass
    try:
        doc["releases"].extend(collect_releases(gh, repo, doc["quality"]["runs"]))
    except GitHubError:
        doc["notices"].append({"section": "releases", "message": "版本列表读取失败。"})
    # Never accidentally include the collector credential in public output.
    from .public_sections import extend_project
    # The CI section reads the same merged window instead of paging the newest runs again.
    context.lane_runs = list(raw_runs.values()) or None
    extend_project(doc, context)
    ci = doc["sections"]["ci"].get("data")
    if ci is not None:
        runs = doc["quality"]["runs"]
        # Each lane knows how far its own trigger was read; a lane that reached the
        # window start flags nothing, one that stopped early hatches the days it lacks.
        # The page cancels that hatch for the days the store already covers, so a refused
        # lane still marks the days after the stored frontier that nobody read.
        ci["lanes"] = build_lanes(runs, default_branch=meta["default_branch"], now=now, rules=rules, days=window_days,
                                  prs=[pr for key in ("items", "recent_merged", "recent_closed_unmerged") for pr in (doc["prs"] or {}).get(key, [])],
                                  collected_since=coverage,
                                  history=history_store["runs"] if history_store else None)
        ci["gates"] = gate_summary(runs)
        if history_store is not None:
            ci["history"] = daily_history.totals(history_store)
    if history_note:
        doc["notices"].append({"section": "ci", "message": history_note})
    if history_store is not None:
        # The trend cards read the same per-day counts the template's incremental path builds.
        for kind in ("issues", "prs"):
            data = (doc["sections"].get(kind) or {}).get("data")
            if isinstance(data, dict):
                data["trend"] = daily_history.trend(history_store, kind, today.isoformat())
    try:
        try:
            anchor = date.fromisoformat(str(settings.get("release_anchor") or "2026-10-23"))
        except ValueError:
            anchor = date(2026, 10, 23)
        try:
            period_days = max(1, int(settings.get("release_period_days", 14)))
        except (TypeError, ValueError):
            period_days = 14
        morning = build_morning(doc, now=now, rules=rules, default_branch=meta["default_branch"],
                                anchor=anchor, period_days=period_days)
        doc["sections"]["morning"] = {"status": "ok", "data": morning, "notes": [], "error": None}
    except Exception as error:  # noqa: BLE001 - the brief must never break the export
        doc["sections"]["morning"] = {"status": "error", "data": None, "notes": [],
                                      "error": {"kind": "internal", "message": f"morning brief: {type(error).__name__}"}}
    try:
        # The nightly performance watchdog (#1553) leaves its assessment in the soak
        # artifact; reading it back is an extra, and a failure here says "unknown"
        # rather than breaking the export.
        perf = collect_perf(gh, cfg, doc["quality"]["runs"], rules, meta["default_branch"], now, issues=doc["issues"])
        doc["sections"]["perf"] = {"status": "ok", "data": perf, "notes": [], "error": None}
    except Exception as error:  # noqa: BLE001 - the perf panel must never break the export
        doc["sections"]["perf"] = {"status": "error", "data": None, "notes": [],
                                   "error": {"kind": "internal", "message": f"nightly perf: {type(error).__name__}"}}
    try:
        # How many OpenCode rounds a merged PR costs: one GraphQL search, so the panel
        # cannot starve the run window it sits next to.
        rounds = collect_review_rounds(gh, cfg, now)
        doc["sections"]["review_rounds"] = {"status": "ok", "data": rounds, "notes": [], "error": None}
    except Exception as error:  # noqa: BLE001 - the round panel must never break the export
        doc["sections"]["review_rounds"] = {"status": "error", "data": None, "notes": [],
                                            "error": {"kind": "internal", "message": f"review rounds: {type(error).__name__}"}}
    try:
        # The vocabulary only fills defaults; an unreadable copy must not hide Actions data.
        tagged.refresh_schema(gh.get_text_file, repo)
    except GitHubError:
        pass
    tests = doc["sections"]["tests"].get("data")
    if isinstance(tests, dict):
        tests["tagged"] = tagged.view(meta["default_branch"])
        if repo.lower() == "jianyu010/ppma":
            # PPMA does not produce the vendored ScienceDiscovery E2E artifacts.
            # Project its actual trusted-main Nightly jobs/artifact links instead.
            from .ppma_e2e import build as build_ppma_e2e, read_real_app_report, read_gui_report
            nights = [run for run in nightly_runs(doc["quality"]["runs"], rules)
                      if run.get("branch") == meta["default_branch"]]
            from .ci_pytest import summarize as summarize_ci_pytest
            tests["ppma_ci_pytest"] = summarize_ci_pytest(doc["quality"]["runs"],
                                                        meta["default_branch"],
                                                        nightly=nights[0] if nights else None)
            app_report = None
            if nights:
                try:
                    app_report = read_real_app_report(gh, cfg, nights[0])
                except (GitHubError, OSError, ValueError, RuntimeError, KeyError, TypeError,
                        zipfile.BadZipFile):
                    # Missing or unreadable proof is not a PASS; the E2E tab
                    # still shows the Nightly and its independently read jobs.
                    pass
            gui_report = None
            if nights:
                try:
                    gui_report = read_gui_report(gh, cfg, nights[0])
                except (GitHubError, OSError, ValueError, RuntimeError, KeyError, TypeError,
                        zipfile.BadZipFile):
                    pass
            tests["ppma_e2e"] = build_ppma_e2e(doc["quality"]["runs"], rules,
                                                 meta["default_branch"], app_report=app_report,
                                                 gui_report=gui_report)
    doc["collection"] = collection_quality(
        gh, doc, coverage=coverage, history_enabled=bool(history),
        history_summary=history_summary, history_store=history_store,
        completed_at=datetime.now(timezone.utc).isoformat())
    if gh.token and gh.token in json.dumps(doc, ensure_ascii=False):
        raise ValueError("credential detected in export")
    return doc

