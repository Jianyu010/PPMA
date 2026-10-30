#!/usr/bin/env python3
"""Nightly culprit bisect (CI tier 5, #2063): name the merge that broke the night.

Runs in ``.github/workflows/nightly.yml``'s ``report`` job, after ``scripts/ci_nightly.py`` has
filed or updated the night's ``source/nightly`` issue, and comments once on that issue with the
first bad commit. A red night used to say only "something failed": a person then re-ran the whole
night by hand to find which merge did it.

A failure is *replayable* when it can be decided without a model:

- ``check`` (the offline ``make check``): the failing pytest node ids come from the night's
  ``ut-junit-<run>-<attempt>`` artifact;
- ``missions-fake`` (the deterministic fake-backend scenarios): the failing case and its nodes
  come from the ``missions-<run>-<attempt>-fake`` artifact, replayed with ``PPMA_MISSIONS=on``;
- ``soak``: the failing check comes from the published soak report, and the night's *synthetic*
  cassette is replayed with ``python -m tests.soak --inference replay``.

Everything else is ``not_bisectable`` with its reason and is never guessed: a ``live`` failure, a
soak failure whose cassette was not published, a cancelled duplicate-guard or skipped night, a
night with no earlier green nightly, a range that does not connect, a case that does not
reproduce at the red commit, and a case that already fails at the last green. Each of those still
comments its reason once, so the issue never leaves the reader to open the run log.

Each probe fetches the tarball through the contents API (the same "no git" pattern as
``nightly.yml``), installs from ``uv.lock`` and runs only the failing case under a wall timeout,
with ``PPMA_LLM_API_KEY``, ``PPMA_LLM_BASE_URL`` and ``PPMA_LLM_MODEL`` unset. At most
``MAX_PROBES`` probes run, each capped by the smaller of ``PROBE_TIMEOUT_S`` and the budget left;
when the budget runs out the bisect stops and says ``budget_exhausted``. It never moves a tag,
merges, edits code or spends a live model call, and a bisect failure is a ``::warning::`` that
never changes the night's verdict.

Commenting is idempotent per (run id, attempt, red SHA), and every comment is redacted: tokens,
absolute home paths and probe output never leave the runner.

Standard library only; the GitHub REST API with the workflow's ``GITHUB_TOKEN``.

    python3 scripts/ci_bisect.py --needs '<toJSON(needs)>' [--dry-run]
    python3 scripts/ci_bisect.py --from <green> --to <red> --case <node> [--cassette <file>]
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

API = os.environ.get("GITHUB_API_URL", "https://api.github.com")
SERVER = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
LABEL = "source/nightly"
TITLE_PREFIX = "Nightly failed ("
BISECT_MARK = "<!-- ppma-nightly-bisect: run={run} attempt={attempt} sha={sha} -->"
RED_MARK = re.compile(r"<!-- nightly-red: sha=([0-9a-f]{40}) run=([0-9]+) -->")
UNJUDGED = frozenset({"cancelled", "skipped", "stale"})
MAX_PROBES = 8
MAX_COMMITS = 100
PROBE_TIMEOUT_S = 240.0
"""One probe's wall clock: a fetch, a locked install and the failing case."""
DEFAULT_BUDGET_S = 480.0
"""The bisect's own budget: well inside its 10-minute step, leaving room for the comment (#2063)."""
RETRY_DELAYS_S = (1.0, 2.0, 4.0)
REPORT = re.compile(r"soak-[0-9]{8}T[0-9]{12}Z\.json$")
BEARER = re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{10,}")
TOKEN = re.compile(r"(?:gh[pousr]_[A-Za-z0-9_]{10,}|github_pat_[A-Za-z0-9_]{10,})")
HOME = re.compile(r"(?:/home/[^/\s]+|/Users/[^/\s]+|[A-Za-z]:\\Users\\[^\\\s]+)")


def redact(text: str) -> str:
    """Strip bearer headers, tokens and absolute home paths from anything we may publish."""
    text = BEARER.sub("Bearer <redacted>", text)
    text = TOKEN.sub("<redacted-token>", text)
    return HOME.sub("<home>", text)


