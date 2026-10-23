"""Mark a human-filed issue as the bot's to leave alone, and ask a maintainer to review it (#1260).

Run by ``.github/workflows/issue-triage.yml`` on ``issues: opened`` and by hand for one issue.
For an issue whose author is a person this adds the pair ``agent/human-only`` ("no bot") and
``status/review-needed`` — always both, never one alone — assigns the owner that
``.github/CODEOWNERS`` names when nobody is assigned yet, and posts one reminder comment that
@-mentions them. A bot-authored issue (dependency bumps, nightly/CI failures, review follow-ups)
is left exactly as it is.

The pair is applied once, when the issue opens: a maintainer who later removes one label is not
overridden by a re-run, which only repairs an issue that still carries half the pair once the
workflow is dispatched by hand. Re-running is idempotent — the labels are already there, the
assignee is kept and the comment is edited in place, never stacked (the search for that comment
pages until it is found, so a busy issue does not grow a second reminder). An issue that already
carries `agent/ok` is left alone: a maintainer's opt-in outranks this automation, which neither
contradicts it nor revokes it. The issue is read again immediately before the writes, so a grant
or an assignee set in the meantime is honoured too, and the assignees are read once more just
before the assignment. A login GitHub will not accept as an assignee (422) does not swallow the
reminder and is announced as a warning, while any other assignment failure is raised once the
reminder has landed, so the run goes red instead of reporting a half-done triage as success.

Issue text never reaches a shell or a comment: the comment is a fixed template and the only
variable in it is a login that came from ``CODEOWNERS`` and matched the login pattern.

Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

API = "https://api.github.com"
MARKER = "<!-- issue-triage -->"
BOT_LOGIN = "github-actions[bot]"
NO_BOT = "agent/human-only"
REVIEW = "status/review-needed"
OPT_IN = "agent/ok"
PAIR = (NO_BOT, REVIEW)
COMMENT_PAGES = 10  # 1000 comments; a short page ends the search earlier
UNASSIGNABLE = (422,)  # a login GitHub will not assign; a 404 means the issue is not visible
CATCH_ALL = frozenset({"*", "/*", "/**"})  # a pattern that also matches an issue, which has no path
LOGIN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")


def is_bot(user: dict[str, Any]) -> bool:
    """Whether the issue's author is a bot: GitHub's type, or a login that says so."""
    return user.get("type") == "Bot" or str(user.get("login", "")).endswith("[bot]")


def issue_owners(text: str) -> list[str]:
    """The user logins ``CODEOWNERS`` names for an issue, in file order.

    An issue has no path, so only a catch-all rule speaks for it, and gitignore semantics mean the
    last one wins. Team owners (``@org/team``) cannot be assigned to an issue and are skipped, as
    is anything that is not a plain login (``CODEOWNERS`` is data from the default branch).
    """
    owners: list[str] = []
    for line in text.splitlines():
        stripped = line.split("#", 1)[0].strip()
        parts = stripped.split()
        if len(parts) < 2 or parts[0] not in CATCH_ALL:
            continue
        owners = [
            name
            for name in (p[1:] for p in parts[1:] if p.startswith("@"))
            if "/" not in name and LOGIN.match(name)
        ]
    return owners


def comment_body(owners: list[str]) -> str:
    """The one reminder: what was applied, and who it is addressed to."""
    mention = " ".join(f"@{owner}" for owner in owners)
    return (
        f"{MARKER}\n"
        f"Human-filed issue: marked `{NO_BOT}` and `{REVIEW}` so the bot does not pick it up. "
        f"{mention}, this needs your review."
    )


def bot_comment(comments: list[dict[str, Any]]) -> dict[str, Any] | None:
    """This automation's own marker comment; a look-alike by anyone else is never taken for it."""
    for comment in comments:
        author = (comment.get("user") or {}).get("login")
        if author == BOT_LOGIN and str(comment.get("body", "")).startswith(MARKER):
            return comment
    return None


def bot_comment_of(gh: GitHub, number: int) -> dict[str, Any] | None:
    """The marker comment, paging until it is found or the comments end (bounded at 1000).

    An issue with more than a hundred comments keeps its reminder out of the first page, and a
    re-run that missed it would stack a second ping (#1260 F1).
    """
    for page in range(1, COMMENT_PAGES + 1):
        batch = gh.call("GET", f"/issues/{number}/comments?per_page=100&page={page}") or []
        mine = bot_comment(batch)
        if mine is not None or len(batch) < 100:
            return mine
    return None


