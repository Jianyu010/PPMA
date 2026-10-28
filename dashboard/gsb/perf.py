"""Nightly real-model performance monitor, projected from Actions artifacts.

``scripts/ci_nightly_perf.py`` writes ``soak-perf.json`` into the night's
``soak-<run>-<attempt>`` artifact (docs/specs/nightly-model-performance.md,
#1553). This module reads that bounded assessment back for the board:

- only the aggregate rows the watchdog writes, never prompts, answers or logs;
- the raw soak report beside it contributes current values for indicators whose
  baseline is still incomplete (a legacy report has no P95 to compare against);
- a missing, expired or malformed artifact is *unknown*, never green.

The assessment is advisory by owner policy (ADR-0021 Amendment 16): a
regression opens/updates an issue and blocks neither the Nightly nor a release.
"""

from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO
import json
import math
import re
import zipfile

from .github import GitHubError
from .morning import nightly_runs

ALERT_TITLE = "Nightly model performance regression"
PERF_NAME = "soak-perf.json"
PERF_MEMBER = re.compile(re.escape(PERF_NAME))
ARTIFACT_NAME = re.compile(r"^soak-(\d+)-(\d+)$")
REPORT_NAME = re.compile(r"^soak-\d{8}T\d{12}Z\.json$")
METRICS = ("model_latency_p95_s", "tokens_per_ask", "failed_ask_rate")
OBSERVED = ("asks", "events", "model_calls", "input_tokens", "output_tokens",
            "tokens_per_ask", "failed_ask_rate", "failed_asks", "retries",
            "model_latency_p95_s", "model_latency_samples", "wall_seconds")
MAX_NIGHTS = 14
MAX_REPORT_BYTES = 2 * 1024 * 1024
MAX_ARTIFACT_BYTES = 16 * 1024 * 1024


class NoAssessment(ValueError):
    """A soak artifact that predates the watchdog, so it holds no assessment."""


def _number(value) -> float | None:
    """A finite, non-negative number; booleans and numeric strings never count."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value) if value >= 0 else None


def _count(value, *, maximum: int = 1000) -> int | None:
    number = _number(value)
    return int(number) if number is not None and number <= maximum and number == int(number) else None


def _text(value, limit: int = 80) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value[:limit] or None


def _when(value) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _member(archive: zipfile.ZipFile, pattern: re.Pattern, limit: int) -> bytes | None:
    """The shallowest archive member whose basename matches ``pattern``, size-bounded.

    A member can still fail to decode after the archive opened (a CRC mismatch, an
    encrypted entry, an unsupported method); that is this artifact's problem, so it
    leaves as ValueError and the night, not the section, becomes unreadable.
    """
    found = [info for info in archive.infolist() if pattern.fullmatch(info.filename.rsplit("/", 1)[-1])]
    if not found:
        return None
    info = min(found, key=lambda item: (item.filename.count("/"), len(item.filename)))
    if info.file_size > limit:
        return None
    try:
        return archive.read(info)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError, ValueError) as error:
        raise ValueError(f"unreadable member {info.filename[:80]}") from error


def _json_member(archive: zipfile.ZipFile, pattern: re.Pattern, limit: int):
    # The raw report is optional: a broken one degrades its own measurements, not the night.
    try:
        payload = _member(archive, pattern, limit)
    except ValueError:
        return None
    if payload is None:
        return None
    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeError, ValueError):
        return None


def _required_json(archive: zipfile.ZipFile, pattern: re.Pattern, limit: int):
    payload = _member(archive, pattern, limit)
    if payload is None:
        raise NoAssessment("the artifact has no " + PERF_NAME)
    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeError, ValueError) as error:
        raise ValueError("unreadable " + PERF_NAME) from error


def _row(name: str, raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    samples = _count(raw.get("samples"), maximum=99) or 0
    row: dict = {"samples": samples}
    numbers = {}
    for key in ("baseline_median", "current", "limit"):
        value = _number(raw.get(key))
        if value is not None:
            numbers[key] = round(value, 4)
            row[key] = numbers[key]
    if name == "failed_ask_rate":
        # A ratio outside 0..1 is not a rate; refuse it instead of printing nonsense.
        for key in list(numbers):
            if numbers[key] > 1:
                row.pop(key, None)
                numbers.pop(key)
    if raw.get("status") == "INCOMPLETE" or samples < 3 or len(numbers) < 3:
        row["status"] = "INCOMPLETE"
        row["breached"] = False
    else:
        row["status"] = "OK"
        row["breached"] = raw.get("breached") is True
    return row


def _scope(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    scope = {}
    for key in ("agent", "model"):
        value = _text(raw.get(key))
        if value:
            scope[key] = value
    for key in ("max_calls", "agent_timeout"):
        value = _number(raw.get(key))
        if value is not None:
            scope[key] = int(value) if value == int(value) else round(value, 3)
    return scope


def _observed(report) -> dict:
    """Only numeric synchronous aggregates; the report's prompts/answers stay behind."""
    raw = (report or {}).get("metrics") if isinstance(report, dict) else None
    raw = raw if isinstance(raw, dict) else {}
    observed = {}
    for key in OBSERVED:
        value = _number(raw.get(key))
        if value is not None:
            observed[key] = round(value, 4)
    if "failed_ask_rate" in observed and observed["failed_ask_rate"] > 1:
        observed.pop("failed_ask_rate")
    # Provider prompt cache is not cassette replay. Only the raw tallied integers
    # cross this boundary; derived miss and rate are recalculated, never trusted.
    # A legacy/missing ``cache_read_unreported`` is unknown, not a zero miss.
    asks = observed.get("asks")
    prompt = observed.get("input_tokens")
    if asks is not None and prompt is not None and asks == int(asks) and prompt == int(prompt):
        for name in ("cache_read_tokens", "cache_write_tokens"):
            count = _count(raw.get(name), maximum=int(prompt))
            if count is not None:
                observed[name] = count
        for name in ("cache_read_unreported", "cache_write_unreported"):
            count = _count(raw.get(name), maximum=int(asks))
            if count is not None:
                observed[name] = count
        read = observed.get("cache_read_tokens")
        if asks > 0 and prompt > 0 and read is not None and observed.get("cache_read_unreported") == 0:
            observed["cache_miss_tokens"] = int(prompt) - read
            observed["cache_hit_ratio"] = round(read / prompt, 4)
    return observed