@dataclass(frozen=True)
class Case:
    """The one thing a probe runs, rebuilt from the night's artifacts."""

    kind: str  # "pytest" | "soak"
    label: str
    nodes: tuple[str, ...] = ()
    cassette: bytes = b""
    agent: str = "openai"
    model: str = ""
    env: tuple[tuple[str, str], ...] = ()

    def argv(self, work: Path, lock: str) -> list[str]:
        """The command a probe runs inside a fetched tree; a soak writes its cassette first."""
        if self.kind == "pytest":
            return ["uv", "run", lock, "pytest", "-q", *self.nodes]
        work.mkdir(parents=True, exist_ok=True)
        cassette = work / "night.cassette.json"
        cassette.write_bytes(self.cassette)
        argv = [
            "uv",
            "run",
            lock,
            "python",
            "-m",
            "tests.soak",
            "--agent",
            self.agent,
            "--inference",
            "replay",
            "--cassette",
            str(cassette),
            "--out",
            str(work / "soak-out"),
        ]
        if self.model:
            argv += ["--agent-model", self.model]
        return argv


@dataclass(frozen=True)
class ProbeResult:
    """What one bisect probe showed: pass, fail, or no answer (timeout, budget)."""

    sha: str
    ok: bool | None
    seconds: float = 0.0


@dataclass(frozen=True)
class Verdict:
    """The bisect's answer: a culprit SHA, or why none could be named."""

    state: str  # "culprit" | "not_bisectable"
    sha: str = ""
    reason: str = ""
    probes: tuple[ProbeResult, ...] = field(default=())


class GitHub:
    """The REST calls the bisect needs; reads retry transient failures, writes are sent once."""

    def __init__(self, repo: str, token: str) -> None:
        self.repo = repo
        self.token = token

    def call(self, method: str, path: str, body: Any = None) -> Any:
        """One REST call; a GET retries 5xx and 429 with backoff, a write is sent once (#1312)."""
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(f"{API}/repos/{self.repo}{path}", data, method=method)
        request.add_header("Authorization", f"Bearer {self.token}")
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        attempts = len(RETRY_DELAYS_S) + 1 if method == "GET" else 1
        for attempt in range(attempts):
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    raw = response.read()
                return json.loads(raw) if raw else None
            except urllib.error.HTTPError as exc:
                if attempt + 1 >= attempts or exc.code not in (429, 500, 502, 503, 504):
                    raise
                time.sleep(RETRY_DELAYS_S[attempt])
        return None

    def pages(self, path: str, limit: int = 10) -> list[dict[str, Any]]:
        """Every item of a paginated list endpoint."""
        items: list[dict[str, Any]] = []
        separator = "&" if "?" in path else "?"
        for page in range(1, limit + 1):
            batch = self.call("GET", f"{path}{separator}per_page=100&page={page}") or []
            items += [dict(item) for item in batch]
            if len(batch) < 100:
                break
        return items

    def bytes_at(self, url: str) -> bytes:
        """An authenticated bytes payload from an absolute GitHub URL."""
        request = urllib.request.Request(url)
        request.add_header("Authorization", f"Bearer {self.token}")
        request.add_header("Accept", "application/vnd.github+json")
        with urllib.request.urlopen(request, timeout=120) as response:
            payload: bytes = response.read()
        return payload

    def artifact(self, run: str, prefix: str) -> zipfile.ZipFile | None:
        """The newest attempt's artifact of this run (the latest attempt wins), or ``None``."""
        found = self.call("GET", f"/actions/runs/{run}/artifacts?per_page=100") or {}
        candidates = [
            item
            for item in found.get("artifacts") or []
            if str(item.get("name", "")).startswith(prefix) and not item.get("expired")
        ]
        if not candidates:
            return None

        def rank(item: dict[str, Any]) -> tuple[int, str]:
            # `soak-<run>-<attempt>` and `missions-<run>-<attempt>-fake`: the attempt leads.
            tail = str(item.get("name", ""))[len(prefix) :]
            attempt = re.match(r"\d+", tail)
            return (int(attempt.group()) if attempt else 0, str(item.get("created_at") or ""))

        newest = max(candidates, key=rank)
        try:
            payload = self.bytes_at(str(newest["archive_download_url"]))
            return zipfile.ZipFile(io.BytesIO(payload))
        except (KeyError, urllib.error.HTTPError, zipfile.BadZipFile) as exc:
            print(f"::warning::could not download the {prefix}* artifact: {exc}")
            return None

    def open_issue(self, sha: str) -> dict[str, Any] | None:
        """The night's open report issue, preferring the one whose marker names ``sha``."""
        issues = [
            issue
            for issue in self.pages(f"/issues?state=open&labels={urllib.parse.quote(LABEL)}")
            if "pull_request" not in issue and str(issue.get("title", "")).startswith(TITLE_PREFIX)
        ]
        for issue in issues:
            texts = [str(issue.get("body") or "")]
            texts += self.comments(int(issue["number"]))
            for text in texts:
                match = RED_MARK.search(text)
                if match is not None and match.group(1) == sha:
                    return issue
        return issues[0] if issues else None

    def comments(self, number: int) -> list[str]:
        """Every comment body on an issue."""
        return [
            str(comment.get("body") or "") for comment in self.pages(f"/issues/{number}/comments")
        ]

    def first_parent(self, red: str, green: str) -> list[str]:
        """The first-parent chain ``green..red`` oldest first; ``[]`` when they do not connect."""
        chain = [red]
        sha = red
        while sha != green:
            if len(chain) > MAX_COMMITS:
                return []
            commit = self.call("GET", f"/commits/{sha}") or {}
            parents = commit.get("parents") or []
            if not parents:
                return []
            sha = str(parents[0].get("sha") or "")
            if not sha or sha in chain:
                return []
            chain.append(sha)
        return list(reversed(chain))

    def pull_numbers(self, sha: str) -> list[int]:
        """The pull requests a commit reached ``main`` through; a failed lookup names none."""
        try:
            pulls = self.call("GET", f"/commits/{sha}/pulls") or []
        except (urllib.error.URLError, OSError) as exc:
            # A 403 (no `pull-requests: read`), a timeout or a reset must not lose the comment:
            # ``urlopen(...).read()`` raises ``OSError`` outside urllib's own wrapping (#2063 F1).
            print(f"::warning::could not list the pull requests of {sha[:7]}: {type(exc).__name__}")
            return []
        return [int(pull["number"]) for pull in pulls if "number" in pull]