class GitHub:
    """The REST calls the triage needs; the host follows the workflow's ``GITHUB_API_URL``."""

    def __init__(self, repo: str, token: str, api: str = "") -> None:
        self.repo = repo
        self.token = token
        self.api = (api or os.environ.get("GITHUB_API_URL") or API).rstrip("/")

    def call(self, method: str, path: str, body: Any = None) -> Any:
        """One REST call; returns parsed JSON (None for an empty body)."""
        data = json.dumps(body).encode() if body is not None else None
        tries = 3 if method in ("GET", "DELETE") else 1  # a write is never repeated blindly
        for attempt in range(tries):
            request = urllib.request.Request(
                f"{self.api}/repos/{self.repo}{path}", data, method=method
            )
            request.add_header("Authorization", f"Bearer {self.token}")
            request.add_header("Accept", "application/vnd.github+json")
            request.add_header("X-GitHub-Api-Version", "2022-11-28")
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    raw = response.read()
                return json.loads(raw) if raw else None
            except urllib.error.HTTPError as exc:
                if exc.code < 500 or attempt == tries - 1:
                    raise
            except (urllib.error.URLError, TimeoutError):
                if attempt == tries - 1:
                    raise
            time.sleep(2 * (attempt + 1))
        raise AssertionError("unreachable")


def run(gh: GitHub, number: int, codeowners_text: str) -> str:
    """Triage one issue; returns what happened (for the job log)."""
    issue = gh.call("GET", f"/issues/{number}")
    if "pull_request" in issue:
        return "skipped: a pull request"
    if is_bot(issue.get("user") or {}):
        return "skipped: a bot authored it"
    # Read again right before the writes, so a grant or an assignee set since the first read
    # is honoured rather than overwritten (#1260 F6).
    now = gh.call("GET", f"/issues/{number}")
    names = [label["name"] for label in now.get("labels", [])]
    if OPT_IN in names:
        # A maintainer's `agent/ok` outranks this automation: adding the veto beside it would
        # contradict it, and revoking a maintainer's grant is not the bot's call (#1260 F3).
        return f"skipped: a maintainer opted in with {OPT_IN}"
    missing = [name for name in PAIR if name not in names]
    if missing:
        # One call, so the pair can never be half applied (#1260).
        gh.call("POST", f"/issues/{number}/labels", {"labels": missing})
    owners = issue_owners(codeowners_text)
    if not owners:
        raise RuntimeError(
            "CODEOWNERS names no owner for an issue: give it a catch-all rule (`* @login`)"
        )
    body = comment_body(owners)
    mine = bot_comment_of(gh, number)
    if mine is None:
        gh.call("POST", f"/issues/{number}/comments", {"body": body})
    elif mine.get("body") != body:
        gh.call("PATCH", f"/issues/comments/{mine['id']}", {"body": body})
    assigned = bool(now.get("assignees"))
    if not assigned:
        # The reminder search above can page through a busy issue; read the assignees once more
        # right before the write, so a claim landing meanwhile is not joined (#1260 F7).
        assigned = bool(gh.call("GET", f"/issues/{number}").get("assignees"))
    if not assigned:
        try:
            gh.call("POST", f"/issues/{number}/assignees", {"assignees": owners[:1]})
            assigned = True
        except urllib.error.HTTPError as exc:
            if exc.code not in UNASSIGNABLE:
                # The reminder has landed; a failure that is not the login's fault must fail
                # the run rather than pass for a finished triage (#1260 F5, F8).
                raise
            # The reminder is the point of this workflow; an owner GitHub will not assign to
            # must not swallow it (#1260 F2). The annotation keeps a dead ping visible instead
            # of a green run that pages nobody (#1260 F8).
            print(f"::warning::could not assign {owners[0]}: HTTP {exc.code}", file=sys.stderr)
    result = f"triaged: {', '.join(PAIR)}; owner {', '.join(owners)}"
    return result if assigned else f"{result} (not assigned)"


def main(argv: list[str] | None = None) -> int:
    """CLI: ``ci_issue_triage.py --issue N --codeowners .github/CODEOWNERS``."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--issue", type=int, required=True)
    parser.add_argument("--codeowners", type=Path, required=True)
    args = parser.parse_args(argv)
    gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    try:
        result = run(gh, args.issue, args.codeowners.read_text(encoding="utf-8"))
    except (OSError, RuntimeError, urllib.error.URLError, TimeoutError) as exc:
        print(f"issue triage failed for #{args.issue}: {exc}", file=sys.stderr)
        return 1
    print(f"#{args.issue}: {result}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