def parse_artifact(blob: bytes) -> dict:
    """Return the bounded assessment (+ current measurements) from one soak ZIP."""
    try:
        archive = zipfile.ZipFile(BytesIO(blob))
    except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError) as error:
        raise ValueError("artifact is not a readable ZIP") from error
    with archive:
        perf = _required_json(archive, PERF_MEMBER, MAX_REPORT_BYTES)
        if not isinstance(perf, dict):
            raise ValueError("soak-perf.json is not an object")
        report = _json_member(archive, REPORT_NAME, MAX_REPORT_BYTES)
        if not isinstance(report, dict):
            report = None
    scope = _scope(perf.get("scope"))
    # A shape-drifted container is not a dict any more: lose the measurements, not the tab
    # (`(perf.get("metrics") or {})` still raises AttributeError for a non-empty list; #1738 F5).
    raw_metrics = perf.get("metrics")
    raw_metrics = raw_metrics if isinstance(raw_metrics, dict) else {}
    metrics = {name: _row(name, raw_metrics.get(name)) for name in METRICS}
    breaches = [name for name in METRICS if metrics[name]["breached"]]
    complete = all(metrics[name]["status"] == "OK" for name in METRICS)
    history_nights = _count(perf.get("history_nights"), maximum=99) or 0
    # Derive the verdict from the rows rather than trusting a contradictory label:
    # a breach is a regression, a fully baselined quiet night is stable, everything
    # else (including a legacy "STABLE" without P95) is incomplete, never healthy.
    status = "REGRESSION" if breaches else ("STABLE" if complete else "INCOMPLETE")
    label = perf.get("status")
    # A label never turns unknown evidence green: a regression the rows do not show, or a
    # fully baselined night the watchdog does not call stable, stays incomplete.
    if label == "REGRESSION" and not breaches:
        status = "INCOMPLETE"
    elif status == "STABLE" and label != "STABLE":
        status = "INCOMPLETE"
    started = finished = None
    passed = None
    if isinstance(report, dict):
        passed = report.get("passed") if isinstance(report.get("passed"), bool) else None
        run = report.get("run") if isinstance(report.get("run"), dict) else {}
        started, finished = _when(run.get("started_at")), _when(run.get("finished_at"))
    return {
        "status": status,
        "history_nights": history_nights,
        "scope": scope,
        "metrics": metrics,
        "breaches": breaches,
        "observed": _observed(report),
        "report_passed": passed,
        "started_at": started,
        "finished_at": finished,
    }


def _artifact_for(run: dict, artifacts: list[dict]) -> dict | None:
    """The artifact this attempt uploaded; an earlier attempt's footprint is not evidence.

    A rerun whose soak job never got far enough to upload leaves attempt 1's artifact
    behind, and reading it would label the older verdict as this attempt's — a night
    whose latest attempt produced nothing must read unknown, not inherit a green.
    """
    attempt = run.get("attempt") or 1
    for artifact in artifacts:
        match = ARTIFACT_NAME.match(str(artifact.get("name") or ""))
        if match and int(match.group(1)) == run["id"] and int(match.group(2)) == attempt:
            return artifact
    return None


def _alerts(issues) -> list[dict]:
    rows = []
    seen = set()
    for key in ("items", "closed_recent"):
        for item in (issues or {}).get(key) or []:
            title = str(item.get("title") or "")
            number = item.get("number")
            if not title.startswith(ALERT_TITLE) or number in seen:
                continue
            seen.add(number)
            rows.append({"number": number, "title": title[:160], "url": item.get("url"),
                         "state": item.get("state"), "updated_at": item.get("updated_at")})
    rows.sort(key=lambda row: row.get("updated_at") or "", reverse=True)
    return rows[:5]