def failing_nodes(archive: zipfile.ZipFile, prefix: str = "") -> tuple[str, ...]:
    """The failed pytest node ids in the archive's JUnit XML; unreadable XML names no node."""
    nodes: list[str] = []
    for name in archive.namelist():
        if not name.endswith(".xml") or not name.startswith(prefix):
            continue
        try:
            root = ET.fromstring(archive.read(name))
        except ET.ParseError:
            continue
        for case in root.iter("testcase"):
            if not any(child.tag in ("failure", "error") for child in case):
                continue
            title = str(case.get("name") or "")
            path = str(case.get("file") or "")
            owner = str(case.get("classname") or "").split(".")[-1]
            if not title or not path:
                continue
            pieces = [path] + ([owner] if owner[:1].isupper() else []) + [title]
            nodes.append("::".join(pieces))
    return tuple(dict.fromkeys(nodes))


def failing_cases(archive: zipfile.ZipFile) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """The failed missions cases and their nodes, from ``run.json`` and each case's JUnit."""
    try:
        report = json.loads(archive.read("run.json"))
    except (KeyError, json.JSONDecodeError, ValueError):
        return ()
    found: list[tuple[str, tuple[str, ...]]] = []
    for row in report.get("cases") or []:
        if row.get("verdict") == "PASS":
            continue
        identity = str(row.get("case") or "")
        nodes = failing_nodes(archive, f"{identity.split('/')[-1]}/")
        if identity and nodes:
            found.append((identity, nodes))
    return tuple(found)


def soak_case(archive: zipfile.ZipFile) -> Case | str:
    """The replayable soak case from the night's artifact, or why there is none."""
    names = archive.namelist()
    reports = sorted(name for name in names if REPORT.search(name))
    cassettes = sorted(name for name in names if name.endswith(".cassette.json"))
    if not reports:
        return "the night published no soak report"
    try:
        report = json.loads(archive.read(reports[-1]))
    except (KeyError, json.JSONDecodeError, ValueError):
        return "the night's soak report is unreadable"
    failed = [check for check in report.get("checks") or [] if not check.get("ok")]
    if not failed:
        return "the soak report names no failed check"
    if not cassettes:
        return "the night's soak cassette was not published (not synthetic, or missing)"
    run = report.get("run") or {}
    first = failed[0]
    return Case(
        "soak",
        f"{first.get('group', '?')}/{first.get('name', '?')}",
        cassette=archive.read(cassettes[0]),
        agent=str(run.get("agent") or "openai"),
        model=str(run.get("agent_model") or ""),
    )


