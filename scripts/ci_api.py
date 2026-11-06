"""Tier 1's git data through the REST API, so no tier-1 job fetches git from github.com (#518).

hp-laptop's ``ppma-ci`` runners often reach api.github.com and codeload.github.com while
github.com itself times out (#342, #499). The tree comes from the API tarball (an inline step in
``ci.yml`` and ``hygiene.yml``, before this script exists in the workspace); this script fetches
the rest. Standard library only. Each request has a 30 s timeout and up to 5 attempts.

Subcommands:
- ``contract-tags --head SHA --out DIR``: the ``contracts-v*`` tags merged into ``SHA``
  (``merged.txt``), those pointing at it (``points_at.txt``) and the chosen base tag's
  ``contracts/generated/openapi.json`` (``<tag>.openapi.json``), for
  ``contracts/scripts/breaking.py --tags-dir DIR``;
- ``hygiene --pr N``: offline PR rules with API-sourced paths, issue labels and current-HEAD
  maintainer approvals; never trusts PR body claims of issue type or review authority;
- ``pr-added --pr N --out DIR``: the lines each non-merge commit of the PR adds, as
  ``DIR/<sha>/<path>``, for ``gitleaks dir`` (what ``gitleaks git --log-opts=--no-merges``
  scans: added lines, per commit, with their paths).

Environment: ``GH_TOKEN`` (the job's read-only token), ``GITHUB_REPOSITORY``, ``GITHUB_API_URL``.
"""

from __future__ import annotations

import argparse
import http.client
import importlib.util
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Any, Protocol

TAG_PREFIX = "contracts-v"
OPENAPI_PATH = "contracts/generated/openapi.json"
ATTEMPTS = 5
TIMEOUT_S = 30
PER_PAGE = 100
PATCH = "application/vnd.github.patch"
MAX_COMMIT_FILES = 3000  # the most files GitHub lists for one commit
TOO_LARGE = (406, 422)  # GitHub refuses a diff or patch it considers too large
# A PR read in the seconds after its creation or a body edit can come back with
# an empty body while GitHub serves the write's in-flight generation (#2316).
# An empty read must never be what hygiene certifies: re-read with growing
# delays to outlast the observed minutes-scale window, then fall back to the
# workflow event's payload body rather than certifying empty. A genuinely
# body-less PR still fails the same checks.
PULL_SETTLE_DELAYS = (3.0, 6.0, 12.0, 24.0)

_COMMIT = re.compile(r"^From ([0-9a-f]{40}) ")
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_ESCAPES = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}
_NEXT = re.compile(r'<([^>]+)>;\s*rel="next"')