def collect(gh, cfg, runs, rules, default_branch: str, now: datetime, issues=None) -> dict:
    """Read up to ``MAX_NIGHTS`` nightly assessments; every failure stays local."""
    if cfg is None:
        raise ValueError("perf needs a config")
    nights = [run for run in nightly_runs(runs or (), rules)
              if run.get("branch") in (None, "", default_branch)]
    # Break `created_at` ties by run id exactly like `records` does below, so the
    # newest night and the newest assessment can never name different runs (#1738 F6).
    nights = sorted(nights, key=lambda run: (run.get("created_at") or "", run.get("id") or 0),
                    reverse=True)[:MAX_NIGHTS]
    repo = cfg.repo
    records, notes = [], []
    # Stable, non-sensitive reason codes let the board distinguish pre-watchdog
    # history from broken evidence without exporting API error bodies or logs.
    missing_reasons: dict[int, str] = {}
    for run in nights:
        base = f"/repos/{repo}/actions/runs/{run['id']}"
        try:
            artifacts = gh.paginate(base + "/artifacts", key="artifacts", max_pages=1)
        except GitHubError as error:
            missing_reasons[run["id"]] = "artifact_list_error"
            notes.append(f"运行 {run['id']} 的产物列表读取失败（{error.kind}）")
            continue
        artifact = _artifact_for(run, artifacts)
        if artifact is None:
            missing_reasons[run["id"]] = "artifact_missing"
            continue
        if artifact.get("expired"):
            missing_reasons[run["id"]] = "artifact_expired"
            notes.append(f"运行 {run['id']} 的性能产物已过期")
            continue
        if (artifact.get("size_in_bytes") or 0) > MAX_ARTIFACT_BYTES:
            missing_reasons[run["id"]] = "artifact_oversized"
            notes.append(f"运行 {run['id']} 的性能产物超过 {MAX_ARTIFACT_BYTES // 1024 // 1024} MB，未读取")
            continue
        try:
            blob = gh.download_artifact(repo, artifact["id"], max_bytes=MAX_ARTIFACT_BYTES)
            record = parse_artifact(blob)
        except NoAssessment:
            # The night predates the watchdog. That is the normal shape of history,
            # not an error; the summary note already counts unassessed nights.
            missing_reasons[run["id"]] = "pre_watchdog"
            continue
        except (GitHubError, ValueError, zipfile.BadZipFile, RuntimeError, NotImplementedError) as error:
            missing_reasons[run["id"]] = "artifact_unreadable"
            kind = getattr(error, "kind", type(error).__name__)
            notes.append(f"运行 {run['id']} 的性能产物不可读（{kind}）")
            continue
        record.update({
            "run_id": run["id"], "attempt": run.get("attempt") or 1,
            "created_at": run.get("created_at"), "url": run.get("url"),
            "sha": run.get("sha"), "conclusion": run.get("conclusion"),
            "artifact": str(artifact.get("name") or "")[:120],
        })
        records.append(record)
    # Order by the run that produced the assessment, not by the soak report's own
    # start time: a queued older night can start its soak after a newer run, and the
    # newest run must decide what is current (review #1738 F2).
    records.sort(key=lambda row: (row.get("created_at") or row.get("started_at") or "", row.get("run_id") or 0),
                 reverse=True)
    by_run = {record["run_id"]: record for record in records}
    latest = records[0] if records else None
    nights_view = [{
        "run_id": run["id"], "attempt": run.get("attempt") or 1,
        "created_at": run.get("created_at"), "url": run.get("url"),
        "sha": run.get("sha"), "conclusion": run.get("conclusion"),
        "status": (by_run.get(run["id"]) or {}).get("status", "MISSING"),
        "reason": missing_reasons.get(run["id"]),
    } for run in nights]
    newest = nights_view[0] if nights_view else None
    # The latest *assessed* record is useful historical context, but it must
    # never impersonate the latest Nightly attempt when that attempt has no proof.
    latest_is_current = bool(newest and latest and newest["run_id"] == latest["run_id"]
                             and newest["attempt"] == latest["attempt"])
    if not nights:
        notes.append("最近没有 Nightly 运行，性能没有可判定的夜")
    elif not records:
        notes.append("最近 %d 次 Nightly 都没有可读的性能评估产物；不能据此判定通过" % len(nights))
    if records and len(records) < len(nights):
        notes.append("近 %d 次 Nightly 中 %d 次没有性能评估产物；缺的夜晚不是通过" % (len(nights), len(nights) - len(records)))
    return {
        "latest": latest,
        "state": newest["status"] if newest else "MISSING",
        "latest_is_current": latest_is_current,
        "records": records,
        "nights": nights_view,
        "window": {"nights": len(nights), "assessed": len(records),
                   "first": nights[-1].get("created_at") if nights else None,
                   "last": nights[0].get("created_at") if nights else None},
        "alerts": _alerts(issues),
        # The page can explain the one thing a reader must not misread: this is advisory.
        "advisory": True,
        "source": "Actions artifact:" + PERF_NAME,
        "generated_at": now.isoformat(),
        "notes": notes[:6],
    }


def build_perf(gh, cfg, runs, rules, default_branch: str, now: datetime, issues=None) -> dict:
    return collect(gh, cfg, runs, rules, default_branch, now, issues=issues)
