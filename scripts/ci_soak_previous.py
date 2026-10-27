"""Fetch the previous soak report from Actions, so a night compares across runners (#563).

Each ``ppma-gate`` runner has its own ``$HOME``, so a report written on one runner is invisible to
the next night on another. The nightly already publishes the synthetic report as the
``soak-<run id>-<attempt>`` artifact; this script walks the nightly's own runs on ``main``,
newest first, reads the newest unexpired artifact that holds a report for the same agent and
model, and copies that report into the local ``SOAK_DIR`` where
``tests.soak.report.previous_report`` finds it. Only a report the baseline would accept — one that
passed, came from a real recorded model, and shares this night's ``max_calls`` and
``agent_timeout`` — is copied, one per UTC night, until the requested history is complete (#1553
review F2): a failed night, a re-run or a changed budget must not spend a baseline slot.

Read-only. A missing token, artifact, or unreadable report is reported and never fails the night.
"""

from __future__ import annotations

import argparse
import http.client
import io
import json
import os
import re
import sys
import zipfile
import zlib
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from scripts.ci_cadence_audit import download_artifact
from scripts.ci_gate import GitHub
from scripts.ci_nightly_perf import _admitted, _identity, _when

PREFIX = "soak-"
# tests.soak writes ``soak-<YYYYMMDD>T<HHMMSS><ffffff>Z.json``; the tight shape also refuses the
# neighbouring ``.cassette.json`` and anything else the artifact happens to hold.
REPORT_NAME = re.compile(r"soak-\d{8}T\d{12}Z\.json\Z")
MAX_REPORT = 8 * 1024 * 1024
MAX_ENTRIES = 64
MAX_UNCOMPRESSED = 64 * 1024 * 1024
NIGHTLY_WORKFLOW = "nightly.yml"
RUNS = 20  # nightly runs on main to inspect: more than a night of history by far

_READ_ERRORS = (
    OSError,
    ValueError,
    KeyError,
    RuntimeError,
    EOFError,
    NotImplementedError,  # a member stored with a compression zipfile does not know
    http.client.HTTPException,
    zipfile.BadZipFile,
    zlib.error,  # a damaged deflate stream, which is neither of the two above
)


def _accepting(
    agent: str, model: str, max_calls: int | None, agent_timeout: float | None
) -> Callable[[dict[str, Any]], bool]:
    """Whether a report is one this night may compare with.

    ``scripts.ci_nightly_perf.previous_reports`` keeps only reports that passed, were recorded
    from a real model, and share the night's ``max_calls``/``agent_timeout``; fetching one that
    fails any of those would spend a history slot and then be dropped (#1553 review F2). The
    identity is what tonight's own report will carry, so a changed budget matches nothing.
    """
    expected = (agent, model, max_calls, agent_timeout)

    def accept(report: dict[str, Any]) -> bool:
        return _admitted(report) and _identity(report) == expected

    return accept


def _report(
    archive: bytes, accept: Callable[[dict[str, Any]], bool]
) -> tuple[str, bytes, datetime] | None:
    """The newest admissible ``soak-*.json`` in ``archive`` and its start, or ``None``."""
    if not archive or len(archive) > MAX_UNCOMPRESSED:
        return None
    with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
        infos = zipped.infolist()
        if not infos or len(infos) > MAX_ENTRIES:
            return None
        # Only report members are ever read, and each is capped by MAX_REPORT below: the cassette
        # and log beside the report neither count against it nor get decompressed (#563 review F11).
        best: tuple[str, bytes, datetime] | None = None
        for info in infos:
            name = info.filename
            # The artifact is ours, but a member name is still untrusted: only a plain report
            # file name in the archive's root is a report.
            if "/" in name or "\\" in name or not REPORT_NAME.fullmatch(name):
                continue
            # ``infolist()`` follows the uploader's order, not the clock (#563 review F9): the
            # encoded stamp in the name is what makes one report newer than another.
            if best is not None and name <= best[0]:
                continue
            if info.file_size > MAX_REPORT:
                continue
            data = zipped.read(info)
            if len(data) > MAX_REPORT:
                continue
            try:
                report = json.loads(data)
            except (UnicodeDecodeError, ValueError):
                continue
            if not isinstance(report, dict) or not accept(report):
                continue
            run = report.get("run")
            # A report without a readable start cannot be dated against the other nights, so
            # ``previous_reports`` drops it too; one date is one baseline (F2).
            started = _when(run.get("started_at")) if isinstance(run, Mapping) else None
            if started is None:
                continue
            best = (name, data, started)
        return best