def classify(needs: dict[str, Any], gh: GitHub, run: str) -> Case | str:
    """The replayable case for this night, or the reason it cannot be bisected (#2063)."""
    if needs.get("check", {}).get("result", "failure") in UNJUDGED:
        return "the night was not judged (a cancelled duplicate or a skipped night)"
    failed = {
        name for name, job in needs.items() if job.get("result") not in UNJUDGED | {"success"}
    }
    if not failed:
        return "the night is green"
    if "check" in failed:
        archive = gh.artifact(run, f"ut-junit-{run}-")
        if archive is None:
            return "the night's pytest report was not published"
        nodes = failing_nodes(archive)
        if not nodes:
            return "the night's pytest report names no failed node"
        return Case("pytest", ",".join(nodes), nodes=nodes[:3])
    if "missions-fake" in failed:
        archive = gh.artifact(run, f"missions-{run}-")
        if archive is None:
            return "the night's missions artifact was not published"
        cases = failing_cases(archive)
        if not cases:
            return "the night's missions artifact names no failed case"
        identity, nodes = cases[0]
        return Case(
            "pytest",
            identity,
            nodes=nodes[:3],
            env=(("PPMA_MISSIONS", "on"), ("PPMA_LIVE_MAX_CALLS", "0")),
        )
    if "live" in failed:
        return "live-only: a live model test cannot be replayed"
    if "soak" in failed:
        archive = gh.artifact(run, f"soak-{run}-")
        if archive is None:
            return "the night's soak artifact was not published"
        return soak_case(archive)
    return f"no replayable case for the failed job(s): {', '.join(sorted(failed))}"


def bisect(
    chain: Sequence[str], probe: Callable[[str], bool | None], *, max_probes: int = MAX_PROBES
) -> Verdict:
    """Binary-search the first bad commit in ``chain`` (oldest first) with ``probe``.

    ``probe`` returns ``True`` (pass), ``False`` (fail) or ``None`` (no answer: out of budget or
    the case could not run). The endpoints are probed first, so a non-reproducing case or a
    failure older than the last green night is reported, never guessed around.
    """
    if len(chain) < 2:
        return Verdict("not_bisectable", reason="no commit between the last green and the red")
    results: list[ProbeResult] = []

    def run(index: int) -> bool | None:
        if len(results) >= max_probes:
            return None
        started = time.monotonic()
        ok = probe(chain[index])
        results.append(ProbeResult(chain[index], ok, round(time.monotonic() - started, 1)))
        return ok

    def give_up(reason: str) -> Verdict:
        return Verdict("not_bisectable", reason=reason, probes=tuple(results))

    red = run(len(chain) - 1)
    if red is None:
        return give_up("budget_exhausted")
    if red:
        return give_up("not_reproducible: the case passes at the red commit")
    green = run(0)
    if green is None:
        return give_up("budget_exhausted")
    if not green:
        return give_up("not_reproducible: the case already fails at the last green nightly")
    low, high = 0, len(chain) - 1
    while high - low > 1:
        middle = (low + high) // 2
        answer = run(middle)
        if answer is None:
            return give_up("budget_exhausted")
        if answer is True:
            low = middle
        else:
            high = middle
    return Verdict("culprit", sha=chain[high], probes=tuple(results))


def fetch_tree(gh: GitHub, sha: str, destination: Path) -> Path:
    """Extract the repository tarball at ``sha`` through the API (no git, #518)."""
    destination.mkdir(parents=True, exist_ok=True)
    payload = gh.bytes_at(f"{API}/repos/{gh.repo}/tarball/{sha}")
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        archive.extractall(destination, filter="data")
    roots = [path for path in destination.iterdir() if path.is_dir()]
    return roots[0] if len(roots) == 1 else destination


def run_case(
    gh: GitHub, sha: str, case: Case, work: Path, timeout_s: float, lock: str
) -> bool | None:
    """Fetch, install and run ``case`` at ``sha``; ``None`` when it could not be decided."""
    try:
        tree = fetch_tree(gh, sha, work / "tree")
    except (urllib.error.HTTPError, OSError, tarfile.TarError) as exc:
        print(f"::warning::probe {sha[:7]} could not fetch its tree: {type(exc).__name__}")
        return None
    env = {key: value for key, value in os.environ.items() if not key.startswith("PPMA_LLM_")}
    env.update(dict(case.env))
    argv = case.argv(work / "case", lock)
    try:
        with (work / "probe.log").open("w", encoding="utf-8") as log:
            sync = subprocess.run(
                ["uv", "sync", lock],
                cwd=tree,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=timeout_s,
                check=False,
            )
            if sync.returncode != 0:
                print(f"::warning::probe {sha[:7]} could not install its dependencies")
                return None
            done = subprocess.run(
                argv,
                cwd=tree,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=timeout_s,
                check=False,
            )
    except (subprocess.TimeoutExpired, OSError) as exc:
        print(f"::warning::probe {sha[:7]} could not decide the case: {type(exc).__name__}")
        return None
    return done.returncode == 0


