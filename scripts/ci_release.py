"""Stable PPMA releases: ``ppma-vX.Y.0`` tags every other Friday (ADR-0021 Amendment 4, #527).

Stable means ``X.Y.0`` and only that: a ``ppma-vX.Y.Z`` tag with ``Z > 0`` is a nightly build,
tagged by the nightly (``scripts.ci_nightly_tag``, ADR-0021 Amendment 14, #1303), never a stable
release. The newest tag, the next version, the upgrade test's previous version and the release
notes' range all read stable tags; a release names the nightlies it covers.

Runs as ``.github/workflows/release-ppma.yml`` (main's code, a ``ppma-gate`` runner) from the
fetched scripts' root, through the REST API only (git to github.com stalls on hp-laptop, #518):

- ``python3 -m scripts.ci_release publish`` tags a merged release. When ``main``'s
  ``pyproject.toml`` names an ``X.Y.0`` version that has no tag, is newer than every ``ppma-v*``
  tag and has a dated ``CHANGELOG.md`` section, it creates the tag and the GitHub Release. The
  tag goes on the head of the merged release PR (the proved candidate plus the version bump, not
  whatever else reached ``main`` meanwhile). A version with no merged release PR fails closed
  instead of tagging ``main``: only a merged release PR authorizes a stable tag (#527). An
  already released version does nothing. The same evidence gate ``prepare`` opened the PR on runs
  again before the tag: a candidate whose matrix or sign-off is not PASS fails closed, so a
  hand-made or ``ready``-pinned release branch cannot be tagged (#1284).
- ``python3 -m scripts.ci_release prepare [--force]`` opens the release PR. A release is owed from
  each release Friday (``ANCHOR`` and every ``PERIOD`` days after, in Asia/Shanghai) until
  ``main``'s CHANGELOG has a section dated on or after it; ``--force`` (a dispatch) owes one today.
  While a release is owed, the candidate is the commit Tuesday's ``biweekly-candidate-YYYY-MM-DD``
  tag froze (``scripts.ci_cadence_refs``, ADR-0021 Amendment 16), and it must have the full matrix
  evidence and the authenticated manual sign-off (``scripts.ci_cadence.release_evidence``, #1284).
  A missing freeze, or evidence that is missing, stale or failed, opens the owed issue with the
  decision and opens no PR and no tag. The job then opens a PR from
  ``release-pr/ppma-vX.Y.Z``: that candidate plus one commit, which sets the version (in
  ``pyproject.toml`` and ``uv.lock``) and adds the dated section listing the PRs merged since the
  last tag. If a release PR is already open, it is
  moved to a newer candidate unless it carries ``ready`` (a person may pin it so). Before it
  opens or moves the PR, the candidate must pass the upgrade test from the newest stable tag
  (``scripts.ci_upgrade``, Amendment 4 point 3; skipped when there is no tag yet), whose result
  goes into the PR's evidence. With no candidate, or one that fails the upgrade test, it opens or
  updates an issue (an open release PR stays as it is), and the next daily run tries again. The
  PR takes the automatic route to ``merge-gate`` like any other (tier 1 and a clean review of its
  head; ADR-0021 Amendment 6), so no person has to pass it. The merger merges it behind ``main``
  or not (Amendment 5) and dispatches this workflow (``ci_merge.RELEASES``).

Standard library only. The decisions are pure functions, tested without GitHub.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from scripts import ci_cadence, ci_release_checkpoint, ci_release_evidence, ci_upgrade
from scripts.ci_cadence_refs import read_candidate
from scripts.ci_gate import API, LABEL, GitHub

BASE = "main"
MATRIX_PATH = "docs/specs/release-matrix-v1.json"
TAG_PREFIX = "ppma-v"
CANDIDATE_PREFIX = "biweekly-candidate-"
CANDIDATE_REF = "biweekly/candidate"
BRANCH_PREFIX = "release-pr/"
ANCHOR = date(2026, 10, 23)
PERIOD = timedelta(days=14)
LOCAL = timezone(timedelta(hours=8), "Asia/Shanghai")
NIGHTLY = "nightly.yml"
PROOF_STEPS = ("Soak night (make soak)", "Live tests (make live)")
OWED_MARK = "<!-- ci-release:owed -->"
ISSUE = "#527"
HEADER = (
    "# Changelog — PPMA\n\n"
    "Stable releases: `ppma-vX.Y.0` tags, every other Friday (ADR-0021 Amendment 4).\n"
    "Between them a green nightly tags `X.Y.Z` (Amendment 14). The release job writes this file\n"
    "(`scripts/ci_release.py`).\n"
)
SECTION = re.compile(r"^## (\d+\.\d+\.\d+) — (\d{4}-\d{2}-\d{2})\s*$", re.MULTILINE)
CANDIDATE_TAG = re.compile(r"biweekly-candidate-(\d{4}-\d{2}-\d{2})\Z")
# ADR-0021 Amendment 16 is policy now (the owner approved the freeze and the evidence gate), so
# both `ci_cadence` decisions run with their flag on; the evidence they read is what decides.
RELEASE_POLICY = True
VERSION_LINE = re.compile(r'^version\s*=\s*"([^"]*)"\s*$', re.MULTILINE)
TABLE = re.compile(r"^\[", re.MULTILINE)
PROJECT_TABLE = re.compile(r"^\[project\]\s*$", re.MULTILINE)
LOCK_ROOT = re.compile(r'^\[\[package\]\]\s*\nname = "ppma"\s*$', re.MULTILINE)
RELEASE_TITLE = "chore(release): "
MERGE_SUBJECT = re.compile(r"^Merge pull request #(\d+) from ")
SQUASH_SUBJECT = re.compile(r"^(.*) \(#(\d+)\)$")


def parse_version(version: str) -> tuple[int, int, int]:
    """``X.Y.Z`` as integers, raising ``ValueError`` for anything else."""
    parts = version.split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise ValueError(f"version {version!r} is not X.Y.Z")
    return int(parts[0]), int(parts[1]), int(parts[2])


def _text(v: tuple[int, int, int]) -> str:
    return ".".join(str(n) for n in v)


def released(tags: list[str]) -> list[tuple[int, int, int]]:
    """The versions of the ``ppma-v*`` tags (other names ignored), oldest first."""
    found = []
    for tag in tags:
        try:
            found.append(parse_version(tag.removeprefix(TAG_PREFIX)))
        except ValueError:
            continue
    return sorted(found)


def stable(tags: list[str]) -> list[tuple[int, int, int]]:
    """The stable versions among the ``ppma-v*`` tags: ``X.Y.0`` only (``Z > 0`` is a nightly)."""
    return [v for v in released(tags) if v[2] == 0]


def next_version(tags: list[str], current: str) -> str:
    """The next stable version: a minor bump (0.x) of the newest stable tag, or of ``current``."""
    versions = stable(tags)
    major, minor, _ = versions[-1] if versions else parse_version(current)
    return _text((major, minor + 1, 0))


def release_day(today: date) -> date | None:
    """The latest release Friday on or before ``today`` (``None`` before the first)."""
    if today < ANCHOR:
        return None
    return ANCHOR + PERIOD * ((today - ANCHOR) // PERIOD)


def last_release_date(changelog: str) -> date | None:
    """The newest dated section of ``CHANGELOG.md``."""
    dates = [date.fromisoformat(m.group(2)) for m in SECTION.finditer(changelog)]
    return max(dates) if dates else None


def owed(today: date, changelog: str, *, force: bool = False) -> date | None:
    """The release day a release is owed for, or ``None`` when nothing is owed.

    ``force`` makes today a release day; a section already dated today still settles it, so a
    repeated dispatch opens no second release.
    """
    day = today if force else release_day(today)
    if day is None:
        return None
    last = last_release_date(changelog)
    return day if last is None or last < day else None


def notes(changelog: str, version: str) -> str:
    """The body of ``version``'s dated section, raising ``ValueError`` when there is none."""
    for match in SECTION.finditer(changelog):
        if match.group(1) == version:
            rest = changelog[match.end() :]
            following = re.search(r"^## ", rest, re.MULTILINE)
            return (rest[: following.start()] if following else rest).strip() + "\n"
    raise ValueError(f"CHANGELOG.md has no dated section for {version}")


