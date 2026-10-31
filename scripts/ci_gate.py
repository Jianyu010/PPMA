"""The `ready` label and the merge gate (CI tiers 2 and 4, ADR-0021).

PPMA's own since the health suite retired (#1028).
Runs from ``.github/workflows/gate.yml`` on ``pull_request_target``, so it always comes from
``main``: a PR cannot edit the rules that judge it. Standard library only; it talks to the GitHub
REST API with the workflow's ``GITHUB_TOKEN``.

``guard`` (every gate event) decides whether the scenario gate (tier 3) may run:

- **PR opened**: ``merge-gate`` goes pending on the head, so a green status the commit got in
  another PR does not carry over;
- **new commits** (``synchronize``/``reopened``): a ``ready`` label is removed with a comment (the
  approval must match the code that runs tier 3), and ``merge-gate`` goes pending on the new head;
- **title, body or base edited**: hygiene re-checks them and the squash commit takes its message
  from them, so ``ready`` is removed the same way and ``merge-gate`` goes pending;
- **``ready`` added**: accepted only when the person who added it is a maintainer (repository role
  ``admin`` or ``maintain``), the PR is not a draft, GitHub has computed that it merges into its
  base without conflicts, and every tier-1 check (``REQUIRED_CHECKS``) passed on the head commit.
  Otherwise the label is removed, the reason is commented and the automatic route judges the PR
  (``auto``). Accepted: ``merge-gate`` goes pending and the scenario gate starts;
- **``ready`` removed**: the automatic route judges the PR (``ready`` is optional, ADR-0021
  Amendment 6).

``finish --result success|failure`` (after the scenario gate) posts ``merge-gate`` on the commit
that ran, and only success when ``ready`` is still on, that commit is still the PR's head, every
tier-1 check still passes on it (a re-run may have failed meanwhile), and no other open PR has the
same head.

``revoke`` (``workflow_run``: a tier-1 workflow run on a PR started, or finished without success)
sets ``merge-gate`` on that commit to pending or failure, so a re-run after ``ready`` never leaves
the gate green while it runs, fails or is cancelled.

``auto`` (ADR-0021 Amendment 3 point 1, #440) is the second route to a green ``merge-gate``, with no
label: it posts success when tier 1 passed on the head, the OpenCode review of that head reports no
blocking findings, no unresolved Codex thread carries a P0 or P1, and the PR is open to the route
(not a draft, no ``pr/hold`` label; every path is open to it, CI, ADRs and AGENTS.md §4 included,
ADR-0021 Amendment 6). A review counts
only when ``github-actions[bot]`` posted it with the head's marker while a successful
``pull_request_target`` run of main's ``opencode-review.yml`` for that head was running. Anything
missing keeps the gate pending (fail closed); ``ready`` stays the route a person can always take.
It runs when a tier-1 run or the review finishes (``workflow_run``), when ``pr/hold`` changes or the
PR becomes or stops being a draft, when a PR conversation comment is posted carrying
``EVALUATE_MARKER``, on a manual dispatch from ``main``, and periodically over the PRs it posted
(``--all``). A finding is answered by a conversation comment line beginning ``F2: <fix or reason>``
— at the start of a markdown list item too — or by its resolved/replied thread, but answers are
evidence, not wakes: the author closes an answer round with one summary comment carrying the
marker, and that comment alone re-evaluates at once (ADR-0021 Amendment 21, #2150). Plain answers,
inline replies, edits and deletions do not run trusted main code; the sweep reads them.
A base change makes the earlier tier 1 and review stale until a new push, so ``guard`` sets the
gate of a retargeted PR the automatic route made green to pending at once, and ``auto`` posts
success only when a fresh read shows the head and base it judged. The sweep does not wait for
``mergeable`` (an unknown one still gets every other check, and never success), rotates where it
starts, and stops after ``SWEEP_BUDGET_S``, so it ends inside its job's timeout. When the head has
no review because its review run ended without one (the reviewer could not run, #927), the sweep
re-runs that run, at most until its ``REVIEW_RERUNS``-th attempt (``rerun_review``), and only once
the head's static ``check`` passed: the review's preflight refuses a red one (#1529). The
relevance re-check request (``request_relevance``) waits for the same ``check``, so neither path
spends a review attempt the preflight would refuse.

``merge-gate`` is a commit status. Because a status belongs to one commit, a new push leaves the
new head without a green ``merge-gate``, which is what makes it safe to require. For the same
reason two open PRs with one head would share it, so the gate never passes such a commit.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import calendar
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from typing import Any

LABEL = "ready"
HOLD = "pr/hold"
# The pre-#598 name still holds for a transition, so a PR held before the rename stays held.
HOLD_NAMES = frozenset({HOLD, "hold"})
# #2067: a soft tree closure while the nightly has a red streak. The state is one open issue
# titled ``Nightly red streak (<n>)`` with ``THROTTLE_LABEL``, maintained by ci_nightly.py and read
# by the merger; ``OVERRIDE`` lets the owner release one feature PR at a time.
THROTTLE_LABEL = "nightly/red"
THROTTLE_TITLE = "Nightly red streak ("
THROTTLE_AFTER = 2  # consecutive red *scheduled* nights
THROTTLED_LABELS = frozenset({"type/feature", "type/enhancement", "new feature", "type/perf"})
OVERRIDE = "pr/hold-override"
CONTEXT = "merge-gate"
# The merger's own pending note on a green head (#1670); not a gate verdict, so the gate never
# reads it as one — see ``gate_description``.
MERGER_PENDING = "merger: "
WAITING = "waiting for tier 1 and the AI review on this commit"
STATUS_LIMIT = 140  # GitHub keeps 140 characters of a commit status description
REVIEW_WORKFLOW = "opencode-review.yml"
REVIEW_AUTHOR = "github-actions[bot]"
REVIEW_MARKER = re.compile(r"<!--\s*opencode-review:sha=([0-9a-f]{40})\s*-->")
REVIEW_STATE = re.compile(r"<!--\s*opencode-review:state=([A-Za-z0-9+/=_-]+)\s*-->")
REVIEW_FINDING = re.compile(r"<!--\s*opencode-review:finding=(F[1-9][0-9]*)\s*-->")
# `F2: <fix or reason>`, also at the start of a markdown list item or in bold, so one summary
# comment can carry every answer as a list (#2150).
FINDING_REPLY = re.compile(
    r"(?m)^\s*(?:[-*+]\s+|\d+[.)]\s+)?(?:\*\*|__)?(?:Re:\s*)?(F[1-9][0-9]*)\s*(?:\*\*|__)?\s*[:-]\s*\S",
    re.I,
)
REVIEW_HEADING = "### OpenCode review"
REVIEW_CLEAN = "**Verdict: ✅ no blocking findings.**"
RELEVANCE_REQUEST = re.compile(
    r"<!--\s*opencode-relevance:request sha=([0-9a-f]{40})"
    r" since=(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)\s*-->"
)
RELEVANCE_REQUESTS = 3
RELEVANCE_WINDOW_S = 2 * 60 * 60
RELEVANCE_EXHAUSTED = (
    "the OpenCode relevance re-check gave no verdict for this head; push to have it reviewed again"
)
RELEVANCE_FAILED = "<!-- ppma-gate:relevance-failed sha={sha} -->"
# The end-of-round summary comment that wakes the automatic route and the merger (#2150). Gate
# queue's `issue_comment` clauses match this literal; `tests/ci/test_workflow_gate_split.py`
# keeps the two in step.
EVALUATE_MARKER = "<!-- ppma-gate:evaluate -->"
TIER1_CONCLUDED = re.compile(r"`[^`]+` concluded ")  # tier1_problems' failed-run wording
CODEX = "chatgpt-codex-connector"
CODEX_BLOCKING = re.compile(r"!\[P[01] Badge\]")
MAINTAINER_ROLES = frozenset({"admin", "maintain"})
API = os.environ.get("GITHUB_API_URL", "https://api.github.com")
RETRY_5XX = frozenset({500, 502, 503, 504})  # a transient server error, worth one more read
RETRY_DELAYS_S = (1.0, 2.0, 4.0)  # 4 tries in all for a read GitHub keeps failing
REVIEW_LOOKUPS = 2  # extra lookups of the review run when GitHub lists none for a reviewed head
NOT_FROM_MAIN = "the OpenCode review of this commit did not come from main's review workflow"
# The static-analysis job of ``ci.yml`` (`make lint`, `make types`, `make arch`, ...), the first
# of the required tier-1 checks (`REQUIRED_CHECKS=check,hygiene`): the review preflight admits a
# review only when it passed on the head, and the sweep spends a review re-run only then (#805,
# #1529).
STATIC_CHECK = "check"


class BudgetSpent(Exception):
    """The sweep's time is up; the call was not made."""