class ApiError(Exception):
    """A request that failed for good; ``status`` is the HTTP status, 0 for a network failure."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class Api:
    """A small read-only REST client with bounded timeouts and retries."""

    def __init__(self, token: str, repo: str, base: str = "https://api.github.com") -> None:
        self.token = token
        self.repo = repo
        self.base = base.rstrip("/")

    def get(self, path: str, accept: str = "application/vnd.github+json") -> tuple[bytes, str]:
        """GET ``path`` (relative to the repo, or a full URL); body and the ``Link`` header."""
        url = path if path.startswith("https://") else f"{self.base}/repos/{self.repo}{path}"
        request = urllib.request.Request(url)
        request.add_header("Accept", accept)
        request.add_header("Authorization", f"Bearer {self.token}")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        for attempt in range(1, ATTEMPTS + 1):
            try:
                with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
                    return response.read(), response.headers.get("Link") or ""
            except urllib.error.HTTPError as exc:
                if (exc.code < 500 and exc.code != 429) or attempt == ATTEMPTS:
                    detail = exc.read().decode("utf-8", "replace")[:300]
                    raise ApiError(f"GET {url}: HTTP {exc.code}: {detail}", exc.code) from exc
            except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
                if attempt == ATTEMPTS:
                    raise ApiError(f"GET {url}: {exc}") from exc
            time.sleep(2**attempt)
        raise AssertionError("unreachable")

    def json(self, path: str) -> Any:
        """GET a JSON document."""
        return json.loads(self.get(path)[0])

    def pages(self, path: str) -> list[Any]:
        """GET every page of a JSON list."""
        sep = "&" if "?" in path else "?"
        url: str | None = f"{path}{sep}per_page={PER_PAGE}"
        items: list[Any] = []
        while url:
            body, link = self.get(url)
            items.extend(json.loads(body))
            found = _NEXT.search(link)
            url = found.group(1) if found else None
        return items


def _load(relative: str) -> Any:
    """A repo script as its own module, under a name no ``import`` of it uses."""
    path = Path(__file__).resolve().parent.parent / relative
    name = f"_ci_api_{path.stem}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"ci_api: cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up while the class is built
    spec.loader.exec_module(module)
    return module


def contract_tags(api: Api, head: str, out: Path) -> None:
    """Write what ``breaking.py --tags-dir`` reads, as ``git tag --merged/--points-at`` would.

    Only the base tag ``breaking.py`` will choose gets its ``openapi.json``.
    """
    out.mkdir(parents=True, exist_ok=True)
    refs = api.json(f"/git/matching-refs/tags/{TAG_PREFIX}")
    merged: list[str] = []
    points_at: list[str] = []
    for ref in refs:
        tag = ref["ref"].removeprefix("refs/tags/")
        status = api.json(f"/compare/{urllib.parse.quote(tag, safe='')}...{head}")["status"]
        if status in ("ahead", "identical"):  # reachable from head
            merged.append(tag)
        if status == "identical":
            points_at.append(tag)
    (out / "merged.txt").write_text("".join(f"{t}\n" for t in merged), encoding="utf-8")
    (out / "points_at.txt").write_text("".join(f"{t}\n" for t in points_at), encoding="utf-8")
    base = _load("contracts/scripts/breaking.py").select_previous_tag(merged, points_at)
    if base is not None:
        quoted = urllib.parse.quote(base, safe="")
        body, _ = api.get(
            f"/contents/{OPENAPI_PATH}?ref={quoted}", accept="application/vnd.github.raw"
        )
        (out / f"{base}.openapi.json").write_bytes(body)
    print(f"ci_api: {TAG_PREFIX}* merged into {head}: {' '.join(merged) or 'none'}; base {base}")


def git_unquote(name: str) -> str:
    """Undo git's C-style quoting of a diff path (``"b/caf\\303\\251.py"`` -> ``b/café.py``).

    git quotes a path with non-ASCII bytes, a tab, a quote or a backslash (``core.quotePath``);
    an unquoted name is returned as is.
    """
    if len(name) < 2 or not (name.startswith('"') and name.endswith('"')):
        return name
    body = name[1:-1].encode("utf-8")
    out = bytearray()
    i = 0
    while i < len(body):
        char = body[i]
        if char != 0x5C or i + 1 == len(body):  # not a backslash
            out.append(char)
            i += 1
            continue
        octal = body[i + 1 : i + 4]
        if len(octal) == 3 and all(0x30 <= c <= 0x37 for c in octal):  # \ooo, one raw byte
            out.append(int(octal, 8))
            i += 4
            continue
        nxt = chr(body[i + 1])
        out += _ESCAPES.get(nxt, nxt).encode("utf-8")
        i += 2
    return out.decode("utf-8", "replace")


def added_lines(patch: str) -> dict[tuple[str, str], list[str]]:
    """``(commit, path) -> added lines`` of a ``git format-patch`` series (a PR's ``.patch``).

    Lines are split on ``\\n`` only, as git writes them. Hunks are read by their
    ``@@ -a,b +c,d @@`` line counts, and file headers count only after a ``diff --git`` line, so
    no added line is taken for a header. A hunk also ends at any line that cannot be a hunk
    line (a ``diff --git`` or ``From <sha>``), so headers written into a commit message cannot
    swallow the real diff that follows. Quoted paths are decoded. Removed and context lines are
    left out, and a deletion (``+++ /dev/null``) or a binary file adds nothing, as in
    ``git log -p``.
    """
    found: dict[tuple[str, str], list[str]] = {}
    commit = ""
    path: str | None = None
    in_diff = False  # after a `diff --git` line, before the next commit
    old = new = 0  # lines left in the current hunk
    for line in patch.split("\n"):
        if (old > 0 or new > 0) and (not line or line[0] in " +-\\"):
            if line.startswith("+"):
                new -= 1
                if path is not None:
                    found.setdefault((commit, path), []).append(line[1:])
            elif line.startswith("-"):
                old -= 1
            elif not line.startswith("\\"):  # "\\ No newline at end of file" counts nothing
                old, new = old - 1, new - 1
            continue
        old = new = 0
        start = _COMMIT.match(line)
        hunk = _HUNK.match(line)
        if start:
            commit, path, in_diff = start.group(1), None, False
        elif line.startswith("diff --git "):
            path, in_diff = None, True
        elif in_diff and line.startswith("+++ "):
            target = git_unquote(line[4:].rstrip("\t"))
            path = target[2:] if target.startswith("b/") else None
        elif in_diff and hunk:
            old = int(hunk.group(2) or "1")
            new = int(hunk.group(4) or "1")
    return found


def write_added(found: dict[tuple[str, str], list[str]], out: Path) -> int:
    """Write each commit's added lines under ``out/<sha>/<path>``; the number of files."""
    for (commit, path), lines in found.items():
        parts = PurePosixPath(path).parts
        if not parts or ".." in parts or PurePosixPath(path).is_absolute():
            raise SystemExit(f"ci_api: refusing path {path!r} in {commit}")
        target = out / commit / Path(*parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(found)


def commit_added(api: Api, sha: str) -> dict[tuple[str, str], list[str]]:
    """One commit's added lines: its patch, or per file when GitHub refuses that as too large.

    Per file, a file the commit JSON carries a ``patch`` for gives its added lines; one without
    (too large, or binary) is scanned whole at that commit, which covers every line it adds.
    """
    try:
        body = api.get(f"/commits/{sha}", accept=PATCH)[0]
        return added_lines(body.decode("utf-8", "replace"))
    except ApiError as exc:
        if exc.status not in TOO_LARGE:
            raise
    print(f"ci_api: commit {sha}'s patch is too large; scanning it file by file")
    found: dict[tuple[str, str], list[str]] = {}
    page = 1
    while True:
        files = api.json(f"/commits/{sha}?per_page={PER_PAGE}&page={page}")["files"]
        for f in files:
            if f["status"] == "removed":
                continue
            if "patch" in f:
                header = f"From {sha} x\ndiff --git a/x b/x\n+++ b/{f['filename']}\n"
                found.update(added_lines(header + f["patch"]))
            else:
                blob = api.get(f"/git/blobs/{f['sha']}", accept="application/vnd.github.raw")[0]
                found[(sha, f["filename"])] = blob.decode("utf-8", "replace").split("\n")
        if len(files) < PER_PAGE:
            return found
        if page * PER_PAGE >= MAX_COMMIT_FILES:
            raise SystemExit(
                f"ci_api: commit {sha} changes {MAX_COMMIT_FILES}+ files, more than the API "
                "lists; its secrets cannot all be scanned this way: split the commit"
            )
        page += 1


def pr_added(api: Api, pr: int, out: Path) -> None:
    """Fetch the PR's non-merge commits' patches and write their added lines.

    One request for the whole series; when GitHub refuses it as too large (406/422), one per
    commit (see :func:`commit_added`). ``pulls/N/commits`` lists at most 250 commits, so a PR
    with more fails closed rather than scan part of it.
    """
    total = api.json(f"/pulls/{pr}")["commits"]
    commits = api.pages(f"/pulls/{pr}/commits")
    if len(commits) < total:
        raise SystemExit(
            f"ci_api: PR #{pr} has {total} commits but the API lists {len(commits)}; "
            "its secrets cannot all be scanned this way: split the PR"
        )
    wanted = [c["sha"] for c in commits if len(c["parents"]) < 2]
    try:
        found = added_lines(api.get(f"/pulls/{pr}", accept=PATCH)[0].decode("utf-8", "replace"))
    except ApiError as exc:
        if exc.status not in TOO_LARGE:
            raise
        print(f"ci_api: PR #{pr}'s patch is too large ({exc.status}); fetching per commit")
        found = {}
        for sha in wanted:
            found.update(commit_added(api, sha))
    # A commit that adds no text lines (only deletions, renames or binaries) is legitimately
    # absent; a commit in the patch that is not in the PR means the parse went wrong.
    stray = {commit for commit, _ in found} - set(wanted)
    if stray:
        raise SystemExit(f"ci_api: patch names commits outside PR #{pr}: {sorted(stray)}")
    out.mkdir(parents=True, exist_ok=True)
    files = write_added(found, out)
    print(f"ci_api: PR #{pr}: {len(wanted)} non-merge commit(s), {files} file(s) with added lines")


class HygieneReadApi(Protocol):
    """Read-only API contract required by PR hygiene, including in-memory test fakes."""

    repo: str

    def json(self, path: str) -> Any:
        """Get PR or issue metadata."""

        ...

    def pages(self, path: str) -> list[Any]:
        """Get the complete PR file or review list."""

        ...


def settled_pull(api: HygieneReadApi, pr: int, fallback_body: str | None = None) -> Any:
    """Fetch a PR, re-reading while its body comes back empty (#2316).

    Reads that land in a write's in-flight window (the PR's first minutes, or a
    body edit racing this job) can return an empty body that the next read does
    not; hygiene must never certify that read. The re-reads back off across
    ``PULL_SETTLE_DELAYS`` to outlast the minutes-scale window the incidents
    showed. When every read stays empty but the triggering event carries a
    body, that body is certified instead — never an empty one. A PR that is
    truly body-less still fails the same checks, one settle window later.
    """
    pr_info: Any = None
    reads = 0
    for delay in PULL_SETTLE_DELAYS:
        reads += 1
        pr_info = api.json(f"/pulls/{pr}")
        body = str(pr_info.get("body") or "")
        if body.strip():
            if reads > 1:
                print(f"ci_api: PR #{pr} body settled at {len(body)} char(s) on read {reads}")
            return pr_info
        print(f"ci_api: PR #{pr} body read empty (read {reads}); re-reading in {delay:.0f}s")
        time.sleep(delay)
    reads += 1
    pr_info = api.json(f"/pulls/{pr}")
    body = str(pr_info.get("body") or "")
    if body.strip():
        print(f"ci_api: PR #{pr} body settled at {len(body)} char(s) on read {reads}")
        return pr_info
    if (fallback_body or "").strip():
        print(
            f"ci_api: PR #{pr} body empty after {reads} reads; "
            f"certifying the event payload body ({len(fallback_body or '')} char(s))"
        )
        return {**pr_info, "body": fallback_body}
    print(f"ci_api: PR #{pr} body still empty after {reads} reads")
    return pr_info


def hygiene(
    api: HygieneReadApi,
    pr: int,
    *,
    expected_head_sha: str | None = None,
    expected_base_sha: str | None = None,
    expected_base_ref: str | None = None,
    fallback_body: str | None = None,
) -> int:
    """Bind read-only PR metadata, changed files and reviews to one PR HEAD."""
    ci_hygiene = _load("scripts/ci_hygiene.py")
    metadata = _load("scripts/ci_hygiene_metadata.py")
    # PR-files and PR-reviews endpoints do not accept a commit SHA. Bracket those reads
    # with two PR snapshots, and refuse a mixed generation instead of certifying it.
    # Both snapshots settle: a raw read in a body write's in-flight window must not
    # fail validation with "metadata changed" either (#2316).
    pr_info = settled_pull(api, pr, fallback_body)
    # The payload fallback may stand in for an unreachable body; the closing
    # snapshot falls back only in that case, never substituting a stale event
    # body for a directly-read one.
    used_fallback = bool(fallback_body) and pr_info.get("body") == fallback_body
    head_sha = pr_info["head"]["sha"]
    if expected_head_sha is not None and head_sha != expected_head_sha:
        raise ApiError(
            f"hygiene: PR #{pr} head differs from the workflow event; rerun on current HEAD"
        )
    # The checked-out workflow tree is a synthetic merge of the event HEAD and BASE.
    # HEAD alone is insufficient: main can move while the PR head stays unchanged.
    if expected_base_sha is not None and pr_info["base"].get("sha") != expected_base_sha:
        raise ApiError(f"hygiene: PR #{pr} base differs from the workflow event; rerun")
    if expected_base_ref is not None and pr_info["base"].get("ref") != expected_base_ref:
        raise ApiError(f"hygiene: PR #{pr} target differs from the workflow event; rerun")
    files_info = api.pages(f"/pulls/{pr}/files")
    # GitHub caps PR file-list responses at 3,000 files. An incomplete list can hide
    # a retired/deleted scenario and must never be treated as complete evidence.
    reported_files = pr_info.get("changed_files")
    if type(reported_files) is not int or len(files_info) != reported_files:
        raise ApiError(
            f"hygiene: PR #{pr} changed-file list incomplete: "
            f"{len(files_info)} listed vs {reported_files!r} reported; rerun or split the PR"
        )
    # GitHub also auto-closes issues from merged commit messages. Never scan
    # a partial PR commit collection for the permanent #1370 reservoir.
    commits_info = api.pages(f"/pulls/{pr}/commits")
    reported_commits = pr_info.get("commits")
    if type(reported_commits) is not int or len(commits_info) != reported_commits:
        raise ApiError(
            f"hygiene: PR #{pr} commit list incomplete: "
            f"{len(commits_info)} listed vs {reported_commits!r} reported; split or rerun"
        )
    commit_messages: list[str] = []
    for item in commits_info:
        message = (item.get("commit") or {}).get("message")
        if not isinstance(message, str):
            raise ApiError(f"hygiene: PR #{pr} has a commit without a message")
        commit_messages.append(message)
    statuses = {f["filename"]: f["status"] for f in files_info}
    for file in files_info:
        if file.get("status") == "renamed" and file.get("previous_filename"):
            statuses[file["previous_filename"]] = "removed"
    body = pr_info.get("body") or ""
    closing = ci_hygiene.closing_issues(body, api.repo)
    for source in (pr_info.get("title") or "", *commit_messages):
        closing.update(ci_hygiene.closing_issues(source, api.repo))
    # The protected reservoir is an unconditional error; no label lookup is needed.
    closing.discard(ci_hygiene.PROTECTED_RESERVOIR_ISSUE)
    issue_labels, approved = metadata.gather(
        api,
        closing=closing,
        pr=pr,
        head_sha=head_sha,
        need_approval=ci_hygiene.use_case_action(body) == "not needed",
        api_error=ApiError,
    )
    fresh = settled_pull(api, pr, fallback_body if used_fallback else None)
    if (
        fresh["head"]["sha"] != head_sha
        or fresh.get("changed_files") != reported_files
        or fresh.get("commits") != reported_commits
        or fresh["base"].get("sha") != pr_info["base"].get("sha")
        or fresh["base"]["ref"] != pr_info["base"]["ref"]
        or fresh.get("title") != pr_info.get("title")
        or fresh.get("body") != pr_info.get("body")
    ):
        raise ApiError(
            f"hygiene: PR #{pr} metadata changed during validation; rerun on current HEAD"
        )
    context = ci_hygiene.ScenarioPolicyContext(
        repository=api.repo,
        issue_labels=issue_labels,
        changed_statuses=statuses,
        maintainer_approved=approved,
        protected_sources=(pr_info.get("title") or "", *commit_messages),
    )
    ci_hygiene.changed_files = lambda _base: list(statuses)
    return int(
        ci_hygiene.main(
            [
                "--title",
                pr_info["title"],
                "--body",
                body,
                "--base",
                "origin/" + pr_info["base"]["ref"],
            ],
            scenario_context=context,
        )
    )


def main(argv: list[str] | None = None) -> int:
    """Dispatch a subcommand; 0 on success."""
    parser = argparse.ArgumentParser(prog="ci_api", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    tags = sub.add_parser("contract-tags")
    tags.add_argument("--head", required=True)
    tags.add_argument("--out", type=Path, required=True)
    hyg = sub.add_parser("hygiene")
    hyg.add_argument("--pr", type=int, required=True)
    added = sub.add_parser("pr-added")
    added.add_argument("--pr", type=int, required=True)
    added.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)

    api = Api(
        os.environ["GH_TOKEN"],
        os.environ["GITHUB_REPOSITORY"],
        os.environ.get("GITHUB_API_URL", "https://api.github.com"),
    )
    try:
        if args.cmd == "contract-tags":
            contract_tags(api, args.head, args.out)
        elif args.cmd == "hygiene":
            expected_head_sha = None
            expected_base_sha = None
            expected_base_ref = None
            fallback_body = None
            if os.environ.get("GITHUB_ACTIONS") == "true":
                event_path = os.environ.get("GITHUB_EVENT_PATH")
                if not event_path:
                    raise ApiError("hygiene: missing PR event path in GitHub Actions")
                event = json.loads(Path(event_path).read_text(encoding="utf-8"))
                pr_event = event.get("pull_request") or {}
                if (
                    event.get("number") != args.pr
                    or not pr_event.get("head", {}).get("sha")
                    or not pr_event.get("base", {}).get("sha")
                    or not pr_event.get("base", {}).get("ref")
                ):
                    raise ApiError("hygiene: workflow event PR/head does not match requested PR")
                expected_head_sha = pr_event["head"]["sha"]
                expected_base_sha = pr_event["base"]["sha"]
                expected_base_ref = pr_event["base"]["ref"]
                # When every API read keeps returning an empty body, the event's
                # payload body is certified instead — never the empty read (#2316).
                fallback_body = pr_event.get("body") or None
            return hygiene(
                api,
                args.pr,
                expected_head_sha=expected_head_sha,
                expected_base_sha=expected_base_sha,
                expected_base_ref=expected_base_ref,
                fallback_body=fallback_body,
            )
        else:
            pr_added(api, args.pr, args.out)
    except ApiError as exc:
        print(f"ci_api: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