def pull_titles(commits: list[dict[str, Any]]) -> list[tuple[int, str]]:
    """The PRs merged by ``commits`` (merge commits and squash merges), by number.

    The previous release PR is left out: the tag is on its head, so its merge commit is still in
    the comparison, but it is no change of this release.
    """
    found: dict[int, str] = {}
    for commit in commits:
        message = str((commit.get("commit") or {}).get("message") or "")
        lines = message.splitlines() or [""]
        merged = MERGE_SUBJECT.match(lines[0])
        if merged:
            if f"/{BRANCH_PREFIX}{TAG_PREFIX}" in lines[0]:
                continue
            title = next((line for line in lines[1:] if line.strip()), lines[0])
            found[int(merged.group(1))] = title.strip()
            continue
        squashed = SQUASH_SUBJECT.match(lines[0])
        if squashed and len(commit.get("parents") or []) <= 1:
            if squashed.group(1).startswith(f"{RELEASE_TITLE}{TAG_PREFIX}"):
                continue
            found.setdefault(int(squashed.group(2)), squashed.group(1).strip())
    return sorted(found.items())


def first_parent_count(commits: list[dict[str, Any]], head: str) -> int:
    """The merges into ``main`` among ``commits`` (``git rev-list --first-parent --count``),
    walking first parents from ``head``: the build rule's ``N`` (#1337). A copy of
    ``ppma.common.version.first_parent_count``, since the release job fetches only these
    scripts; ``tests/ci/test_ci_release.py`` holds the two to one answer."""
    first: dict[str, str | None] = {}
    for commit in commits:
        parent = ((commit.get("parents") or [{}])[0]).get("sha")
        first[str(commit.get("sha"))] = str(parent) if parent else None
    count, at = 0, head
    while count < len(first) and at in first:
        count += 1
        parent = first[at]
        if parent is None:
            break
        at = parent
    return count


def build_range(
    newest: tuple[int, int, int] | None,
    count: int,
    nightlies: list[tuple[int, int, int]] | None = None,
    *,
    tagged: bool = True,
) -> str:
    """The ``main`` builds a release covers (ADR-0021 Amendment 14): the nightlies tagged since
    the previous stable tag ``X.Y.0`` (``nightlies``), then, when the candidate is no nightly
    itself (``tagged`` false), the dev builds after the last; with no nightly, the dev builds
    ``X.Y.1.dev1`` up to the candidate, its ``count``-th."""
    if newest is None:
        return "Covers the builds `0.0.1.dev*` up to this commit."
    if not nightlies:
        major, minor, _ = newest
        return (
            f"Covers the builds `{major}.{minor}.1.dev1` → `{major}.{minor}.1.dev{count}` "
            f"(no nightly was tagged since `{_text(newest)}`)."
        )
    first, last = min(nightlies), max(nightlies)
    covered = (
        f"the nightly build `{_text(last)}`"
        if first == last
        else f"the nightly builds `{_text(first)}` → `{_text(last)}`"
    )
    after = "" if tagged else f", then dev builds of `{_text((last[0], last[1], last[2] + 1))}`"
    return f"Covers {covered}{after}."