def _candidates(items: Any) -> list[tuple[str, int]]:
    """``(created_at, id)`` of each unexpired soak artifact in one run's artifact listing."""
    found: list[tuple[str, int]] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, Mapping):
            continue
        name, artifact_id, created = item.get("name"), item.get("id"), item.get("created_at")
        if (
            not isinstance(name, str)
            or not name.startswith(PREFIX)
            or item.get("expired") is not False
            or type(artifact_id) is not int
            or artifact_id <= 0
            or not isinstance(created, str)
        ):
            continue
        found.append((created, artifact_id))
    return sorted(found, reverse=True)


def fetch_previous(
    gh: Any,
    download: Callable[[int], bytes],
    out: Path,
    *,
    agent: str,
    model: str,
    max_calls: int | None = None,
    agent_timeout: float | None = None,
    runs: int = RUNS,
    run_id: int | None = None,
    history_count: int = 1,
) -> tuple[bool, str]:
    """Copy the newest admissible report of each of ``history_count`` nights into ``out``.

    ``gh`` needs ``.pages`` and ``download`` takes an artifact ID. The search is scoped to the
    nightly workflow's own runs on ``main``, newest run first, so no other workflow's artifacts
    and no busy night can push last night's report out of the window: in the common case the
    newest run's artifacts match and two calls are made (#563 review F6). Only an unexpired
    artifact counts. ``run_id`` skips this workflow run's own artifacts, so a re-run compares with
    the previous night rather than with its own earlier attempt. ``False`` means nothing was
    written, so the caller should warn rather than leave only a log line.
    """
    wanted = _accepting(agent, model, max_calls, agent_timeout)
    listing = gh.pages(
        f"/actions/workflows/{NIGHTLY_WORKFLOW}/runs?branch=main&status=completed",
        key="workflow_runs",
        limit=1,
    )
    if not isinstance(listing, list):
        return False, "soak previous: the nightly run listing was not a list"
    nights: dict[str, Path] = {}
    first_message = ""
    for run in listing[:runs]:
        source = run.get("id") if isinstance(run, Mapping) else None
        branch = run.get("head_branch") if isinstance(run, Mapping) else None
        # The query asks for ``main``; a run that says otherwise is still not this night's base.
        if type(source) is not int or source == run_id or branch not in (None, "main"):
            continue
        try:  # one run that cannot be listed must not cost the search an older run (F8)
            artifacts = gh.pages(f"/actions/runs/{source}/artifacts", key="artifacts", limit=1)
        except _READ_ERRORS:
            continue
        for artifact_id in (artifact for _, artifact in _candidates(artifacts)):
            try:
                archive = download(artifact_id)
                found = _report(archive, wanted)
            except _READ_ERRORS:
                continue
            if found is None:
                continue
            name, data, started = found
            # Repeat attempts on one UTC night must not overweight the baseline, and a re-run's
            # second artifact is the same night as its first (F2): the search is newest first, so
            # the first report of a date is the one to keep.
            date = started.date().isoformat()
            if date in nights:
                continue
            out.mkdir(parents=True, exist_ok=True)
            target = out / name
            if not target.exists():
                partial = target.with_name(target.name + ".partial")
                partial.write_bytes(data)
                partial.replace(target)
            nights[date] = target
            if not first_message:
                first_message = f"soak previous: {target} (artifact {artifact_id})"
            if len(nights) >= history_count:
                if history_count == 1:
                    return True, first_message
                return True, f"{first_message}; {len(nights)} matching reports"
    if nights:
        return True, f"{first_message}; {len(nights)}/{history_count} matching reports"
    return False, "soak previous: no unexpired matching report artifact on main"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True, help="the soak's SOAK_DIR")
    parser.add_argument("--agent", required=True)
    parser.add_argument("--model", required=True)
    # The night's own budget, so a report from another configuration is not counted as history.
    parser.add_argument("--max-calls", type=int, default=None, help="the night's model-call cap")
    parser.add_argument("--agent-timeout", type=float, default=None, help="per-ask wall limit")
    parser.add_argument("--history-count", type=int, default=1, choices=range(1, 6))
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    args = parser.parse_args(argv)
    try:
        run_id = int(os.environ.get("GITHUB_RUN_ID", "0") or 0)
    except ValueError:
        run_id = 0
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    if not args.repo or not token:
        print("::warning::soak previous: no GITHUB_REPOSITORY/token; comparing only local reports")
        return 0
    gh = GitHub(args.repo, token)
    try:
        copied, message = fetch_previous(
            gh,
            lambda artifact: download_artifact(args.repo, token, artifact),
            args.out,
            agent=args.agent,
            model=args.model,
            max_calls=args.max_calls,
            agent_timeout=args.agent_timeout,
            run_id=run_id or None,
            history_count=args.history_count,
        )
    except _READ_ERRORS as exc:  # a network hiccup must not cost the night its own report
        print(
            f"::warning::soak previous: unavailable ({type(exc).__name__}); "
            "comparing only local reports"
        )
        return 0
    # A miss is exactly the case the nightly must not hide: annotate it, but never fail the night.
    print(message if copied else f"::warning::{message}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