def comment_body(
    *,
    red: str,
    green: str,
    case: Case,
    verdict: Verdict,
    repo: str,
    pulls: Sequence[int],
    run: str,
    attempt: str,
) -> str:
    """The one comment: the culprit (or why not), the range, the probes and a re-run command."""
    # The hand command probes the node ids themselves (a missions case's label is an identity).
    target = ",".join(case.nodes) if case.kind == "pytest" and case.nodes else case.label
    command = f"python3 scripts/ci_bisect.py --from {green} --to {red} --case {json.dumps(target)}"
    if case.kind == "soak":
        command += " --cassette <the night's synthetic cassette>"
    lines = [f"## Nightly culprit bisect (run {run}, attempt {attempt})", ""]
    if verdict.state == "culprit":
        links = ", ".join(f"#{number}" for number in pulls) or "no pull request"
        lines += [
            f"First bad commit: `{verdict.sha}` ({links}).",
            "",
            f"Range: last green `{green[:7]}` → red `{red[:7]}` "
            f"([compare]({SERVER}/{repo}/compare/{green}...{red})).",
        ]
    else:
        lines += [
            f"**Not bisectable**: `{verdict.reason}`.",
            "",
            f"Red commit `{red[:7]}`, last green `{green[:7]}`.",
        ]
    lines += ["", f"Replayed case: `{case.kind}` `{case.label}`."]
    if verdict.probes:
        lines += ["", "| probe | commit | result | seconds |", "|---|---|---|---|"]
        for probe in verdict.probes:
            shown = "not decided" if probe.ok is None else ("passed" if probe.ok else "failed")
            lines.append(f"| `{case.label}` | `{probe.sha[:7]}` | {shown} | {probe.seconds} |")
    lines += [
        "",
        "### Re-run by hand",
        "",
        "```bash",
        command,
        "```",
        "",
        "No live model call was made: every probe unsets `PPMA_LLM_API_KEY`, `PPMA_LLM_BASE_URL` "
        "and `PPMA_LLM_MODEL`, and a soak probe replays only the night's synthetic cassette. "
        "Probe output stays on the runner.",
        "",
        BISECT_MARK.format(run=run, attempt=attempt, sha=red),
    ]
    return redact("\n".join(lines))


def last_green(gh: GitHub, workflow: str) -> str | None:
    """The head commit of the last successful nightly run on main, as ``ci_nightly.py`` reads it."""
    runs = gh.call(
        "GET", f"/actions/workflows/{workflow}/runs?branch=main&status=success&per_page=1"
    )
    found = (runs or {}).get("workflow_runs") or []
    return str(found[0]["head_sha"]) if found else None


def reason_body(*, red: str, green: str | None, reason: str, run: str, attempt: str) -> str:
    """The comment when no range can be probed: the night's reason, so the issue says it."""
    lines = [
        f"## Nightly culprit bisect (run {run}, attempt {attempt})",
        "",
        f"**Not bisectable**: `{reason}`.",
        "",
    ]
    if green:
        lines.append(f"Red commit `{red[:7]}`, last green `{green[:7]}`.")
    else:
        lines.append(f"Red commit `{red[:7]}`; there is no earlier green nightly to compare it to.")
    lines += [
        "",
        "No commit was probed, so no live model call was made and no code was changed. Re-run "
        "by hand with `python3 scripts/ci_bisect.py --from <green> --to <red> --case <node>` "
        "once the reason above is fixed.",
        "",
        BISECT_MARK.format(run=run, attempt=attempt, sha=red),
    ]
    return redact("\n".join(lines))