def nightlies_in(
    tags: dict[str, str], newest: tuple[int, int, int] | None, shas: set[str]
) -> list[tuple[int, int, int]]:
    """The nightly versions above the stable ``newest`` whose tagged commit is in ``shas``."""
    found = []
    for tag, sha in tags.items():
        version = released([tag])
        if sha in shas and version and newest and version[0][2] != 0 and version[0] > newest:
            found.append(version[0])
    return sorted(found)


def section_body(pulls: list[tuple[int, str]], first: bool, builds: str | None = None) -> str:
    """The new CHANGELOG section's body, ending with the build range when ``builds`` names one."""
    tail = f"\n{builds}\n" if builds else ""
    if first:
        return "The first stable release: everything on `main` up to this commit.\n" + tail
    if not pulls:
        return "No PRs merged since the last release.\n" + tail
    return "".join(f"- {title} (#{number})\n" for number, title in pulls) + tail


def add_section(changelog: str | None, version: str, day: date, body: str) -> str:
    """``changelog`` with ``## version — day`` and ``body`` above the newest section."""
    text = changelog if changelog else HEADER
    section = f"## {version} — {day.isoformat()}\n{body}"
    first = re.search(r"^## ", text, re.MULTILINE)
    if first is None:
        return text.rstrip("\n") + "\n\n" + section
    return text[: first.start()] + section + "\n" + text[first.start() :]


def _version_in(text: str, table: re.Pattern[str], what: str) -> re.Match[str]:
    """The ``version = "..."`` line inside the table ``table`` starts (up to the next table)."""
    start = table.search(text)
    if start is None:
        raise ValueError(f"{what} has no version")
    following = TABLE.search(text, start.end())
    match = VERSION_LINE.search(text, start.end(), following.start() if following else len(text))
    if match is None:
        raise ValueError(f"{what} has no version")
    return match


def set_version(pyproject: str, version: str) -> str:
    """``pyproject.toml`` with ``[project] version`` set to ``version``."""
    match = _version_in(pyproject, PROJECT_TABLE, "pyproject.toml's [project]")
    return pyproject[: match.start(1)] + version + pyproject[match.end(1) :]


def project_version(pyproject: str) -> str:
    """``[project] version`` of ``pyproject.toml``."""
    return _version_in(pyproject, PROJECT_TABLE, "pyproject.toml's [project]").group(1)


def set_lock_version(lock: str, version: str) -> str:
    """``uv.lock`` with the root package's recorded version set to ``version``.

    uv records the workspace root's static version, so a release that bumps ``pyproject.toml``
    alone leaves a lock that ``uv lock --check`` (and every ``--locked`` target) refuses.
    """
    match = _version_in(lock, LOCK_ROOT, "uv.lock's ppma package")
    return lock[: match.start(1)] + version + lock[match.end(1) :]


def _attempt(job: dict[str, Any]) -> int:
    """The attempt ``job`` ran in (1 when the API omits it, as the offline tests do)."""
    attempt = job.get("run_attempt")
    return attempt if isinstance(attempt, int) else 1