def _graphql_is_read(query: str) -> bool:
    """True when a GraphQL document reads: a ``query`` operation or anonymous shorthand.

    Leading whitespace and ``#`` comment lines do not decide it (#1218); a ``mutation``, a
    ``subscription`` and anything else stay un-retried.
    """
    rest = query.lstrip()
    while rest.startswith("#"):
        _, _, rest = rest.partition("\n")
        rest = rest.lstrip()
    return rest.startswith("query") or rest.startswith("{")


class GitHub:
    """The few REST calls the gate needs."""

    def __init__(self, repo: str, token: str) -> None:
        self.repo = repo
        self.token = token
        self.deadline: float | None = None  # ``time.monotonic()`` after which no call is made
        self._open_pulls: list[dict[str, Any]] | None = None  # the fallback listing, made once

    def call(self, method: str, path: str, body: Any = None) -> Any:
        """One REST call; returns parsed JSON (None for an empty body).

        A read GitHub answers with a transient 5xx is retried with a short backoff: reads are
        idempotent (every ``GET``, and a GraphQL read — a ``query`` or anonymous shorthand,
        never a ``mutation``), so another try cannot double an effect. A write is never retried —
        it may have landed — and nor is a 4xx: GitHub answered, and the answer stands. A read that
        times out or cannot connect with time left is retried the same way (#1220).
        """
        url = path if path.startswith("http") else f"{API}/repos/{self.repo}{path}"
        data = json.dumps(body).encode() if body is not None else None
        # A fail-closed status write is never held back by the deadline: the verdict must land.
        # Under a deadline its own short timeout keeps the sweep inside the job (150 + 10 < 180 s).
        # Every other call is bounded by it: GraphQL reads (POST) and a success write too, which
        # must not land without the read that checks it afterwards.
        fail_closed = path.startswith("/statuses/") and (body or {}).get("state") != "success"
        deadline = None if fail_closed else self.deadline
        query = str(body.get("query") or "") if isinstance(body, dict) else ""
        reads = method == "GET" or _graphql_is_read(query)
        backoffs = RETRY_DELAYS_S if reads else ()
        attempt = 0
        while True:
            if attempt:
                # The backoff is part of the sweep's budget: it never sleeps past the deadline.
                if deadline is not None and time.monotonic() + backoffs[attempt - 1] >= deadline:
                    raise BudgetSpent(f"{method} {path}")
                time.sleep(backoffs[attempt - 1])
            timeout = 30.0
            if self.deadline is not None and deadline is None:
                timeout = WRITE_TIMEOUT_S
            elif deadline is not None:
                timeout = min(timeout, deadline - time.monotonic())
                if timeout <= 0:
                    raise BudgetSpent(f"{method} {path}")
            request = urllib.request.Request(url, data=data, method=method)
            request.add_header("Authorization", f"Bearer {self.token}")
            request.add_header("Accept", "application/vnd.github+json")
            request.add_header("X-GitHub-Api-Version", "2022-11-28")
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    raw = response.read()
            except urllib.error.HTTPError as exc:
                # GitHub answered: a real error, whatever the time left. A transient 5xx on a
                # read is the one exception — it still has a try coming.
                if attempt < len(backoffs) and exc.code in RETRY_5XX:
                    attempt += 1
                    continue
                raise
            except (TimeoutError, urllib.error.URLError) as exc:
                # A call clipped to the time left that runs out is the budget, not a GitHub failure.
                if deadline is not None and time.monotonic() >= deadline - 1:
                    raise BudgetSpent(f"{method} {path}") from exc
                if attempt < len(backoffs):
                    attempt += 1
                    continue
                raise
            return json.loads(raw) if raw else None

    def role(self, user: str) -> str:
        """The user's repository role name (``admin``, ``maintain``, ``write``, ...)."""
        quoted = urllib.parse.quote(user)
        data = self.call("GET", f"/collaborators/{quoted}/permission")
        return str(data.get("role_name") or data.get("permission") or "none")

    def pull(self, number: int, wait: bool = True) -> dict[str, Any]:
        """The PR, waiting briefly for GitHub to compute ``mergeable`` (unless ``wait`` is off)."""
        data: dict[str, Any] = {}
        for _ in range(6 if wait else 1):
            data = self.call("GET", f"/pulls/{number}")
            if data.get("mergeable") is not None or not wait:
                break
            time.sleep(5)
        return data

    def open_pulls_with_head(self, sha: str, fresh: bool = False) -> list[int]:
        """Numbers of the open PRs whose head commit is ``sha``.

        ``/commits/{sha}/pulls`` is the cheap read, but GitHub has answered it with a 5xx for
        every try while other routes worked (#1208): then the open PRs are listed instead —
        once per run, so every later fallback reuses that listing (#1218). A ``fresh`` read,
        a check that guards a success write, lists them again: a PR may have opened since.
        Once the route has failed, the run stops trying it: each try costs its backoff (#1231).
        """
        if self._open_pulls is None:
            try:
                data = self.call("GET", f"/commits/{sha}/pulls?per_page=100") or []
            except urllib.error.HTTPError as exc:
                if exc.code not in RETRY_5XX:
                    raise
                self._open_pulls = self.pages("/pulls?state=open")
                data = self._open_pulls
        else:
            if fresh:
                self._open_pulls = self.pages("/pulls?state=open")
            data = self._open_pulls
        return sorted(
            int(pr["number"])
            for pr in data
            if pr.get("state") == "open" and pr.get("head", {}).get("sha") == sha
        )

    def check_runs(self, sha: str) -> list[dict[str, Any]]:
        """Every check run on ``sha``."""
        data = self.call("GET", f"/commits/{sha}/check-runs?per_page=100&filter=latest")
        return list(data.get("check_runs", []))

    def pages(self, path: str, key: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        """Every item of a paginated list (``key`` when the list sits inside an object)."""
        items: list[dict[str, Any]] = []
        sep = "&" if "?" in path else "?"
        for page in range(1, limit + 1):
            data = self.call("GET", f"{path}{sep}per_page=100&page={page}")
            batch = list((data or {}).get(key, []) if key else (data or []))
            items += batch
            if len(batch) < 100:
                break
        return items

    def files(self, number: int) -> list[str]:
        """The paths the PR changes (renamed files under both names)."""
        paths: set[str] = set()
        for item in self.pages(f"/pulls/{number}/files"):
            paths.add(str(item.get("filename", "")))
            if item.get("previous_filename"):
                paths.add(str(item["previous_filename"]))
        return sorted(paths)

    def reviews(self, number: int) -> list[dict[str, Any]]:
        """Every review on the PR, oldest first."""
        return self.pages(f"/pulls/{number}/reviews")

    def review_runs(self, sha: str) -> list[dict[str, Any]]:
        """Runs of main's review workflow (``pull_request_target`` only) for head ``sha``."""
        path = f"/actions/workflows/{REVIEW_WORKFLOW}/runs?event=pull_request_target&head_sha={sha}"
        return self.pages(path, key="workflow_runs", limit=3)

    def threads(self, number: int) -> list[dict[str, Any]]:
        """The PR's review threads: ``resolved``, first comment's ``author`` and ``body``."""
        owner, name = self.repo.split("/", 1)
        query = (
            "query($owner:String!,$name:String!,$number:Int!,$after:String){repository(owner:"
            "$owner,name:$name){pullRequest(number:$number){reviewThreads(first:100,after:$after)"
            "{pageInfo{hasNextPage endCursor} nodes{isResolved "
            "comments(first:100){pageInfo{hasNextPage} nodes{author{login} body}}}}}}}"
        )
        threads: list[dict[str, Any]] = []
        after: str | None = None
        for _ in range(30):  # every page: a P0/P1 on a later one must not be missed
            variables = {"owner": owner, "name": name, "number": number, "after": after}
            data = self.call("POST", f"{API}/graphql", {"query": query, "variables": variables})
            pull = ((data or {}).get("data") or {}).get("repository", {}).get("pullRequest") or {}
            found = pull.get("reviewThreads") or {}
            for node in found.get("nodes") or []:
                comments = node.get("comments") or {}
                # Missing late replies never creates false success: without an eligible
                # reply in the visible comments, the finding remains unanswered. Resolved
                # or unrelated long threads must not hold the whole PR.
                incomplete = bool((comments.get("pageInfo") or {}).get("hasNextPage"))
                nodes = comments.get("nodes") or []
                first = nodes[0] if nodes else {}
                threads.append(
                    {
                        "resolved": bool(node.get("isResolved")),
                        "author": str((first.get("author") or {}).get("login") or ""),
                        "body": str(first.get("body") or ""),
                        "incomplete": incomplete,
                        "replies": [
                            {
                                "author": str((c.get("author") or {}).get("login") or ""),
                                "body": str(c.get("body") or ""),
                            }
                            for c in nodes[1:]
                        ],
                    }
                )
            info = found.get("pageInfo") or {}
            if not info.get("hasNextPage"):
                return threads
            after = info.get("endCursor")
        # Even at the extreme pagination limit, unrelated PRs must continue progressing.
        threads.append({"resolved": False, "author": "", "body": "", "missing_roots": True})
        return threads

    def issue_comments(self, number: int, since: str) -> list[dict[str, Any]]:
        """Conversation replies after a review, for findings without inline threads."""
        return self.pages(f"/issues/{number}/comments?since={urllib.parse.quote(since, safe=':')}")

    def labeled_by(self, number: int) -> str:
        """Who added ``ready`` most recently ("" if nobody)."""
        events = self.pages(f"/issues/{number}/events")
        added = [
            e
            for e in events
            if e.get("event") == "labeled" and (e.get("label") or {}).get("name") == LABEL
        ]
        return str((added[-1].get("actor") or {}).get("login") or "") if added else ""

    def base_changed_at(self, number: int) -> str:
        """When the PR's base branch was last changed ("" if never)."""
        events = self.pages(f"/issues/{number}/events")
        return max(
            (
                str(e.get("created_at") or "")
                for e in events
                if e.get("event") == "base_ref_changed"
            ),
            default="",
        )

    def open_pulls(self) -> list[dict[str, Any]]:
        """Every open PR."""
        return self.pages("/pulls?state=open")

    def gate_statuses(self, sha: str) -> list[dict[str, Any]]:
        """Every ``merge-gate`` status on ``sha``, newest first.

        The history, not the combined status: that one keeps only the latest status per context,
        and the merger's note (``merger: …``, #1670) would be the one it kept.
        """
        found = self.call("GET", f"/commits/{sha}/statuses?per_page=100") or []
        return [s for s in found if s.get("context") == CONTEXT]

    def gate_description(self, sha: str) -> str:
        """The description of the gate's latest ``merge-gate`` status on ``sha`` ("" if none).

        The merger posts its own ``merger: …`` pending when it refuses a green head (#1670). It
        is not a gate verdict, so the merger's notes are skipped: the sweep decides what to
        evaluate from this description, and reading the note would stop the gate from ever
        judging that head again.
        """
        newest = _newest_status(self.gate_statuses(sha), verdict=True)
        return str(newest.get("description") or "") if newest else ""

    def merger_note(self, sha: str) -> bool:
        """Whether the newest ``merge-gate`` status on ``sha`` is the merger's own note (#1670).

        Skipping the note in ``gate_description`` is right for judging a head but wrong for the
        automatic route's "already posted" check: the note is what the combined status shows, so
        a head whose verdict already reads success needs that verdict posted *again* once the
        note's refusal no longer holds. Otherwise the note stays newest — and the PR pending,
        with a reason that is no longer true (#1670 F4).
        """
        newest = _newest_status(self.gate_statuses(sha), verdict=False)
        return newest is not None and str(newest.get("description") or "").startswith(
            MERGER_PENDING
        )

    def remove_label(self, number: int) -> None:
        """Remove ``ready`` from the PR (absent is fine)."""
        try:
            self.call("DELETE", f"/issues/{number}/labels/{LABEL}")
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise

    def comment(self, number: int, text: str) -> None:
        """Comment on the PR."""
        self.call("POST", f"/issues/{number}/comments", {"body": text})

    def status(self, sha: str, state: str, description: str, url: str | None = None) -> None:
        """Set the ``merge-gate`` commit status on ``sha``."""
        body: dict[str, str] = {
            "state": state,
            "context": CONTEXT,
            "description": description[:STATUS_LIMIT],
        }
        if url:
            body["target_url"] = url
        self.call("POST", f"/statuses/{sha}", body)


def _newest_status(statuses: list[dict[str, Any]], *, verdict: bool) -> dict[str, Any] | None:
    """The newest status in ``statuses``; ``verdict`` skips the merger's own notes (#1670).

    GitHub lists a commit's statuses newest first, so a later index loses a same-second tie.
    """
    found = [
        (str(s.get("updated_at") or s.get("created_at") or ""), -index, s)
        for index, s in enumerate(statuses)
        if not (verdict and str(s.get("description") or "").startswith(MERGER_PENDING))
    ]
    return max(found)[2] if found else None


def _started(run: dict[str, Any]) -> tuple[int, str]:
    """Sort key for check runs of one name: the newest run sorts last.

    GitHub's check run ``id`` grows with every new run, so it orders runs even when ``started_at``
    is null (a queued run, a re-run cancelled before it started). Without an ``id`` the start time
    decides, and a run without one is the newest, so a missing time never hides a newer result.
    It orders runs of the same skip state only: ``latest_runs`` never lets a skipped run supersede
    a run that ran, whatever their ids.
    """
    return int(run.get("id") or 0), str(run.get("started_at") or "\uffff")


def _skipped(run: dict[str, Any]) -> bool:
    """Whether a check run completed without running (GitHub concluded it ``skipped``)."""
    return run.get("status") == "completed" and run.get("conclusion") == "skipped"


def latest_runs(runs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The newest check run of each name; an older run of the same name is superseded.

    A completed ``skipped`` run never supersedes a run of the same name that is not skipped,
    whatever their ids: two workflow runs can fire on one head a second apart (draft→ready) and
    the later one may skip a job the earlier one ran (#1219), so the skip must not hide the run
    that counts. Among non-skipped runs the newest wins as before, and when every run of a name
    is skipped the newest skipped one stands, so a check that only ever skipped still reports
    skipped.
    """
    latest: dict[str, dict[str, Any]] = {}
    for run in runs:
        name = run.get("name", "")
        kept = latest.get(name)
        if kept is None:
            latest[name] = run
        elif _skipped(kept) != _skipped(run):
            if _skipped(kept):  # a run that ran beats even a newer skipped one
                latest[name] = run
        elif _started(run) > _started(kept):
            latest[name] = run
    return latest


def tier1_problems(runs: list[dict[str, Any]], required: list[str]) -> list[str]:
    """Which required tier-1 checks have not passed (missing, running, or not successful)."""
    latest = latest_runs(runs)
    problems = []
    for name in required:
        found = latest.get(name)
        if found is None:
            problems.append(f"`{name}` has not run on this commit")
        elif found.get("status") != "completed":
            problems.append(f"`{name}` is still {found.get('status')}")
        elif found.get("conclusion") != "success":
            problems.append(f"`{name}` concluded {found.get('conclusion')}")
    return problems


# The merger (``scripts/ci_merge.py``) lists only PRs into this branch. The gate uses the same
# literal, so the two sides of the contract cannot drift apart when the repository's default
# branch is renamed (#1298, review F7).
TARGET_BRANCH = "main"


def targets_main(pull: dict[str, Any]) -> bool:
    """Whether the PR merges into ``main``, the one branch the merger merges (#1298).

    ``merge-gate`` and the OpenCode review qualify a merge into ``main``. A PR into an
    integration branch gets tier 1 only, and the merger never lists it. A missing base ref reads
    as ``main``, so an unreadable base never skips the gate.
    """
    ref = str((pull.get("base") or {}).get("ref") or "")
    return not ref or ref == TARGET_BRANCH


def note_non_default(gh: GitHub, sha: str, run_url: str) -> None:
    """Replace the verdict a PR's old base earned with a pending note (#1298).

    A head that never carried a ``merge-gate`` keeps none: only a verdict that exists can go
    stale, and a PR that is born into an integration branch was never reviewed or judged.
    """
    description = gh.gate_description(sha)
    if description and description != NON_DEFAULT:
        gh.status(sha, "pending", NON_DEFAULT, run_url)


def ready_problems(
    role: str, pull: dict[str, Any], runs: list[dict[str, Any]], required: list[str]
) -> list[str]:
    """Why ``ready`` may not stand, or an empty list when the scenario gate may run."""
    problems = []
    if role not in MAINTAINER_ROLES:
        problems.append(
            f"only a maintainer (role admin or maintain) may add `{LABEL}`; this role is {role}"
        )
    if pull.get("draft"):
        problems.append("the PR is a draft; mark it ready for review first")
    if pull.get("mergeable") is False:
        problems.append("the PR conflicts with its base; merge or rebase `main` first")
    elif pull.get("mergeable") is None:
        problems.append(
            "GitHub has not finished checking whether the PR merges cleanly; add it again shortly"
        )
    problems += tier1_problems(runs, required)
    return problems


NO_REVIEW = "no OpenCode review of this commit yet"
# The sweep re-runs a review run that ended without a review (#927: the reviewer could not run,
# e.g. the LLM gateway's parallel-request limit was used up), up to this attempt, and only once
# the run has been over for a while, so a busy gateway gets time to clear.
REVIEW_RERUNS = 3
REVIEW_RERUN_AFTER_S = 600


def _epoch(stamp: str) -> float | None:
    """Epoch seconds of a GitHub timestamp (``2026-10-20T04:09:46Z``), None if unreadable."""
    try:
        return float(calendar.timegm(time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")))
    except (TypeError, ValueError):
        return None


def _only_waiting(problems: list[str]) -> bool:
    """Whether nothing but the missing review and tier 1 still running stops the PR.

    A review is re-run only when it may unblock the PR: not for a failed check, a Codex P0/P1 or
    anything else a review cannot fix, since each run spends the shared gateway's budget (#927).
    """
    return all(
        p == NO_REVIEW or p.endswith("has not run on this commit") or " is still " in p
        for p in problems
    )


def _static_check_passed(gh: GitHub, sha: str) -> bool | None:
    """Whether the head's static ``check`` passed; ``None`` when it could not be read.

    ``rerun_review`` and ``request_relevance`` both spend a review attempt, and neither may take
    the whole sweep down on one unreadable read: the failure is logged and the sweep moves on to
    the next PR (#1529 F3). ``False`` means GitHub answered and the check has not passed.
    """
    try:
        return not tier1_problems(gh.check_runs(sha), [STATIC_CHECK])
    except (
        urllib.error.URLError,  # HTTPError too
        TimeoutError,
        ValueError,
        KeyError,
        TypeError,
        http.client.HTTPException,  # a truncated or reset body
    ) as exc:
        print(f"auto: {sha[:7]}: `{STATIC_CHECK}` unreadable: {exc}{_http_detail(exc)}")
        return None


def rerun_review(gh: GitHub, sha: str, now: float | None = None) -> str:
    """Re-run the head's last review run when it ended with no review of ``sha``; a note if it did.

    Called by the sweep only, for a head that has no OpenCode review. The run is re-run (same
    ``pull_request_target`` event, so its review counts) when it completed as success, failure or
    timed out, has had fewer than ``REVIEW_RERUNS`` attempts, ended ``REVIEW_RERUN_AFTER_S`` ago,
    and the head's static ``check`` already passed: the review's own preflight refuses a red or
    still-running check, so before that a re-run spends an attempt to produce nothing (#1529).
    A run still going, a cancelled one (a newer push replaced it) and skipped runs (other labels)
    are left alone.
    """
    runs = [
        r
        for r in gh.review_runs(sha)
        if r.get("event") == "pull_request_target"
        and r.get("head_sha") == sha
        and r.get("conclusion") != "skipped"
    ]
    if not runs:
        return ""
    passed = _static_check_passed(gh, sha)
    if passed is not True:
        if passed is False:
            # One model call per PR (#805): it waits until the check it guards has passed.
            print(f"auto: {sha[:7]} has no review; `{STATIC_CHECK}` has not passed; not re-running")
        return ""
    run = max(runs, key=lambda r: str(r.get("run_started_at") or r.get("created_at") or ""))
    attempt = int(run.get("run_attempt") or 1)
    if (
        run.get("status") != "completed"
        or run.get("conclusion") not in ("success", "failure", "timed_out")
        or attempt >= REVIEW_RERUNS
    ):
        return ""
    ended = _epoch(str(run.get("updated_at") or ""))
    if ended is None or (time.time() if now is None else now) - ended < REVIEW_RERUN_AFTER_S:
        return ""  # an unreadable end counts as too recent
    try:
        gh.call("POST", f"/actions/runs/{run['id']}/rerun")
    except (urllib.error.URLError, TimeoutError) as exc:  # HTTPError too; BudgetSpent goes on
        print(f"auto: re-running review run {run.get('id')} for {sha[:7]} failed: {exc}")
        return ""
    print(f"auto: {sha[:7]} has no review; re-ran review run {run.get('id')} ({attempt + 1})")
    return f"review re-run ({attempt + 1}/{REVIEW_RERUNS})"


def _http_detail(exc: BaseException) -> str:
    """GitHub's ``message`` for an HTTP error (`` (…)``), or nothing; it never raises.

    It only decorates a log line inside an ``except``: a body that cannot be read, such as a
    truncated one (``http.client.IncompleteRead``, not an ``OSError``), must not stop the sweep
    (#1270).
    """
    if not isinstance(exc, urllib.error.HTTPError):
        return ""
    try:
        message = json.loads(exc.read() or b"{}").get("message")
    except Exception:
        return ""
    return f" ({message})" if message else ""


def request_relevance(
    gh: GitHub, pull: dict[str, Any], problems: list[str], now: float | None = None
) -> str:
    """Ask the reviewer to re-check this head against current main; a note if it did.

    Called by the sweep only, for a PR whose problems an AI relevance re-check can clear. It
    posts one request comment per head and re-runs the head's newest completed review run, at
    most ``RELEVANCE_REQUESTS`` times, and never twice within ``RELEVANCE_WINDOW_S``. Like
    ``rerun_review`` it waits for the head's static ``check``: the review's preflight refuses a
    run whose ``check`` has not passed, so a request made earlier spends an attempt on nothing
    (#805, #1529).
    """
    number = int(pull["number"])
    sha = str((pull.get("head") or {}).get("sha") or "")
    if not problems or not re.fullmatch(r"[0-9a-f]{40}", sha):
        return ""
    passed = _static_check_passed(gh, sha)
    if passed is not True:
        if passed is False:
            print(f"auto: {sha[:7]}: no relevance re-check; `{STATIC_CHECK}` has not passed")
        return ""
    step = "checkpoint"
    try:
        from scripts.ci_pr_relevance import checkpoint

        # One read of the head's review runs serves the checkpoint, the filter and the re-run.
        runs = [
            r
            for r in gh.review_runs(sha)
            if r.get("event") == "pull_request_target" and r.get("head_sha") == sha
        ]
        since = checkpoint(gh, pull, runs=runs)
        if not since:
            return ""
        requests: list[tuple[str, str]] = []
        for comment in gh.pages(f"/issues/{number}/comments"):
            if (comment.get("user") or {}).get("login") != REVIEW_AUTHOR:
                continue
            found = RELEVANCE_REQUEST.search(str(comment.get("body") or ""))
            if found and found.group(1) == sha:
                requests.append((found.group(2), str(comment.get("created_at") or "")))
        if requests:
            # A request counts only once a review run for this head that could review it started
            # after it: one whose re-run never started (and whose cleanup failed), or was skipped
            # or cancelled, neither blocks a retry nor spends one (#1423).
            latest = max(
                (
                    str(r.get("run_started_at") or "")
                    for r in runs
                    if r.get("conclusion") not in ("skipped", "cancelled")
                ),
                default="",
            )
            requests = [r for r in requests if latest >= r[1]]
        current = time.time() if now is None else now
        if any(
            marked >= since
            and (stamp := _epoch(created)) is not None
            and current - stamp <= RELEVANCE_WINDOW_S
            for marked, created in requests
        ):
            return "relevance re-check requested"
        # Only requests made against this checkpoint count: an earlier episode that ended in a
        # `current` verdict moved the checkpoint and does not spend this one's budget.
        episode = [r for r in requests if r[0] >= since]
        if len(episode) >= RELEVANCE_REQUESTS:
            return f"{RELEVANCE_EXHAUSTED} ({len(episode)} requests)"
        done = [
            run
            for run in runs
            if run.get("status") == "completed" and run.get("conclusion") != "skipped"
        ]
        if not done:
            return ""
        run = max(done, key=lambda r: str(r.get("run_started_at") or r.get("created_at") or ""))
        step = "request comment"
        # The comment goes first, since the re-run reads it when it starts; a failed re-run
        # deletes it again, so it neither blocks the next sweep's retry nor spends the budget.
        posted = gh.call(
            "POST",
            f"/issues/{number}/comments",
            {
                "body": f"<!-- opencode-relevance:request sha={sha} since={since} -->\n"
                "Asking the OpenCode reviewer to re-check this PR against current main and its "
                f"linked Issues: {problems[0]}."
            },
        )
        step = f"re-run of review run {run['id']}"
        try:
            gh.call("POST", f"/actions/runs/{run['id']}/rerun")
        except BaseException:
            if isinstance(posted, dict) and posted.get("id"):
                try:
                    gh.call("DELETE", f"/issues/comments/{posted['id']}")
                except Exception as exc:  # never replaces the re-run's own error
                    print(f"auto: request comment {posted['id']} not deleted: {exc}")
            raise
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError, TypeError) as exc:
        # Which call failed and GitHub's own words: a bare 403 hid a missing permission (#1255).
        print(f"auto: relevance re-check for {sha[:7]} failed at {step}: {exc}{_http_detail(exc)}")
        return ""
    print(f"auto: {sha[:7]} asked for a relevance re-check")
    return "relevance re-check requested"


def review_problems(
    sha: str, reviews: list[dict[str, Any]], runs: list[dict[str, Any]], since: str = ""
) -> list[str]:
    """Why the OpenCode review does not clear ``sha`` (empty when it does)."""
    own = [
        r
        for r in reviews
        if (r.get("user") or {}).get("login") == REVIEW_AUTHOR
        and any(m == sha for m in REVIEW_MARKER.findall(str(r.get("body") or "")))
    ]
    if not own:
        return [NO_REVIEW]
    latest = max(own, key=lambda r: str(r.get("submitted_at") or ""))
    if verdict(str(latest.get("body") or "")) != REVIEW_CLEAN:
        return ["the OpenCode review of this commit has blocking findings; fix them and push"]
    at = str(latest.get("submitted_at") or "")
    produced = any(
        run.get("event") == "pull_request_target"
        and run.get("head_sha") == sha
        and run.get("conclusion") == "success"
        and str(run.get("run_started_at") or "") <= at <= str(run.get("updated_at") or "")
        for run in runs
    )
    if not produced:
        return [NOT_FROM_MAIN]
    if since and str(latest.get("submitted_at") or "") < since:
        return ["the OpenCode review of this commit predates the PR's base change"]
    return []


def _open_findings(body: str) -> set[str] | None:
    """Open finding IDs in the reviewer's bounded, structured ledger.

    None means missing or invalid evidence when the review reported findings. An unstructured
    review with no findings remains compatible with reviews posted before the ledger existed.
    """
    markers = REVIEW_STATE.findall(body)
    if not markers:
        if "New findings:" in body or "Still open from earlier rounds" in body:
            return None
        return set()
    try:
        encoded = markers[-1].replace("-", "+").replace("_", "/")
        encoded += "=" * (-len(encoded) % 4)
        packed = base64.b64decode(encoded, validate=True)
        if len(packed) > 100_000:
            return None
        decoder = zlib.decompressobj()
        raw = decoder.decompress(packed, 250_001)
        if not decoder.eof or decoder.unconsumed_tail or len(raw) > 250_000:
            return None
        state = json.loads(raw)
        findings = state["findings"]
        if not isinstance(findings, list) or len(findings) > 200:
            return None
        ids: set[str] = set()
        for finding in findings:
            if not isinstance(finding, dict):
                return None
            fid = finding.get("id")
            if not isinstance(fid, str) or not re.fullmatch(r"F[1-9][0-9]*", fid):
                return None
            # Unknown future statuses are outstanding, never silently closed. The author
            # can still acknowledge the finding, so a producer change cannot deadlock all PRs.
            if finding.get("status") not in {"fixed", "answered", "dismissed", "gone"}:
                ids.add(fid)
        return ids
    except (ValueError, KeyError, TypeError, zlib.error, binascii.Error):
        return None


def review_finding_problems(
    gh: GitHub,
    pull: dict[str, Any],
    reviews: list[dict[str, Any]],
    threads: list[dict[str, Any]],
) -> list[str]:
    """Require an explicit answer or resolved thread for every open OpenCode finding.

    The review is authenticated separately by review_problems. The reviewer's own ledger
    identifies F1/F2 across rounds; random PR text or a verdict line cannot erase findings.
    Any finding, with or without an inline thread, is answered by a resolved thread, an
    author/owner reply in its thread, or a line of a conversation comment beginning
    'F2: <reason or fix>' — with or without a markdown list marker — posted after the review
    (ADR-0021 Amendment 9). Answers are evidence, not wakes: the author closes the round with one
    conversation comment carrying ``EVALUATE_MARKER``, which wakes Gate queue once and may hold
    every answer as a list (ADR-0021 Amendment 21, #2150). Plain answers, replies, edits and
    deletions are read by the 15-minute sweep.
    """
    sha, number = pull["head"]["sha"], int(pull["number"])
    own = [
        r
        for r in reviews
        if (r.get("user") or {}).get("login") == REVIEW_AUTHOR
        and sha in REVIEW_MARKER.findall(str(r.get("body") or ""))
    ]
    if not own:
        return [NO_REVIEW]
    latest = max(own, key=lambda r: str(r.get("submitted_at") or ""))
    outstanding = _open_findings(str(latest.get("body") or ""))
    if outstanding is None:
        return [
            "OpenCode finding ledger is missing or invalid; re-run the review, "
            "or push a new head if the review remains malformed"
        ]
    if not outstanding:
        return []

    author = str((pull.get("user") or {}).get("login") or "").lower()
    actors = {author, gh.repo.split("/")[0].lower()} - {""}
    answered: set[str] = set()
    for thread in threads:
        if str(thread.get("author") or "").lower() not in {
            REVIEW_AUTHOR.lower(),
            "github-actions",
        }:
            continue
        match = REVIEW_FINDING.search(str(thread.get("body") or ""))
        if not match or match.group(1) not in outstanding:
            continue
        fid = match.group(1)
        if thread.get("resolved") or any(
            str(reply.get("author") or "").lower() in actors
            and str(reply.get("body") or "").strip()
            for reply in thread.get("replies") or []
        ):
            answered.add(fid)

    if outstanding - answered:
        since = str(latest.get("submitted_at") or "")
        for comment in gh.issue_comments(number, since):
            if str((comment.get("user") or {}).get("login") or "").lower() not in actors:
                continue
            if str(comment.get("created_at") or "") < since:
                continue
            matches = FINDING_REPLY.findall(str(comment.get("body") or ""))
            answered.update(fid.upper() for fid in matches)
    missing = sorted(outstanding - answered, key=lambda fid: int(fid[1:]))
    if not missing:
        return []
    # Show as many IDs as fit with the instruction, which names the one route that re-evaluates
    # at once: a status description keeps STATUS_LIMIT characters, and longer IDs take more of it.
    instruction = f"answer 'F<n>: …' or resolve, then post {EVALUATE_MARKER}"
    count = len(missing)
    while True:
        shown = ", ".join(missing[:count]) + (", …" if count < len(missing) else "")
        message = f"{len(missing)} unanswered OpenCode finding(s): {shown}; {instruction}"
        if len(AUTO_PENDING + message) <= STATUS_LIMIT:
            return [message]
        if count == 1:
            # The ledger's IDs have no length cap (F[1-9][0-9]*), so drop the IDs, not the
            # instruction: the author acts on the route, and the review lists every ID anyway.
            return [f"{len(missing)} unanswered OpenCode finding(s); {instruction}"]
        count -= 1


def verdict(body: str) -> str:
    """The review's verdict line: the first non-empty line after its heading ("" if none).

    Only that line counts; the same words later in the body (a summary or finding, which the
    model writes) are not the verdict.
    """
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    if len(lines) < 2 or lines[0] != REVIEW_HEADING:
        return ""
    return REVIEW_CLEAN if lines[1].startswith(REVIEW_CLEAN) else lines[1]


def codex_problems(threads: list[dict[str, Any]]) -> list[str]:
    """Unresolved Codex P0/P1 threads, or missing roots after the thread-page limit."""
    if any(t.get("missing_roots") for t in threads):
        # Missing roots can hide a P0/P1, unlike truncated replies on known threads.
        return ["review thread roots could not be fully read; this PR stays pending"]
    open_findings = [
        t
        for t in threads
        if not t["resolved"] and t["author"].startswith(CODEX) and CODEX_BLOCKING.search(t["body"])
    ]
    if open_findings:
        return [
            f"{len(open_findings)} unresolved Codex P0/P1 thread(s); fix and push, or resolve them"
        ]
    return []


def auto_problems(
    gh: GitHub, pull: dict[str, Any], required: list[str], *, history: Any = None
) -> list[str]:
    """Why the automatic route may not pass the PR's head (empty when it may)."""
    number, sha = int(pull["number"]), pull["head"]["sha"]
    labels = {label["name"] for label in pull.get("labels", [])}
    if pull.get("state", "open") != "open":
        return ["the PR is not open"]
    if pull.get("draft"):
        return ["the PR is a draft"]
    if HOLD_NAMES & set(labels):
        return [f"the PR is on `{HOLD}`"]
    # Re-evaluate applicability after later merges or changes to linked Issues.
    from scripts.ci_pr_relevance import relevance_problems

    stale = relevance_problems(gh, pull, history=history)
    if stale:
        return stale
    if pull.get("mergeable") is False:
        return ["the PR conflicts with its base"]
    if pull.get("mergeable") is None:
        return ["GitHub has not finished checking whether the PR merges cleanly"]
    others = [n for n in gh.open_pulls_with_head(sha) if n != number]
    if others:
        return [f"head is also the head of open PR #{others[0]}"]
    # Evidence from before a base change judged another diff: CI and the review do not re-run on
    # an `edited` PR, so a retargeted PR needs a new push (or `ready`).
    since = gh.base_changed_at(number)
    runs = gh.check_runs(sha)
    if since and any(
        name in required and r.get("started_at") and str(r["started_at"]) < since
        for name, r in latest_runs(runs).items()
    ):
        return ["tier 1 ran before the PR's base changed; push to run it again"]
    problems = tier1_problems(runs, required)
    reviews = gh.reviews(number)
    review_issues = review_problems(sha, reviews, gh.review_runs(sha), since)
    for delay in RETRY_DELAYS_S[:REVIEW_LOOKUPS]:
        # GitHub sometimes lists no run for a head that has one (#1220): look again a few times
        # before saying so. Still not found, it stays a problem: the gate never passes on a guess.
        if review_issues != [NOT_FROM_MAIN]:
            break
        if gh.deadline is not None and time.monotonic() + delay >= gh.deadline:
            break  # the sweep's budget: the problem stands
        print(f"auto: #{number}: no run of main's review workflow listed for it; looking again")
        time.sleep(delay)
        review_issues = review_problems(sha, reviews, gh.review_runs(sha), since)
    problems += review_issues
    threads = gh.threads(number)
    if not review_issues:
        problems += review_finding_problems(gh, pull, reviews, threads)
    problems += codex_problems(threads)
    return problems


def auto(
    gh: GitHub,
    number: int,
    required: list[str],
    run_url: str,
    wait: bool = True,
    *,
    history: Any = None,
) -> None:
    """Post ``merge-gate`` on the PR's head by the automatic route (no label).

    With ``wait`` off (the sweep), a PR whose ``mergeable`` GitHub has not computed yet does not
    wait up to 30 s for it: every other check still runs and any problem sets the gate pending
    (fail closed), but success is not posted until ``mergeable`` is known.

    Every write is checked after it lands (``_post``): GitHub stores a change to the PR before
    its event fires, so the read after the write either sees the change, or the change's own
    ``guard`` run starts after the write and posts over it. That is what keeps a run judging an
    old snapshot from restoring a gate that ``guard`` reset or the human route posted.
    """
    for attempt in range(REJUDGES + 1 if wait else 1):
        if attempt:
            print(f"auto: #{number}: mergeability was being recomputed; judging again")
            time.sleep(REJUDGE_DELAY_S)
        if not _judge(gh, number, required, run_url, wait, history=history):
            return


def _judge(
    gh: GitHub,
    number: int,
    required: list[str],
    run_url: str,
    wait: bool,
    *,
    history: Any = None,
) -> bool:
    """One judgement of ``auto``; True when only GitHub recomputing ``mergeable`` stopped it."""
    pull = gh.pull(number, wait=wait)
    if not targets_main(pull):
        base = (pull.get("base") or {}).get("ref")
        note_non_default(gh, pull["head"]["sha"], run_url)  # a stale verdict cannot stand
        print(f"auto: #{number} targets `{base}`, not the default branch; tier 1 only")
        return False
    if LABEL in {label["name"] for label in pull.get("labels", [])}:
        print(f"auto: #{number} has `{LABEL}`; the human route posts the gate")
        return False
    unknown = not wait and pull.get("mergeable") is None and pull.get("state", "open") == "open"
    problems = auto_problems(
        gh, {**pull, "mergeable": True} if unknown else pull, required, history=history
    )
    if not wait and NO_REVIEW in problems and _only_waiting(problems):
        note = rerun_review(gh, pull["head"]["sha"])
        if note:  # first, since the status shows only the first problem
            problems.remove(NO_REVIEW)
            problems.insert(0, f"{NO_REVIEW}; {note}")
    if not wait and problems:
        from scripts.ci_pr_relevance import is_recheckable

        if all(is_recheckable(p) for p in problems):
            note = request_relevance(gh, pull, problems)
            if note:  # first, since the status shows only the first problem
                problems[0] = f"{note}; {problems[0]}"
    if not problems:
        if unknown:
            print(f"auto: #{number}: mergeable not computed yet; left for the next sweep")
            return False
        now = gh.pull(number, wait=False)
        if _changed(now, pull):
            print(f"auto: #{number}: the PR changed while it was judged; nothing posted")
            return _recomputing(now, pull)
        sha = pull["head"]["sha"]
        if gh.gate_description(sha) == AUTO_SUCCESS and not gh.merger_note(sha):
            return False  # identical periodic evaluations are a no-op
        return _post(gh, pull, "success", AUTO_SUCCESS, run_url, required)
    # Only tier 1's own wording, never a model-written reason that happens to say "concluded".
    if any(TIER1_CONCLUDED.match(p) for p in problems):
        print(f"auto: #{number}: {problems[0]} (revoke has failed the gate)")
        return False
    from scripts.ci_pr_relevance import is_stale_verdict

    # A stale verdict (or no verdict after every re-check) fails the gate outright, so the PR's
    # author or agent sees a red check to act on (#1063); everything else waits as pending.
    failed = is_stale_verdict(problems[0]) or problems[0].startswith(RELEVANCE_EXHAUSTED)
    description = f"{AUTO_PENDING}{problems[0]}"
    sha = pull["head"]["sha"]
    if gh.gate_description(sha) != description[:STATUS_LIMIT] or gh.merger_note(sha):
        _post(gh, pull, "failure" if failed else "pending", description, run_url, required)
    if failed:  # every judgement, so a comment whose first post failed is retried; it dedupes
        relevance_failed(gh, pull, problems[0])
    return False


def relevance_failed(gh: GitHub, pull: dict[str, Any], problem: str) -> None:
    """Tell the PR, once per head, why the relevance check failed and what to do next."""
    number, sha = int(pull["number"]), pull["head"]["sha"]
    marker = RELEVANCE_FAILED.format(sha=sha)
    try:
        if any(
            (c.get("user") or {}).get("login") == REVIEW_AUTHOR
            and marker in str(c.get("body") or "")
            for c in gh.pages(f"/issues/{number}/comments")
        ):
            return
        gh.comment(
            number,
            f"{marker}\n**`merge-gate` failed: this PR may no longer be relevant.** {problem}.\n\n"
            "Next step for the PR's author or agent:\n"
            "- If newer work on main already does this, or the linked Issue no longer asks for "
            "it, close the PR.\n"
            "- Otherwise update it to fit current main and the Issue (merge or rebase main, adapt "
            "the change, say in the PR body how it still applies) and push. The new head's "
            "OpenCode review judges relevance again; after a body-only edit, push an empty "
            "commit.",
        )
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError, TypeError) as exc:
        print(f"auto: relevance failure comment on #{number} failed: {exc}")


CHANGED = "the PR changed while it was judged; the next event or sweep judges it again"
UNCHECKED = "the success could not be re-checked; the next event or sweep judges it again"


def _changed(now: dict[str, Any], judged: dict[str, Any]) -> bool:
    """Whether the PR moved from the snapshot ``auto`` judged in a way that blocks success."""
    labels = {label["name"] for label in now.get("labels", [])}
    return bool(
        now["head"]["sha"] != judged["head"]["sha"]
        or now["base"].get("ref") != judged["base"].get("ref")
        or now.get("state", "open") != "open"
        or now.get("draft")
        or now.get("mergeable") is not True  # a conflict, or GitHub recomputing after a base move
        or {LABEL, *HOLD_NAMES} & labels
    )


def _recomputing(now: dict[str, Any], judged: dict[str, Any]) -> bool:
    """Whether the only change since ``judged`` is GitHub recomputing ``mergeable`` (a base move).

    Nothing else will wake the route for that: no event fires when the computation ends.
    """
    return bool(
        now.get("mergeable") is None and _changed({**now, "mergeable": True}, judged) is False
    )


def _post(
    gh: GitHub,
    pull: dict[str, Any],
    state: str,
    description: str,
    run_url: str,
    required: list[str],
) -> bool:
    """Post the automatic route's gate, then re-read the PR and repair what changed meanwhile.

    True when the repair was only mergeability being recomputed: the caller judges again.
    """
    number, sha = int(pull["number"]), pull["head"]["sha"]
    gh.status(sha, state, description, run_url)
    try:
        after = gh.pull(number, wait=False)
        # A second PR opened with this head meanwhile shares this commit's status; the gate never
        # passes such a commit (auto_problems), so a success is checked against it too.
        others = (
            [n for n in gh.open_pulls_with_head(sha, fresh=True) if n != number]
            if state == "success"
            else []
        )
    except Exception:
        # An unchecked success does not stand, whatever stopped the check (the deadline, GitHub);
        # this write is fail-closed, so it goes out even past the deadline.
        if state == "success":
            gh.status(sha, "pending", f"{AUTO_PENDING}{UNCHECKED}", run_url)
        raise
    if others:
        # Checked before anything else: the commit may still be the other PR's head even when
        # this PR's head has moved on, so its status still matters there.
        shared = f"head is also the head of open PR #{others[0]}"
        gh.status(sha, "pending", f"{AUTO_PENDING}{shared}", run_url)
        return False
    if after["head"]["sha"] != sha:
        return False  # a new head has its own gate; this commit's status no longer matters
    if LABEL in {label["name"] for label in after.get("labels", [])}:
        # The human route took over meanwhile. Its guard either runs after this write and posts
        # over it, or already ran; reach the verdict guard reaches (who added the label, draft,
        # mergeable, tier 1), and let `finish` post it only when guard would have accepted.
        who = gh.labeled_by(number)
        role = gh.role(who) if who else "none"
        problems = ready_problems(role, after, gh.check_runs(sha), required)
        if problems:
            gh.status(sha, "pending", f"`{LABEL}` is being checked: {problems[0]}", run_url)
            return False
        finish(gh, number, sha, "success", run_url, required)
        return False
    if state == "success" and _changed(after, pull):
        gh.status(sha, "pending", f"{AUTO_PENDING}{CHANGED}", run_url)
        return _recomputing(after, pull)
    return False


# A base move makes GitHub recompute `mergeable` for a while, and no event ends that: judge again.
REJUDGES = 2
REJUDGE_DELAY_S = 30.0
AUTO_SUCCESS = "tier 1 passed and the AI review is clean (automatic)"
AUTO_PENDING = "automatic route: "
BASE_CHANGED = "the PR's base changed; push to run tier 1 again"
# A PR retargeted away from the default branch keeps a pending note instead of the gate its old
# base earned (#1298). The sweep still evaluates it, so a base moved back is judged again.
NON_DEFAULT = "targets a non-default branch; tier 1 only"
# The sweep's job has 5 minutes and its script fetch may take 2: no PR is started after
# SWEEP_BUDGET_S, and no API call is made after SWEEP_BUDGET_S + SWEEP_GRACE_S (150 s < 180 s).
SWEEP_BUDGET_S = 120.0
SWEEP_GRACE_S = 30.0
WRITE_TIMEOUT_S = 10.0
REVOKE_LOOKUP_S = 60.0  # the revoke job's lookup for the head's PRs, before the reset must land
SWEEP_SLOT_S = 900  # the schedule's interval; the starting PR moves on by one each slot


def sweep(gh: GitHub, required: list[str], run_url: str, budget_s: float = SWEEP_BUDGET_S) -> None:
    """Re-evaluate every open PR whose ``merge-gate`` the automatic route posted.

    A PR conversation comment posted with ``EVALUATE_MARKER`` wakes the trusted main workflow
    directly (#2150, ADR-0021 Amendment 21). Plain answers, edits, deletions, inline review replies
    and thread resolution do not run trusted main code, so the scheduled sweep catches them. The
    sweep never waits for ``mergeable``, starts no PR after
    ``budget_s`` seconds and makes no API
    call after ``SWEEP_GRACE_S`` more, so it ends inside its job's timeout. It starts one PR
    further along each 15-minute slot, so when the budget runs out the same PRs are not the ones
    left over every time.
    """
    start = time.monotonic()
    gh.deadline = start + budget_s + SWEEP_GRACE_S  # listing the PRs counts too
    pull: dict[str, Any] = {"number": "none"}
    try:
        from scripts.ci_pr_relevance import MergeHistory

        history = MergeHistory(gh)
        pulls = sorted(gh.open_pulls(), key=lambda p: int(p["number"]))
        if pulls:
            first = int(time.time() // SWEEP_SLOT_S) % len(pulls)
            pulls = pulls[first:] + pulls[:first]
        for index, pull in enumerate(pulls):
            if time.monotonic() >= start + budget_s:
                print(f"auto: sweep budget spent; {len(pulls) - index} PR(s) left over")
                return
            if LABEL in {label["name"] for label in pull.get("labels", [])}:
                continue
            description = gh.gate_description(pull["head"]["sha"])
            if description in (AUTO_SUCCESS, NON_DEFAULT) or description.startswith(AUTO_PENDING):
                auto(gh, int(pull["number"]), required, run_url, wait=False, history=history)
    except BudgetSpent as spent:
        print(f"auto: sweep time is up before {spent}; #{pull['number']} and later left over")
    finally:
        gh.deadline = None


def auto_for_sha(gh: GitHub, sha: str, required: list[str], run_url: str) -> None:
    """Run the automatic route for the one open PR whose head is ``sha``."""
    numbers = gh.open_pulls_with_head(sha)
    if len(numbers) != 1:
        print(f"auto: {len(numbers)} open PRs have head {sha[:7]}; nothing posted")
        return
    auto(gh, numbers[0], required, run_url)


def _output(name: str, value: str) -> None:
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write(f"{name}={value}\n")
    print(f"{name}={value}")


def guard(gh: GitHub, event: dict[str, Any], required: list[str], run_url: str) -> bool:
    """Handle one gate event; True when the scenario gate should run on the head commit."""
    action = event.get("action")
    pr = event["pull_request"]
    number, sha = int(pr["number"]), pr["head"]["sha"]
    labels = {label["name"] for label in pr.get("labels", [])}
    if not targets_main(pr):
        base = (pr.get("base") or {}).get("ref")
        if action == "edited" and "base" in (event.get("changes") or {}):
            # A PR retargeted away from `main` would keep the verdict its old base earned:
            # replace it, so a hand-merge into the integration branch never reads a `main`
            # verdict. The sweep evaluates the head again if the base moves back (#1298).
            note_non_default(gh, sha, run_url)
            note = ""
            if LABEL in labels:  # it approved a merge into `main`, which this PR no longer is
                gh.remove_label(number)
                note = f" `{LABEL}` was removed."
            gh.comment(
                number,
                f"This PR targets `{base}`, not `main`, so it has no `merge-gate`: tier 1 is "
                f"its requirement and its maintainer merges it.{note}",
            )
        print(f"guard: #{number} targets `{base}`, not the default branch; tier 1 only")
        return False
    if action == "opened":
        gh.status(sha, "pending", WAITING)
        return False
    if action == "edited" and LABEL not in labels:
        # Without `ready` only the automatic route can have made the gate green, and only a base
        # change makes its evidence stale (CI and the review do not re-run on `edited`). Any
        # other state (a failure from revoke, a pending gate) already blocks the merge and stays.
        if "base" in (event.get("changes") or {}):
            description = gh.gate_description(sha)
            if description in ("", NON_DEFAULT):
                auto(gh, number, required, run_url)  # back on `main`: judge the head
            elif description == AUTO_SUCCESS:
                gh.status(sha, "pending", f"{AUTO_PENDING}{BASE_CHANGED}", run_url)
                # revoke may have failed the gate between the read and this write; a failed
                # tier-1 check is complete before revoke runs, so reading it now puts the
                # failure back on top.
                failed = [
                    p for p in tier1_problems(gh.check_runs(sha), required) if "concluded" in p
                ]
                if failed:
                    gh.status(sha, "failure", f"{failed[0]}; fix it and push", run_url)
        return False
    if action in ("synchronize", "reopened", "edited"):
        gh.status(sha, "pending", WAITING)
        if LABEL in labels:
            gh.remove_label(number)
            what = (
                "The title, body or base changed"
                if action == "edited"
                else f"New commits (head `{sha[:7]}`)"
            )
            gh.comment(
                number,
                f"{what} since `{LABEL}`, so the label was removed. The automatic route judges "
                "the new head once tier 1 and the AI review are done; no label is needed.",
            )
        return False
    if action in ("converted_to_draft", "ready_for_review") and LABEL not in labels:
        auto(gh, number, required, run_url)
        return False
    label = (event.get("label") or {}).get("name")
    if label == "pr/still-relevant" and action in ("labeled", "unlabeled"):
        if LABEL in labels:
            # A renewed human attestation must wake an already-ready PR whose gate
            # went pending while the maintainer was reviewing new evidence.
            finish(gh, number, sha, "success", run_url, required)
        else:
            auto(gh, number, required, run_url)
        return False
    if label in HOLD_NAMES and action in ("labeled", "unlabeled") and LABEL not in labels:
        auto(gh, number, required, run_url)
        return False
    if label != LABEL:
        return False
    if action == "unlabeled":
        auto(gh, number, required, run_url)  # `ready` is optional: the automatic route takes over
        return False
    if action != "labeled":
        return False
    sender = event["sender"]["login"]
    current = gh.pull(number)
    problems = ready_problems(gh.role(sender), current, gh.check_runs(sha), required)
    from scripts.ci_pr_relevance import relevance_problems

    problems += relevance_problems(gh, current)
    if problems:
        gh.remove_label(number)
        gh.comment(
            number,
            f"`{LABEL}` was removed (added by @{sender}):\n"
            + "\n".join(f"- {p}" for p in problems)
            + "\n\nFix that and push; the automatic route merges the PR once tier 1 and the AI "
            + f"review pass, no label needed. [Gate run]({run_url})",
        )
        auto(gh, number, required, run_url)
        return False
    gh.status(sha, "pending", "scenario gate running", run_url)
    return True


def finish(
    gh: GitHub, number: int, sha: str, result: str, run_url: str, required: list[str]
) -> None:
    """Post ``merge-gate`` for the commit the scenario gate ran on."""
    pr = gh.pull(number, wait=False)
    if not targets_main(pr):
        base = (pr.get("base") or {}).get("ref")
        print(f"finish: #{number} targets `{base}`, not the default branch; no merge-gate")
        return
    still_ready = LABEL in {label["name"] for label in pr.get("labels", [])}
    if pr["head"]["sha"] != sha:
        print(f"finish: the head moved past {sha[:7]}; no status posted")
        return
    if result != "success":
        gh.status(sha, "failure", "scenario gate failed", run_url)
        return
    others = [n for n in gh.open_pulls_with_head(sha, fresh=True) if n != number]
    tier1 = tier1_problems(gh.check_runs(sha), required)
    if others:
        shared = ", ".join(f"#{n}" for n in others)
        gh.status(sha, "failure", f"head is also the head of open PR {shared}; close one", run_url)
    elif tier1:
        gh.status(sha, "failure", f"tier 1 is no longer green: {tier1[0]}", run_url)
    elif still_ready:
        from scripts.ci_pr_relevance import relevance_problems

        stale = relevance_problems(gh, pr)
        if stale:
            gh.status(sha, "pending", stale[0][:STATUS_LIMIT], run_url)
        else:
            gh.status(sha, "success", "reviewed, tier 1 and scenario gate passed", run_url)
    else:
        auto(gh, number, required, run_url)  # `ready` was removed: back to the automatic route


def revoke(gh: GitHub, sha: str, workflow: str, conclusion: str, run_url: str) -> None:
    """Reset ``merge-gate`` on ``sha`` while a tier-1 run there runs or after it failed."""
    if conclusion == "success":
        return
    try:
        # The revoke job has 5 minutes, two of them for the script fetch: bound the lookup so a
        # slow GitHub cannot use up the time the failure reset needs. ``call`` never holds a
        # non-success status write back by the deadline, so the reset still lands.
        gh.deadline = time.monotonic() + REVOKE_LOOKUP_S
        pulls = [gh.pull(number, wait=False) for number in gh.open_pulls_with_head(sha)]
    except (OSError, ValueError, http.client.HTTPException, BudgetSpent):
        # An unreadable base is not a reason to skip: today's reset must land, or a green gate
        # would outlive the tier-1 run that failed on its head. OSError covers URLError and a
        # timeout; the rest covers what ``call`` also raises (a truncated body, #1270, a reset
        # during the read, a non-JSON 200) and the bound above.
        pulls = []
    finally:
        gh.deadline = None
    if pulls and not any(targets_main(pull) for pull in pulls):
        base = (pulls[0].get("base") or {}).get("ref")
        print(f"revoke: {sha[:7]} targets `{base}`, not the default branch; tier 1 only")
        return
    if conclusion == "in_progress":
        gh.status(sha, "pending", f"{workflow} is running again")
        return
    gh.status(
        sha,
        "failure",
        f"{workflow} concluded {conclusion}; fix it and push",
        run_url,
    )


def main(argv: list[str] | None = None) -> int:
    """Entry point for the gate workflow."""
    parser = argparse.ArgumentParser(prog="ci_gate", description="ready label and merge gate")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("guard", help="handle a pull_request_target event")
    fin = sub.add_parser("finish", help="post merge-gate after the scenario gate")
    fin.add_argument("--pr", type=int, required=True)
    fin.add_argument("--sha", required=True)
    fin.add_argument("--result", choices=("success", "failure"), required=True)
    aut = sub.add_parser("auto", help="post merge-gate by the automatic route (no label)")
    aut.add_argument("--pr", type=int)
    aut.add_argument("--sha")
    aut.add_argument("--all", action="store_true", help="every PR the automatic route posted")
    rev = sub.add_parser("revoke", help="fail merge-gate after a failed tier-1 run")
    rev.add_argument("--sha", required=True)
    rev.add_argument("--workflow", required=True)
    rev.add_argument("--conclusion", required=True)
    args = parser.parse_args(argv)
    gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    run_url = f"{server}/{gh.repo}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"
    required = [c for c in os.environ.get("REQUIRED_CHECKS", "check").split(",") if c]
    if args.command == "guard":
        with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as fh:
            event = json.load(fh)
        proceed = guard(gh, event, required, run_url)
        _output("proceed", "true" if proceed else "false")
        _output("sha", event["pull_request"]["head"]["sha"])
        return 0
    if args.command == "auto":
        if args.all:
            sweep(gh, required, run_url)
        elif args.pr:
            auto(gh, args.pr, required, run_url)
        elif args.sha:
            auto_for_sha(gh, args.sha, required, run_url)
        else:
            parser.error("auto needs --pr or --sha")
        return 0
    if args.command == "revoke":
        revoke(gh, args.sha, args.workflow, args.conclusion, run_url)
        return 0
    finish(gh, args.pr, args.sha, args.result, run_url, required)
    return 0


if __name__ == "__main__":
    sys.exit(main())