def bisect_night(gh: GitHub, needs: dict[str, Any], env: dict[str, str], *, dry_run: bool) -> str:
    """Classify, bisect and comment once; returns what it did (the report job only prints it)."""
    run = env.get("GITHUB_RUN_ID", "")
    attempt = env.get("GITHUB_RUN_ATTEMPT", "1")
    red = env.get("GITHUB_SHA", "")
    issue = gh.open_issue(red)
    if issue is None:
        return "not bisectable: no open nightly issue to comment on"
    number = int(issue["number"])
    marker = BISECT_MARK.format(run=run, attempt=attempt, sha=red)
    if any(marker in text for text in gh.comments(number)):
        return "already bisected for this run and attempt"

    def no_culprit(reason: str, green: str | None) -> str:
        """Comment the reason the night cannot be bisected, once, like a verdict (#2063 F3)."""
        if dry_run:
            return f"would comment not bisectable ({reason}) on #{number}"
        body = reason_body(red=red, green=green, reason=reason, run=run, attempt=attempt)
        gh.call("POST", f"/issues/{number}/comments", {"body": body})
        return f"not bisectable ({reason}); commented on #{number}"

    case = classify(needs, gh, run)
    if isinstance(case, str):
        return no_culprit(case, None)
    green = last_green(gh, env.get("NIGHTLY_WORKFLOW", "nightly.yml"))
    if green is None:
        return no_culprit("no earlier green nightly", None)
    chain = gh.first_parent(red, green)
    if not chain:
        return no_culprit(
            "the red commit is not a first-parent descendant of the last green", green
        )
    if dry_run:
        return (
            f"would bisect {len(chain)} commits ({green[:7]}...{red[:7]}) for "
            f"`{case.kind}` `{case.label}`"
        )
    deadline = time.monotonic() + float(env.get("BISECT_BUDGET_S", DEFAULT_BUDGET_S))
    lock = os.environ.get("PPMA_UV_LOCK") or "--locked"

    def probe(sha: str) -> bool | None:
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        with tempfile.TemporaryDirectory(prefix="ppma-bisect-") as directory:
            work = Path(directory) / sha[:12]
            work.mkdir()
            # The probe's own wall clock is the smaller of its cap and what the budget has left,
            # so a slow probe cannot outlive the step that runs it (#2063 F2).
            return run_case(gh, sha, case, work, min(PROBE_TIMEOUT_S, left), lock)

    verdict = bisect(chain, probe)
    body = comment_body(
        red=red,
        green=green,
        case=case,
        verdict=verdict,
        repo=gh.repo,
        pulls=gh.pull_numbers(verdict.sha) if verdict.sha else [],
        run=run,
        attempt=attempt,
    )
    gh.call("POST", f"/issues/{number}/comments", {"body": body})
    if verdict.state == "culprit":
        return f"culprit {verdict.sha}; commented on #{number}"
    return f"not bisectable ({verdict.reason}); commented on #{number}"


def hand_case(args: argparse.Namespace) -> Case:
    """The case a person names by hand: pytest node id(s), or a soak case with its cassette."""
    if args.cassette:
        return Case("soak", args.case, cassette=Path(args.cassette).read_bytes())
    nodes = tuple(part.strip() for part in args.case.split(",") if part.strip())
    return Case("pytest", args.case, nodes=nodes)


def main(argv: list[str] | None = None) -> int:
    """Entry point for the nightly workflow's report job and for a hand re-run."""
    parser = argparse.ArgumentParser(
        prog="ci_bisect", description="name the merge that broke a night"
    )
    parser.add_argument("--needs", default="", help="toJSON(needs) of the report job")
    parser.add_argument("--from", dest="green", default="", help="last green nightly SHA")
    parser.add_argument("--to", dest="red", default="", help="red commit SHA")
    parser.add_argument("--case", default="", help="pytest node id(s) or soak case to probe")
    parser.add_argument("--cassette", default="", help="synthetic cassette for a soak case")
    parser.add_argument(
        "--dry-run", action="store_true", help="say what it would do, write nothing"
    )
    args = parser.parse_args(argv)
    gh = GitHub(os.environ.get("GITHUB_REPOSITORY", ""), os.environ.get("GITHUB_TOKEN", ""))
    lock = os.environ.get("PPMA_UV_LOCK") or "--locked"
    try:
        if args.green and args.red and args.case:
            case = hand_case(args)
            chain = gh.first_parent(args.red, args.green)
            if args.dry_run:
                print(f"would bisect {len(chain)} commits for `{case.kind}` `{case.label}`")
                return 0

            def probe(sha: str) -> bool | None:
                with tempfile.TemporaryDirectory(prefix="ppma-bisect-") as directory:
                    work = Path(directory) / sha[:12]
                    work.mkdir()
                    return run_case(gh, sha, case, work, PROBE_TIMEOUT_S, lock)

            verdict = bisect(chain, probe)
            print(f"{verdict.state}: {verdict.sha} {verdict.reason}".strip())
        else:
            needs = json.loads(args.needs or "{}")
            print(bisect_night(gh, needs, dict(os.environ), dry_run=args.dry_run))
    except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
        print(f"::warning::the nightly bisect could not run: {type(exc).__name__}: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