def _newest_jobs(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One job per name, from the newest attempt that ran it (#1316).

    ``jobs`` read with ``?filter=all`` holds every attempt of the run; "Re-run failed jobs" then
    appends the re-run jobs after the first attempt's, so a name's later entry is its newer one.
    """
    newest: dict[str, tuple[int, dict[str, Any]]] = {}
    for job in jobs:
        name = str(job.get("name"))
        if name not in newest or _attempt(job) >= newest[name][0]:
            newest[name] = (_attempt(job), job)
    return [job for _, job in newest.values()]


def proved(jobs: list[dict[str, Any]]) -> bool:
    """Whether a Nightly run's jobs ran the soak and the live tests and both passed.

    ``jobs`` may span attempts (``?filter=all``): each job counts from the newest attempt that
    ran it, so a "Re-run failed jobs" of the ``tag`` job alone keeps the proof the first attempt
    produced, and a re-run that failed the soak is not masked by the earlier green one (#1316).
    """
    steps = {
        str(step.get("name")): step.get("conclusion")
        for job in _newest_jobs(jobs)
        for step in job.get("steps") or []
    }
    return all(steps.get(name) == "success" for name in PROOF_STEPS)


@dataclass(frozen=True)
class Candidate:
    """A proved ``main`` commit and the Nightly run that proved it."""

    sha: str
    run_url: str
    run_at: str
    jobs: tuple[tuple[str, str], ...]


class IncompleteComparison(Exception):
    """The compare API listed fewer commits than it reported ahead (#1269 F2)."""


@dataclass(frozen=True)
class Frozen:
    """Tuesday's frozen candidate: its tag, the commit it names and its input digest."""

    ref: str
    sha: str
    digest: str
    day: date


Evidence = Callable[
    [Frozen],
    tuple[list[dict[str, Any]], dict[str, Any] | None]
    | tuple[list[dict[str, Any]], dict[str, Any] | None, list[dict[str, Any]]]
    | tuple[
        list[dict[str, Any]],
        dict[str, Any] | None,
        list[dict[str, Any]],
        list[dict[str, Any]],
    ],
]
"""The candidate's matrix rows, manual sign-off and (optionally) the artifact provenance."""


def _artifact_bytes(gh: GitHub, url: str) -> bytes:
    """An artifact archive; the token is dropped when GitHub redirects to its download host."""

    class _NoTokenBesides(urllib.request.HTTPRedirectHandler):
        def redirect_request(
            self,
            req: urllib.request.Request,
            fp: Any,
            code: int,
            msg: str,
            headers: Any,
            newurl: str,
        ) -> urllib.request.Request | None:
            moved = super().redirect_request(req, fp, code, msg, headers, newurl)
            if moved is not None and urllib.parse.urlsplit(newurl).hostname != "api.github.com":
                moved.remove_header("Authorization")
            return moved

    request = urllib.request.Request(url)
    request.add_header("Authorization", f"Bearer {gh.token}")
    request.add_header("Accept", "application/vnd.github+json")
    with urllib.request.build_opener(_NoTokenBesides).open(request, timeout=60) as response:
        return bytes(response.read())


def collected_evidence(
    frozen: Frozen, *, report_sink: Callable[[Any], None] | None = None
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]]]:
    """The authenticated evidence that releases ``frozen`` (#1288, #1284).

    ``ci_cadence.release_evidence`` accepts only rows authenticated from the Actions API for this
    candidate's SHA and manifest digest, plus an authenticated manual sign-off.
    ``scripts/ci_release_evidence`` reads both from artifacts whose bytes match the digest the API
    reported and judges them with the checked-in matrix; the manifest is read at the frozen SHA,
    never at this run's head. Anything missing, stale or unauthenticated reports no evidence, so
    the release stays BLOCKED -- fail-closed, never a release on partial evidence.

    The fourth element names every artifact whose digest was accepted and the trusted run behind
    it, which is what the candidate's durable checkpoint manifest pins (#2100).
    """
    provenance: list[dict[str, Any]] = []
    try:
        gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
        document = Release(gh).file(MATRIX_PATH, frozen.sha)
        if document is None:
            return [], None, [], []
        listed = gh.pages("/actions/artifacts?per_page=100", key="artifacts")
        rows, signoff = ci_release_evidence.collect(
            frozen_sha=frozen.sha,
            frozen_digest=frozen.digest,
            frozen_day=frozen.day,
            manifest=json.loads(document),
            listed=listed,
            fetch=lambda url: _artifact_bytes(gh, url),
            run_metadata=lambda run_id: gh.call("GET", f"/actions/runs/{run_id}"),
            report_sink=report_sink,
            provenance_sink=provenance.append,
        )
        sec = ci_release_evidence.collect_secondary_receipts(
            frozen_sha=frozen.sha,
            listed=listed,
            fetch=lambda url: _artifact_bytes(gh, url),
            run_metadata=lambda run_id: gh.call("GET", f"/actions/runs/{run_id}"),
        )
        return rows, signoff, sec, provenance
    except (KeyError, OSError, ValueError, urllib.error.URLError):
        return [], None, [], []


def evidence_decision(frozen: Frozen, evidence: Any) -> ci_cadence.Decision:
    """The release-evidence verdict for ``frozen``, for ``prepare`` and for ``publish``."""
    return decision_from(frozen, evidence(frozen))


def decision_from(frozen: Frozen, collected: Any) -> ci_cadence.Decision:
    """The release-evidence verdict for evidence that was already collected."""
    rows, signoff = collected[0], collected[1]
    secondary = collected[2] if len(collected) > 2 else None
    return ci_cadence.release_evidence(
        frozen=ci_cadence.Decision(
            "PASS", f"frozen as {frozen.ref}", frozen.sha, CANDIDATE_REF, frozen.digest
        ),
        release_parent_sha=frozen.sha,
        manifest_digest=frozen.digest,
        required_rows=rows,
        manual_signoff=signoff,
        policy_approved=RELEASE_POLICY,
        secondary_receipts=secondary,
    )


class Release:
    """The API calls of both commands, on one repository."""

    def __init__(self, gh: GitHub) -> None:
        self.gh = gh

    def file(self, path: str, ref: str) -> str | None:
        """``path`` at ``ref`` (``None`` when it does not exist there)."""
        try:
            data = self.gh.call("GET", f"/contents/{path}?ref={ref}")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise
        return base64.b64decode(data["content"]).decode("utf-8")

    def tags(self) -> dict[str, str]:
        """Every ``ppma-v*`` tag and the commit it names."""
        refs = self.gh.call("GET", f"/git/matching-refs/tags/{TAG_PREFIX}") or []
        return {
            str(ref["ref"]).removeprefix("refs/tags/"): str(ref["object"]["sha"]) for ref in refs
        }

    def _proved(self, runs: list[dict[str, Any]]) -> Candidate | None:
        """The first run of ``runs`` whose soak and live tests ran and passed."""
        for run in runs:
            # Every attempt: a re-run of only a failed job keeps the proof in an older one.
            jobs = self.gh.pages(f"/actions/runs/{run['id']}/jobs?filter=all", key="jobs", limit=1)
            if proved(jobs):
                return Candidate(
                    str(run["head_sha"]),
                    str(run.get("html_url") or ""),
                    str(run.get("created_at") or ""),
                    tuple(
                        (str(j.get("name")), str(j.get("conclusion"))) for j in _newest_jobs(jobs)
                    ),
                )
        return None

    def nightly(self, sha: str) -> Candidate | None:
        """The proved Nightly run of ``sha`` (``None`` when a run of it ran no full proof)."""
        path = f"/actions/workflows/{NIGHTLY}/runs?head_sha={sha}&status=success"
        return self._proved(self.gh.pages(path, key="workflow_runs", limit=1))

    def candidates(self) -> list[tuple[str, str]]:
        """Every ``biweekly-candidate-YYYY-MM-DD`` tag as ``(day, name)``, oldest first."""
        refs = self.gh.call("GET", f"/git/matching-refs/tags/{CANDIDATE_PREFIX}") or []
        found = []
        for ref in refs:
            name = str(ref["ref"]).removeprefix("refs/tags/")
            match = CANDIDATE_TAG.fullmatch(name)
            if match is not None:
                found.append((match.group(1), name))
        return sorted(found)

    def frozen_of(self, sha: str) -> Frozen | None:
        """The freeze that names ``sha``, from the newest candidate tag, or ``None``.

        The tag is annotated and its message is the canonical manifest, so the cutoff and the
        seven pinned inputs are read from the ref alone, and the digest is recomputed from those
        bytes rather than trusted (#1284). A later ``main`` merge cannot alter them.
        """
        for day, name in reversed(self.candidates()):
            read = read_candidate(self.gh, name)
            if read is None:
                raise ValueError(f"{name} is listed but absent (a concurrent delete)")
            if read[0] == sha:
                return Frozen(name, read[0], read[1], date.fromisoformat(day))
        return None

    def frozen_candidate(self) -> Frozen | None:
        """The newest frozen candidate, whatever commit it names (``None`` before the first)."""
        names = self.candidates()
        if not names:
            return None
        day, name = names[-1]
        read = read_candidate(self.gh, name)
        if read is None:
            raise ValueError(f"{name} is listed but absent (a concurrent delete)")
        return Frozen(name, read[0], read[1], date.fromisoformat(day))

    def commits_since(self, tag_sha: str | None, sha: str) -> list[dict[str, Any]] | None:
        """The commits ``sha`` adds to ``tag_sha`` (``None`` when it adds nothing).

        Paged: an unpaged comparison lists at most 250 commits, fewer than two weeks of ``main``.
        The pages are checked against the compare's ``ahead_by``, and must list ``sha`` itself; a
        truncated list, or one without its head, raises instead of yielding a short ``devN``
        (#1269 F2, #1339).
        """
        if tag_sha is None:
            return []
        path = f"/compare/{tag_sha}...{sha}"
        data = self.gh.call("GET", f"{path}?per_page=1") or {}
        if data.get("status") not in ("ahead", "diverged"):
            return None
        ahead_by = data.get("ahead_by")
        commits = self.gh.pages(path, key="commits", limit=100)
        if not isinstance(ahead_by, int) or len(commits) != ahead_by:
            raise IncompleteComparison(
                f"the compare listed {len(commits)} commits but reported {ahead_by} ahead"
            )
        if not any(c.get("sha") == sha for c in commits):
            raise IncompleteComparison(f"the compare does not list its head {sha[:12]}")
        return commits

    def open_release_pull(self) -> dict[str, Any] | None:
        """The open release PR: a ``release-pr/`` branch of this repository, never a fork's."""
        for pull in self.gh.pages(f"/pulls?state=open&base={BASE}"):
            repo = str(((pull["head"].get("repo") or {}).get("full_name")) or "")
            if str(pull["head"]["ref"]).startswith(BRANCH_PREFIX) and repo == self.gh.repo:
                return pull
        return None

    def commit(self, parent: str, files: dict[str, str], message: str) -> str:
        """A commit on ``parent`` that sets ``files``; returns its sha."""
        tree = self.gh.call("GET", f"/git/commits/{parent}")["tree"]["sha"]
        entries = []
        for path, content in files.items():
            blob = self.gh.call("POST", "/git/blobs", {"content": content, "encoding": "utf-8"})
            entries.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        new_tree = self.gh.call("POST", "/git/trees", {"base_tree": tree, "tree": entries})
        made = self.gh.call(
            "POST",
            "/git/commits",
            {"message": message, "tree": new_tree["sha"], "parents": [parent]},
        )
        return str(made["sha"])

    def point(self, branch: str, sha: str) -> None:
        """Create ``branch`` at ``sha``, or move it there."""
        try:
            self.gh.call("PATCH", f"/git/refs/heads/{branch}", {"sha": sha, "force": True})
        except urllib.error.HTTPError as exc:
            if exc.code not in (404, 422):
                raise
            self.gh.call("POST", "/git/refs", {"ref": f"refs/heads/{branch}", "sha": sha})

    def owed_issue(self, text: str | None, title: str = "the release is blocked") -> None:
        """Open or update the "release owed" issue with ``text``, or close it (``None``)."""
        issues = [
            i
            for i in self.gh.pages("/issues?state=open")
            if "pull_request" not in i and OWED_MARK in str(i.get("body") or "")
        ]
        if text is None:
            for issue in issues:
                self.gh.call("PATCH", f"/issues/{issue['number']}", {"state": "closed"})
            return
        body = f"{text}\n\nPart of {ISSUE}.\n\n{OWED_MARK}"
        if issues:
            self.gh.call("PATCH", f"/issues/{issues[0]['number']}", {"body": body})
        else:
            self.gh.call(
                "POST",
                "/issues",
                {"title": f"Stable release owed: {title}", "body": body},
            )


Upgrade = Callable[[str | None, str, str], ci_upgrade.Result]
"""The upgrade test: (previous tag or ``None``, candidate sha, release version) → its result."""


def pr_body(
    candidate: Candidate,
    version: str,
    body: str,
    upgraded: ci_upgrade.Result,
    frozen: Frozen,
    checkpoint: Mapping[str, Any] | None = None,
) -> str:
    """The release PR's description: what it releases and the evidence."""
    jobs = "\n".join(f"- `{name}`: {conclusion}" for name, conclusion in candidate.jobs)
    durable = (
        ""
        if checkpoint is None
        else (
            f"\n\nThe candidate's durable checkpoint manifest is published as "
            f"`{checkpoint['asset']}` with digest `{checkpoint['manifest_sha256']}`; it verifies "
            f"offline, months after the artifacts expire: "
            f"`python -m scripts.ci_checkpoint verify {frozen.ref}`."
        )
    )
    return (
        f"Part of {ISSUE}\n\n"
        f"Releases `{TAG_PREFIX}{version}` (ADR-0021 Amendment 4). The head is the candidate "
        f"`{candidate.sha[:12]}` plus one commit that sets the version and dates the CHANGELOG.\n"
        f"The candidate is Tuesday's freeze `{frozen.ref}` (inputs `{frozen.digest}`), with the "
        f"full matrix and the manual sign-off in (ADR-0021 Amendment 16, #1284).\n"
        f"It merges once `merge-gate` is green (tier 1 and a clean review; ADR-0021 Amendment 6), "
        f"and the release job then tags this head. `{LABEL}` keeps it on this candidate; `pr/hold` "
        f"stops it.{durable}\n\n### Evidence\n\nNightly run {candidate.run_url} "
        f"({candidate.run_at}), with the soak and the live tests run:\n\n{jobs}\n\n"
        f"{upgraded.evidence()}\n\n### Changes\n\n{body}"
    )


def prepare(
    rel: Release,
    today: date,
    *,
    force: bool,
    dry_run: bool,
    upgrade: Upgrade,
    evidence: Evidence,
    checkpoint: Callable[..., dict[str, Any]] = ci_release_checkpoint.publish,
) -> str:
    """Open or move the release PR when a release is owed; returns what it did."""
    changelog = rel.file("CHANGELOG.md", BASE) or ""
    day = owed(today, changelog, force=force)
    if day is None:
        return f"prepare: nothing owed ({today.isoformat()})"
    open_pull = rel.open_release_pull()
    if open_pull is not None and LABEL in {label["name"] for label in open_pull["labels"]}:
        return f"prepare: #{open_pull['number']} carries `{LABEL}`; left as it is"
    try:
        frozen = rel.frozen_candidate()
    except ValueError as exc:
        if not dry_run:
            rel.owed_issue(
                f"A stable release is owed since {day.isoformat()}, but the newest "
                f"`{CANDIDATE_PREFIX}*` tag does not carry a canonical frozen candidate: {exc}. "
                "A release names a frozen candidate only (ADR-0021 Amendment 16, #1284). The "
                "release job tries again every day.",
                title="the frozen candidate is unreadable",
            )
        return (
            "prepare: the frozen candidate is unreadable; "
            f"{'would open' if dry_run else 'opened'} the issue"
        )
    last = last_release_date(changelog)
    if frozen is None or frozen.day > day or (last is not None and frozen.day <= last):
        if frozen is not None and frozen.day > day:
            stale = f" (the newest, `{frozen.ref}`, was frozen after the owed release day `{day}`)"
        elif frozen is not None:
            stale = f" (the newest, `{frozen.ref}`, was frozen on or before `{last}`)"
        else:
            stale = ""
        if not dry_run:
            rel.owed_issue(
                f"A stable release is owed since {day.isoformat()}, but no "
                f"`{CANDIDATE_PREFIX}YYYY-MM-DD` tag froze a candidate for this cycle{stale}. A "
                "release names Tuesday's frozen candidate only (ADR-0021 Amendment 16, #1284); "
                "the release job tries again every day.",
                title="no frozen candidate",
            )
        return (
            "prepare: no frozen candidate for this cycle; "
            f"{'would open' if dry_run else 'opened'} the issue"
        )
    collected = evidence(frozen)
    decision = decision_from(frozen, collected)
    print(f"release evidence: {decision.state}: {decision.reason}")
    if decision.state != "PASS" or decision.sha != frozen.sha:
        if not dry_run:
            rel.owed_issue(
                f"A stable release is owed since {day.isoformat()}, and `{frozen.ref}` froze "
                f"`{frozen.sha[:12]}`, but the release evidence is {decision.state}: "
                f"{decision.reason}. No release PR is opened and nothing is tagged until the "
                "matrix and the manual sign-off for this candidate are in (ADR-0021 Amendment "
                "16, #1284/#1288). The release job tries again every day.",
                title=f"release evidence {decision.state}",
            )
        return (
            f"prepare: {frozen.sha[:7]} {decision.state}: {decision.reason}; "
            f"{'would open' if dry_run else 'opened'} the issue"
        )
    found = rel.nightly(frozen.sha)
    if found is None:
        if not dry_run:
            rel.owed_issue(
                f"A stable release is owed since {day.isoformat()}, and `{frozen.ref}` froze "
                f"`{frozen.sha[:12]}`, but no successful Nightly run of that commit ran the soak "
                "and the live tests. A frozen candidate is a proved one; the release job tries "
                "again every day.",
                title="the frozen candidate has no proved Nightly",
            )
        return (
            f"prepare: {frozen.sha[:7]} has no proved Nightly; "
            f"{'would open' if dry_run else 'opened'} the issue"
        )
    if open_pull is not None:
        head = rel.gh.call("GET", f"/git/commits/{open_pull['head']['sha']}")
        if [p["sha"] for p in head.get("parents") or []] == [found.sha]:
            return f"prepare: #{open_pull['number']} is already on {found.sha[:7]}"
    tags = rel.tags()
    newest = max(stable(list(tags)), default=None)
    newest_sha = tags.get(TAG_PREFIX + _text(newest)) if newest else None
    latest = f"{TAG_PREFIX}{_text(newest or (0, 0, 0))}"
    try:
        commits = rel.commits_since(newest_sha, found.sha)
    except IncompleteComparison as exc:
        if not dry_run:
            rel.owed_issue(
                f"A stable release is owed since {day.isoformat()}, but the comparison from "
                f"`{latest}` to the frozen candidate `{found.sha[:12]}` "
                f"(Nightly {found.run_url}) was incomplete: {exc}. The release notes' build "
                "range cannot be trusted, so the release job tries again every day.",
                title="the compare was truncated",
            )
        return (
            f"prepare: {found.sha[:7]}: comparison from {latest} incomplete; "
            f"{'would open' if dry_run else 'opened'} the issue"
        )
    if commits is None:
        if not dry_run:
            rel.owed_issue(
                f"A stable release is owed since {day.isoformat()}, but the frozen candidate "
                f"`{found.sha[:12]}` (Nightly {found.run_url}) adds nothing to `{latest}`: it is "
                "the last release or an ancestor of it. The release job tries again every day."
            )
        return f"prepare: {found.sha[:7]} adds nothing to {latest}; opened the issue"
    pyproject = rel.file("pyproject.toml", found.sha)
    if pyproject is None:
        raise ValueError(f"no pyproject.toml at {found.sha}")
    version = next_version(list(tags), project_version(pyproject))
    nightlies = nightlies_in(tags, newest, {str(c.get("sha")) for c in commits} | {found.sha})
    tagged = bool(nightlies_in(tags, newest, {found.sha}))
    builds = build_range(newest, first_parent_count(commits, found.sha), nightlies, tagged=tagged)
    body = section_body(pull_titles(commits), first=newest is None, builds=builds)
    files = {
        "pyproject.toml": set_version(pyproject, version),
        "CHANGELOG.md": add_section(rel.file("CHANGELOG.md", found.sha), version, today, body),
    }
    lock = rel.file("uv.lock", found.sha)
    if lock is not None:
        files["uv.lock"] = set_lock_version(lock, version)
    branch = f"{BRANCH_PREFIX}{TAG_PREFIX}{version}"
    title = f"{RELEASE_TITLE}{TAG_PREFIX}{version}"
    previous = TAG_PREFIX + _text(newest) if newest else None
    if dry_run:
        return f"prepare: would test the upgrade from {previous}, open {branch} on {found.sha[:7]}"
    upgraded = upgrade(previous, found.sha, version)
    print(upgraded.evidence())
    if not upgraded.ok:
        rel.owed_issue(
            f"A stable release is owed since {day.isoformat()}, but the candidate "
            f"`{found.sha[:12]}` (Nightly {found.run_url}) failed the upgrade test from "
            f"`{previous}`. An open release PR is left as it is. The release job tries again "
            f"every day.\n\n{upgraded.evidence()}",
            title="the candidate failed the upgrade test",
        )
        return f"prepare: {found.sha[:7]} failed the upgrade test from {previous}; opened the issue"
    # #2100: the candidate's evidence expires with its 30-day artifacts, so the release PR is
    # opened only beside a durable manifest of what the freeze proved. Publishing one is not a
    # gate on its own -- `publish` re-verifies it before it tags -- but a candidate whose manifest
    # cannot be built (no authenticated run, no recorded environment) is not released at all.
    try:
        manifest = checkpoint(
            rel.gh,
            frozen=frozen,
            version=version,
            signoff=collected[1],
            rows=collected[0],
            provenance=collected[3] if len(collected) > 3 else [],
            out=Path(tempfile.gettempdir(), f"{frozen.ref}.json"),
        )
    except (ValueError, RuntimeError) as exc:
        rel.owed_issue(
            f"A stable release is owed since {day.isoformat()}, and `{frozen.ref}` froze "
            f"`{frozen.sha[:12]}`, but its durable checkpoint manifest cannot be published: "
            f"{' '.join(str(exc).split())[:300]}. A release names a candidate whose evidence can "
            "be re-verified after the artifacts expire (#2100); no release PR is opened and "
            "nothing is tagged. The release job tries again every day.",
            title="the candidate has no durable checkpoint manifest",
        )
        return (
            f"prepare: {found.sha[:7]} checkpoint manifest failed: "
            f"{' '.join(str(exc).split())[:160]}; opened the issue"
        )
    print(
        f"checkpoint manifest: {manifest['asset']} sha256={manifest['manifest_sha256']} "
        f"({manifest['verdict']})"
    )
    sha = rel.commit(found.sha, files, f"{title}\n\nThe stable release of {today.isoformat()}.")
    if open_pull is not None and open_pull["head"]["ref"] != branch:
        rel.gh.call("PATCH", f"/pulls/{open_pull['number']}", {"state": "closed"})
        open_pull = None
    rel.point(branch, sha)
    description = pr_body(found, version, body, upgraded, frozen, manifest)
    if open_pull is None:
        made = rel.gh.call(
            "POST", "/pulls", {"title": title, "head": branch, "base": BASE, "body": description}
        )
        number = made["number"]
    else:
        number = open_pull["number"]
        rel.gh.call("PATCH", f"/pulls/{number}", {"title": title, "body": description})
    rel.owed_issue(None)
    return f"prepare: #{number} releases {TAG_PREFIX}{version} on {found.sha[:7]}"


def release_head(rel: Release, tag: str) -> str | None:
    """The head of the merged release PR for ``tag``, or ``None`` when none was merged."""
    branch = f"{BRANCH_PREFIX}{tag}"
    owner = rel.gh.repo.split("/", 1)[0]
    for pull in rel.gh.pages(f"/pulls?state=closed&base={BASE}&head={owner}:{branch}"):
        if pull.get("merged_at"):
            head = str((pull.get("head") or {}).get("sha") or "")
            if not head:
                raise ValueError(f"merged release PR for {tag} has no head SHA")
            return head
    return None


def publish(
    rel: Release,
    *,
    dry_run: bool,
    evidence: Evidence = collected_evidence,
    checkpoint: Callable[..., Any] = ci_release_checkpoint.verify,
) -> str:
    """Tag and release ``main``'s version when it is untagged; returns what it did."""
    pyproject = rel.file("pyproject.toml", BASE) or ""
    version = project_version(pyproject)
    tag = TAG_PREFIX + version
    tags = rel.tags()
    if tag in tags or parse_version(version) == (0, 0, 0):
        return f"publish: {tag} has nothing to release"
    if parse_version(version)[2] != 0:
        raise ValueError(f"{version} is no stable version: stable means X.Y.0 (Amendment 14)")
    versions = released(list(tags))
    if versions and parse_version(version) <= versions[-1]:
        raise ValueError(f"{version} is not newer than {TAG_PREFIX}{_text(versions[-1])}")
    body = notes(rel.file("CHANGELOG.md", BASE) or "", version)
    target = release_head(rel, tag)
    if target is None:
        raise ValueError(f"{tag} has no merged release PR; refusing to publish")
    parents = rel.gh.call("GET", f"/git/commits/{target}").get("parents") or []
    if len(parents) != 1:
        raise ValueError(
            f"{tag}'s release PR is not a frozen candidate plus one commit; refusing to publish"
        )
    frozen = rel.frozen_of(str(parents[0].get("sha")))
    if frozen is None:
        raise ValueError(
            f"{tag}'s release PR is not a frozen candidate plus one commit; refusing to publish"
        )
    # Being a merged release PR is not enough: the tag cannot be taken back, so it names a
    # candidate whose matrix and manual sign-off are in -- the gate `prepare` opened it on. A
    # hand-made `release-pr/` branch, or one pinned `ready` past that gate, is refused here too.
    decision = evidence_decision(frozen, evidence)
    print(f"release evidence: {decision.state}: {decision.reason}")
    if decision.state != "PASS" or decision.sha != frozen.sha:
        raise ValueError(f"{tag} is blocked: release evidence {decision.state}: {decision.reason}")
    # #2100: a candidate's evidence outlives its artifacts only through its checkpoint manifest.
    # The tag cannot be taken back, so `prepare` publishes that manifest and this re-verifies it,
    # offline against the tag's own tree, before anything is tagged: a checkpoint whose evidence
    # is missing, expired, or was never authenticated is refused here.
    manifest = checkpoint(rel.gh, tag=frozen.ref)
    print(f"checkpoint manifest: {manifest.state}: {manifest.reason}")
    if manifest.state != "VERIFIED":
        raise ValueError(
            f"{tag} is blocked: checkpoint {manifest.state}: {manifest.reason} ({frozen.ref})"
        )
    if dry_run:
        return f"publish: would tag {tag} at {target[:7]}"
    rel.gh.call(
        "POST",
        "/releases",
        {"tag_name": tag, "target_commitish": target, "name": tag, "body": body},
    )
    return f"publish: released {tag} at {target[:7]}"


def main(argv: list[str] | None = None) -> int:
    """Entry point for ``release-ppma.yml``."""
    parser = argparse.ArgumentParser(prog="ci_release", description="stable PPMA releases")
    parser.add_argument("command", choices=("prepare", "publish"))
    parser.add_argument("--force", action="store_true", help="prepare: a release is owed today")
    parser.add_argument("--dry-run", action="store_true", help="read only, write nothing")
    args = parser.parse_args(argv)
    gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    rel = Release(gh)
    try:
        if args.command == "publish":
            print(publish(rel, dry_run=args.dry_run))
        else:
            today = datetime.now(UTC).astimezone(LOCAL).date()

            def upgrade(previous: str | None, sha: str, version: str) -> ci_upgrade.Result:
                return ci_upgrade.run(gh.repo, gh.token, previous, sha, version, api=API)

            print(
                prepare(
                    rel,
                    today,
                    force=args.force,
                    dry_run=args.dry_run,
                    upgrade=upgrade,
                    evidence=collected_evidence,
                )
            )
    except (ValueError, urllib.error.HTTPError) as exc:
        print(f"::error::{args.command}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
