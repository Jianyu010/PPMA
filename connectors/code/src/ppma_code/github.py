"""GitHub's REST API, just what the connector needs; the token never leaves this process.

Reads: the user's login, issues and pull requests that involve them updated since a time
(``/search/issues``), public repository search (``/search/repositories``), authenticated
repository directory and bounded UTF-8 source reads, their assignees, a pull
request's details, reviews and checks, and the comments written on an item since a time (issue
comments and a pull request's line comments).
Writes: the user's *pending* review (create, add a comment, delete), which GitHub shows to no one
else until the user submits it, and the claim calls of ``claiming.py`` (ADR-0039: a comment, a
label, an assignment). Every call is bounded and never follows redirects.
"""

import base64
import binascii
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx

from ppma_code.checks import summarize

API = "https://api.github.com"
MAX_REPOSITORY_FILE_BYTES = 1024 * 1024
"""Only GitHub Contents API text files up to 1 MiB may be read."""
MAX_REPOSITORY_OUTPUT_CHARS = 16_000
"""Characters returned by one file-read tool call (range reads paginate)."""
MAX_REPOSITORY_DIRECTORY_ENTRIES = 1000
"""GitHub Contents API's maximum entries per directory."""


def _contents_url(repo: str, path: str, *, root_allowed: bool = False) -> str:
    """Only literal GitHub repository paths; never arbitrary URLs or local filesystem paths."""
    names = repo.split("/")
    if (
        len(repo) > 200
        or len(names) != 2
        or any(part in {".", ".."} for part in names)
        or re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) is None
    ):
        raise GitHubError("Invalid GitHub repository; expected owner/name.")
    if not path and not root_allowed:
        raise GitHubError("A repository file path is required.")
    if path and (
        len(path) > 1024
        or path.startswith("/")
        or any(part in {"", ".", ".."} for part in path.split("/"))
        or any(char in path for char in ("\\", "?", "#", "%"))
        or any(ord(char) < 32 or ord(char) == 127 for char in path)
    ):
        raise GitHubError("Invalid repository path; use a relative slash-separated path.")
    suffix = f"/{quote(path, safe='/')}" if path else ""
    return f"/repos/{repo}/contents{suffix}"


def _contents_params(ref: str | None) -> dict[str, str]:
    if ref is None:
        return {}
    if not ref or len(ref) > 255 or any(ord(char) < 32 or ord(char) == 127 for char in ref):
        raise GitHubError("Invalid GitHub ref.")
    return {"ref": ref}


MAX_PAGES = 5
"""Search pages per poll (100 items each)."""
MAX_REVIEW_PAGES = 10
"""Review pages read per pull request (100 each); GitHub lists reviews oldest first."""
MAX_TEXT = 2000
"""Characters of a comment's or review's text kept; the rest is cut and marked ``truncated``."""
MAX_ISSUE_BODY = 8000
"""Characters of an issue's description kept: enough for a task statement, still bounded."""
MAX_COMMENTS = 20
"""New comments reported per item and poll (the newest)."""
MAX_COMMENT_PAGES = 2
"""Pages read per comment list and poll (100 each); the ``since`` window rarely fills one."""
CLAIM_MARK = "<!-- ppma-claim command="
"""How a claim comment of ``claiming.py`` begins its marker."""
CLOSING_BATCH = 50
"""Issues asked about in one GraphQL query for the pull requests that close them."""


class GitHubError(Exception):
    """GitHub refused or failed; the message is safe to show (no token, no response body)."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status
        """GitHub's HTTP status, or ``None`` when it was not reached."""


@dataclass(frozen=True)
class Item:
    """One issue or pull request as the connector last saw it."""

    repo: str
    number: int
    kind: str
    title: str
    url: str
    state: str
    author: str
    updated_at: str
    comments: int
    created_at: str = ""
    draft: bool = False
    head: str | None = None
    checks: str | None = None
    failing: tuple[str, ...] = ()
    reviews: tuple[tuple[int, str, str], ...] = ()
    """``(review id, reviewer, state)`` of submitted reviews."""
    requested: bool = False
    """The user is a requested reviewer."""
    assignees: tuple[str, ...] | None = None
    """Logins assigned, sorted; ``None`` in state saved before #717 (unknown, not none)."""
    review_text: tuple[tuple[int, str], ...] = ()
    """``(review id, body)`` of the submitted reviews read this poll; never saved."""
    labels: tuple[str, ...] = ()
    """Label names, sorted."""
    closing: tuple[tuple[int, str], ...] = ()
    """For an issue: ``(number, author)`` of the open pull requests that close it, sorted."""
    mine_at: str = ""
    """When the user last commented here, as far as the connector read (ISO; ``""``: unseen)."""

    @property
    def key(self) -> str:
        return f"{self.repo}#{self.number}"


class GitHub:
    """One token, one user."""

    def __init__(self, token: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._http = httpx.AsyncClient(
            base_url=API,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=20.0,
            transport=transport,
            follow_redirects=False,
        )
        self.login: str | None = None

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = await self._http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise GitHubError(f"GitHub is unreachable ({type(exc).__name__}).") from exc
        if response.status_code >= 300:
            raise GitHubError(
                f"GitHub refused {method} {path.split('?')[0]} ({response.status_code}).",
                status=response.status_code,
            )
        return response.json() if response.content else None

    async def list_repository_files(
        self,
        repo: str,
        path: str = "",
        *,
        ref: str | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        """List one directory using the linked user's authorization (private repos included)."""
        if offset < 0 or offset >= MAX_REPOSITORY_DIRECTORY_ENTRIES or not 1 <= limit <= 100:
            raise GitHubError("Invalid directory page; offset 0..999, limit 1..100.")
        endpoint = _contents_url(repo, path, root_allowed=True)
        raw = await self._call("GET", endpoint, params=_contents_params(ref))
        if not isinstance(raw, list):
            raise GitHubError("The requested repository path is not a directory.")
        if len(raw) > MAX_REPOSITORY_DIRECTORY_ENTRIES:
            raise GitHubError("GitHub returned an oversized directory listing.")
        if any(not isinstance(item, dict) for item in raw):
            raise GitHubError("GitHub returned a malformed directory listing.")
        entries = [
            {
                "name": str(item.get("name", "")),
                "path": str(item.get("path", "")),
                "type": str(item.get("type", "")),
                "sha": str(item.get("sha", "")),
                "size": item.get("size", 0),
            }
            for item in raw[offset : offset + limit]
        ]
        next_offset = offset + len(entries) if offset + len(entries) < len(raw) else None
        return {
            "repo": repo,
            "path": path,
            "ref": ref or "default",
            "entries": entries,
            "count": len(entries),
            "next_offset": next_offset,
            "incomplete": len(raw) == MAX_REPOSITORY_DIRECTORY_ENTRIES,
        }

    async def read_repository_file(
        self,
        repo: str,
        path: str,
        *,
        ref: str | None = None,
        start_line: int = 1,
        start_column: int = 1,
        max_lines: int = 120,
    ) -> dict[str, Any]:
        """Read a bounded UTF-8 window, with column pagination for minified single lines."""
        if start_line < 1 or start_column < 1 or not 1 <= max_lines <= 200:
            raise GitHubError("Invalid source window; line/column >= 1 and max_lines 1..200.")
        endpoint = _contents_url(repo, path)
        raw = await self._call("GET", endpoint, params=_contents_params(ref))
        if not isinstance(raw, dict) or raw.get("type") != "file":
            raise GitHubError("The requested repository path is not a regular file.")
        size = raw.get("size")
        if not isinstance(size, int) or size < 0:
            raise GitHubError("GitHub returned invalid file metadata.")
        if size > MAX_REPOSITORY_FILE_BYTES:
            raise GitHubError("Repository file exceeds the 1 MiB text-read limit.")
        if raw.get("encoding") != "base64" or not isinstance(raw.get("content"), str):
            raise GitHubError("GitHub did not return base64 source content.")
        encoded = "".join(raw["content"].split())
        if len(encoded) > ((MAX_REPOSITORY_FILE_BYTES + 2) // 3) * 4:
            raise GitHubError("Repository file exceeds the 1 MiB text-read limit.")
        try:
            data = base64.b64decode(encoded, validate=True)
            content = data.decode("utf-8")
        except (binascii.Error, UnicodeDecodeError) as exc:
            raise GitHubError("Repository file is binary or is not valid UTF-8.") from exc
        if len(data) > MAX_REPOSITORY_FILE_BYTES or b"\x00" in data:
            raise GitHubError("Repository file is binary or exceeds the text-read limit.")
        lines = content.splitlines(keepends=True)
        if start_line > max(1, len(lines)):
            raise GitHubError("start_line is beyond the end of the repository file.")
        if lines and start_column > len(lines[start_line - 1]):
            raise GitHubError("start_column is beyond the end of the source line.")
        if not lines and start_column != 1:
            raise GitHubError("start_column is beyond the end of the empty file.")

        selected: list[str] = []
        chars = 0
        index = start_line - 1
        column = start_column - 1
        visited = 0
        end_line = 0
        end_column = 0
        while index < len(lines) and visited < max_lines and chars < MAX_REPOSITORY_OUTPUT_CHARS:
            line = lines[index]
            part = line[column : column + MAX_REPOSITORY_OUTPUT_CHARS - chars]
            selected.append(part)
            chars += len(part)
            end_line = index + 1
            end_column = column + len(part)
            if end_column < len(line):
                # A partial long line stays on the same line; next_column makes progress.
                column = end_column
                break
            index += 1
            column = 0
            visited += 1
        next_line = index + 1 if index < len(lines) else None
        next_column = column + 1 if next_line is not None else None
        return {
            "repo": repo,
            "path": path,
            "ref": ref or "default",
            "sha": str(raw.get("sha", "")),
            "size": size,
            "total_lines": len(lines),
            "start_line": start_line if lines else 0,
            "start_column": start_column if lines else 0,
            "end_line": end_line,
            "end_column": end_column,
            "content": "".join(selected),
            "next_line": next_line,
            "next_column": next_column,
            "truncated": next_line is not None,
        }

    async def newest(self, path: str, pages: int) -> list[dict[str, Any]]:
        """The newest ``pages`` pages (100 each) of a list GitHub gives oldest first, oldest
        first: the first page tells, by its ``Link: rel="last"``, how many there are."""
        params = {"per_page": 100}
        try:
            first = await self._http.get(path, params={**params, "page": 1})
        except httpx.HTTPError as exc:
            raise GitHubError(f"GitHub is unreachable ({type(exc).__name__}).") from exc
        if first.status_code >= 300:
            raise GitHubError(
                f"GitHub refused GET {path} ({first.status_code}).", status=first.status_code
            )
        last_url = first.links.get("last", {}).get("url")
        last = int(httpx.URL(last_url).params.get("page", "1")) if last_url else 1
        out: list[dict[str, Any]] = [] if last > pages else list(first.json())
        for page in range(max(2, last - pages + 1), last + 1):
            out += await self._call("GET", path, params={**params, "page": page})
        return out

    async def call(self, method: str, path: str, **kwargs: Any) -> Any:
        """One REST call (for ``claiming.py``); raises :class:`GitHubError`."""
        return await self._call(method, path, **kwargs)

    async def me(self) -> str:
        if self.login is None:
            self.login = str((await self._call("GET", "/user"))["login"])
        return self.login

    async def involved(
        self, since: datetime | None, *, open_only: bool = False
    ) -> list[dict[str, Any]]:
        """Search hits for issues and PRs involving the user, updated since ``since`` (any time
        when ``None``), newest first (so the page cap drops the oldest)."""
        login = await self.me()
        query = f"involves:{login}"
        if since is not None:
            query += f" updated:>={since.strftime('%Y-%m-%dT%H:%M:%SZ')}"
        if open_only:
            query += " is:open"
        hits: list[dict[str, Any]] = []
        for page in range(1, MAX_PAGES + 1):
            body = await self._call(
                "GET",
                "/search/issues",
                params={
                    "q": query,
                    "sort": "updated",
                    "order": "desc",
                    "per_page": 100,
                    "page": page,
                },
            )
            hits.extend(body.get("items", []))
            if len(body.get("items", [])) < 100:
                break
        return hits

    async def search_repositories(
        self, query: str, *, min_stars: int, sort: str, limit: int
    ) -> list[dict[str, Any]]:
        """Search public repositories once; callers bound ``limit`` to GitHub's page ceiling."""
        terms = f"{query.strip()} is:public"
        if min_stars:
            terms = f"{terms} stars:>={min_stars}"
        body = await self._call(
            "GET",
            "/search/repositories",
            params={"q": terms, "sort": sort, "order": "desc", "per_page": limit, "page": 1},
        )
        if body.get("incomplete_results"):
            raise GitHubError("GitHub returned an incomplete repository search result.")
        return [
            {
                "full_name": str(hit.get("full_name", "")),
                "url": str(hit.get("html_url", "")),
                "description": str(hit.get("description") or "")[:500],
                "stars": int(hit.get("stargazers_count", 0)),
                "forks": int(hit.get("forks_count", 0)),
                "language": hit.get("language"),
                "topics": [str(topic) for topic in (hit.get("topics") or [])[:20]],
                "created_at": str(hit.get("created_at", "")),
                "updated_at": str(hit.get("updated_at", "")),
            }
            for hit in body.get("items", [])[:limit]
        ]

    async def issue(self, repo: str, number: int) -> dict[str, Any]:
        """One issue or PR in the search-hit shape."""
        return dict(await self._call("GET", f"/repos/{repo}/issues/{number}"))

    async def item(
        self,
        hit: dict[str, Any],
        *,
        detail: bool = False,
        pr_snapshot: dict[str, Any] | None = None,
        check_snapshot: tuple[str | None, tuple[str, ...]] | None = None,
    ) -> Item:
        """The view of one search hit. An open PR (or any with ``detail``) also gets its head,
        checks and reviews; a closed one is read from the hit alone, which keeps history cheap."""
        repo = "/".join(hit["repository_url"].split("/")[-2:])
        login = await self.me()
        base: dict[str, Any] = {
            "repo": repo,
            "number": int(hit["number"]),
            "title": str(hit["title"]),
            "url": str(hit["html_url"]),
            "author": str(hit["user"]["login"]),
            "updated_at": str(hit["updated_at"]),
            "created_at": str(hit.get("created_at", "")),
            "comments": int(hit.get("comments", 0)),
            "assignees": tuple(sorted(str(a["login"]) for a in hit.get("assignees") or ())),
            "labels": labels(hit),
        }
        if "pull_request" not in hit:
            return Item(kind="issue", state=str(hit["state"]), **base)
        if hit["state"] != "open" and not detail:
            merged = hit["pull_request"].get("merged_at") is not None
            return Item(kind="pr", state="merged" if merged else "closed", **base)
        pr = (
            pr_snapshot
            if pr_snapshot is not None
            else await self._call("GET", f"/repos/{repo}/pulls/{base['number']}")
        )
        reviews = await self._reviews(repo, base["number"])
        head = str(pr["head"]["sha"])
        checks, failing = (
            check_snapshot if check_snapshot is not None else await self.checks(repo, head)
        )
        submitted = [r for r in reviews if r.get("state") != "PENDING"]
        return Item(
            kind="pr",
            state="merged" if pr.get("merged") else str(pr["state"]),
            draft=bool(pr.get("draft")),
            head=head,
            checks=checks,
            failing=failing,
            reviews=tuple(
                (int(r["id"]), str(r["user"]["login"]), str(r["state"])) for r in submitted
            ),
            review_text=tuple((int(r["id"]), str(r.get("body") or "")) for r in submitted),
            requested=any(u.get("login") == login for u in pr.get("requested_reviewers", [])),
            **base,
        )

    async def comments(
        self, item: Item, after: str, *, conversation: bool, lines: bool
    ) -> tuple[list[dict[str, Any]], int, str]:
        """Comments others wrote on ``item`` after ``after`` (ISO time), oldest first: its
        conversation comments, and with ``lines`` a pull request's line comments
        (``kind: review_comment``). The newest ``MAX_COMMENTS`` of those read, each text cut to
        ``MAX_TEXT``, and how many were read in all. An issue's comment list
        (``/issues/{n}/comments``) takes no sort order and lists oldest first, so past
        ``MAX_COMMENT_PAGES`` pages in one window the shown ones are the newest read, not the
        newest written, and the count is of those read. Last, when the user's own newest comment
        read was written (``""``: none), a sign they are working on it (ADR-0039)."""
        paths = []
        if conversation:
            paths.append((f"/repos/{item.repo}/issues/{item.number}/comments", "comment"))
        if lines and item.kind == "pr":
            paths.append((f"/repos/{item.repo}/pulls/{item.number}/comments", "review_comment"))
        login = await self.me()
        found: list[dict[str, Any]] = []
        mine = ""
        for path, kind in paths:
            for page in range(1, MAX_COMMENT_PAGES + 1):
                batch = await self._call(
                    "GET", path, params={"since": after, "per_page": 100, "page": page}
                )
                new = [raw for raw in batch if str(raw["created_at"]) > after]
                own = [raw for raw in new if (raw.get("user") or {}).get("login") == login]
                # PPMA's own claim comment, written with the user's token, is neither news
                # nor the user's work
                theirs = [raw for raw in own if CLAIM_MARK not in str(raw.get("body") or "")]
                mine = max([mine, *(str(raw["created_at"]) for raw in theirs)])
                found += [_comment(raw, kind) for raw in new if raw not in own]
                if len(batch) < 100:
                    break
        found.sort(key=lambda c: (c["created_at"], c["id"]))
        return found[-MAX_COMMENTS:], len(found), mine

    async def closing(
        self, repo: str, numbers: list[int]
    ) -> dict[int, tuple[tuple[int, str], ...]]:
        """For each issue, ``(number, author)`` of the open pull requests that close it.

        One GraphQL query per ``CLOSING_BATCH`` issues; an issue GitHub does not return is left
        out (its last view stands)."""
        owner, name = repo.split("/", 1)
        out: dict[int, tuple[tuple[int, str], ...]] = {}
        for start in range(0, len(numbers), CLOSING_BATCH):
            batch = numbers[start : start + CLOSING_BATCH]
            fields = " ".join(
                f"i{n}: issue(number: {n}) {{ closedByPullRequestsReferences(first: 10,"
                " includeClosedPrs: false) { nodes { number state author { login } } } }"
                for n in batch
            )
            query = (
                "query($owner: String!, $name: String!) {"
                f" repository(owner: $owner, name: $name) {{ {fields} }} }}"
            )
            answer = await self._call(
                "POST",
                "/graphql",
                json={"query": query, "variables": {"owner": owner, "name": name}},
            )
            found = ((answer or {}).get("data") or {}).get("repository") or {}
            for n in batch:
                refs = (found.get(f"i{n}") or {}).get("closedByPullRequestsReferences")
                if refs is None:
                    continue
                out[n] = tuple(
                    sorted(
                        (int(pr["number"]), str((pr.get("author") or {}).get("login", "")))
                        for pr in refs.get("nodes") or ()
                        if pr.get("state") == "OPEN"
                    )
                )
        return out

    async def check_runs(self, repo: str, sha: str) -> tuple[list[dict[str, Any]], bool]:
        """Observed checks for one SHA and whether pagination was complete."""
        runs: list[dict[str, Any]] = []
        for page in range(1, MAX_PAGES + 1):
            body = await self._call(
                "GET",
                f"/repos/{repo}/commits/{sha}/check-runs",
                params={"per_page": 100, "page": page},
            )
            batch = body.get("check_runs", [])
            if not isinstance(batch, list) or any(not isinstance(r, dict) for r in batch):
                return runs, False
            for run in batch:
                if run.get("head_sha", sha) != sha:
                    return runs, False
            runs.extend(batch)
            if len(batch) < 100:
                break
        else:
            return runs, False
        return runs, True

    async def checks(self, repo: str, sha: str) -> tuple[str | None, tuple[str, ...]]:
        runs, complete = await self.check_runs(repo, sha)
        return summarize(runs, complete=complete)

    async def gate_runs(self, repo: str, sha: str) -> tuple[list[dict[str, Any]], bool]:
        """Check runs plus commit-status contexts (merge-gate is a status, not a check run)."""
        runs, complete = await self.check_runs(repo, sha)
        for page in range(1, MAX_PAGES + 1):
            batch = await self._call(
                "GET",
                f"/repos/{repo}/commits/{sha}/statuses",
                params={"per_page": 100, "page": page},
            )
            if not isinstance(batch, list) or any(not isinstance(s, dict) for s in batch):
                return runs, False
            for status in batch:
                state = status.get("state")
                runs.append(
                    {
                        "id": status.get("id"),
                        "name": status.get("context"),
                        "app": {"id": "commit-status"},
                        "head_sha": sha,
                        "status": "completed"
                        if state in ("success", "failure", "error")
                        else "in_progress",
                        "conclusion": "success"
                        if state == "success"
                        else "failure"
                        if state in ("failure", "error")
                        else None,
                    }
                )
            if len(batch) < 100:
                return runs, complete
        return runs, False

    async def ready_for_review(self, repo: str, number: int, expected_head: str) -> dict[str, Any]:
        """Promote an exact open draft, then read back the resulting state; never merge."""
        pr = dict(await self._call("GET", f"/repos/{repo}/pulls/{number}"))
        if pr.get("state") != "open" or pr.get("head", {}).get("sha") != expected_head:
            raise GitHubError("PR is closed or its head changed; read pr_status again")
        if pr.get("draft"):
            node = pr.get("node_id")
            if not isinstance(node, str) or not node:
                raise GitHubError("GitHub did not return a PR node id")
            reply = await self._call(
                "POST",
                "/graphql",
                json={
                    "query": (
                        "mutation($id:ID!){markPullRequestReadyForReview("
                        "input:{pullRequestId:$id}){pullRequest{id}}}"
                    ),
                    "variables": {"id": node},
                },
            )
            if reply.get("errors") or not reply.get("data", {}).get(
                "markPullRequestReadyForReview"
            ):
                raise GitHubError("GitHub did not confirm ready-for-review")
        fresh = dict(await self._call("GET", f"/repos/{repo}/pulls/{number}"))
        if (
            fresh.get("draft")
            or fresh.get("head", {}).get("sha") != expected_head
            or fresh.get("state") != "open"
        ):
            raise GitHubError(
                "PR state/head changed during ready-for-review; inspect it before retrying"
            )
        return {
            "repo": repo,
            "number": number,
            "head": expected_head,
            "draft": False,
            "url": fresh.get("html_url"),
            "state": "open",
        }

    async def pending_review(self, repo: str, number: int) -> dict[str, Any] | None:
        """The user's pending review on a PR (GitHub returns it only to its author)."""
        login = await self.me()
        reviews = await self._reviews(repo, number)
        return next(
            (r for r in reviews if r.get("state") == "PENDING" and r["user"]["login"] == login),
            None,
        )

    async def _reviews(self, repo: str, number: int) -> list[dict[str, Any]]:
        """Every review of a pull request (up to ``MAX_REVIEW_PAGES`` pages)."""
        reviews: list[dict[str, Any]] = []
        for page in range(1, MAX_REVIEW_PAGES + 1):
            batch = await self._call(
                "GET",
                f"/repos/{repo}/pulls/{number}/reviews",
                params={"per_page": 100, "page": page},
            )
            reviews.extend(batch)
            if len(batch) < 100:
                break
        return reviews

    async def start_review(
        self, repo: str, number: int, body: str, comment: dict[str, Any] | None
    ) -> dict[str, Any]:
        """Create a pending review (no ``event``, so nothing is submitted)."""
        payload: dict[str, Any] = {"body": "" if comment else body}
        if comment:
            payload["comments"] = [comment]
        return dict(await self._call("POST", f"/repos/{repo}/pulls/{number}/reviews", json=payload))

    async def add_to_review(
        self,
        review: dict[str, Any],
        body: str,
        comment: dict[str, Any] | None,
        repo: str,
        number: int,
    ) -> None:
        """Add to a pending review: a line comment (GraphQL) or the review's own text."""
        if comment is None:
            text = f"{review.get('body') or ''}\n\n{body}".strip()
            await self._call(
                "PUT", f"/repos/{repo}/pulls/{number}/reviews/{review['id']}", json={"body": text}
            )
            return
        mutation = (
            "mutation($review: ID!, $path: String!, $line: Int!, $side: DiffSide!,"
            " $body: String!) { addPullRequestReviewThread(input: {pullRequestReviewId: $review,"
            " path: $path, line: $line, side: $side, body: $body}) { thread { id } } }"
        )
        answer = await self._call(
            "POST",
            "/graphql",
            json={"query": mutation, "variables": {"review": review["node_id"], **comment}},
        )
        if answer.get("errors"):
            raise GitHubError("GitHub refused the line comment.")

    async def delete_review(self, repo: str, number: int, review_id: int) -> None:
        await self._call("DELETE", f"/repos/{repo}/pulls/{number}/reviews/{review_id}")

    async def open_issue(
        self,
        repo: str,
        title: str,
        body: str,
        labels: list[str] | None = None,
    ) -> dict[str, Any]:
        """Create a new issue on GitHub with the linked user's authorization."""
        payload: dict[str, Any] = {"title": title, "body": body}
        if labels:
            payload["labels"] = list(labels)
        hit = await self._call("POST", f"/repos/{repo}/issues", json=payload)
        if not isinstance(hit, dict) or "number" not in hit:
            raise GitHubError("GitHub returned an invalid issue creation response.")
        return hit


def labels(hit: dict[str, Any]) -> tuple[str, ...]:
    """A search hit's label names, sorted."""
    raw = hit.get("labels") or ()
    return tuple(sorted(str(x["name"] if isinstance(x, dict) else x) for x in raw))


def text(raw: str | None) -> tuple[str, bool]:
    """A comment's or review's text, cut to ``MAX_TEXT``, and whether it was cut."""
    body = raw or ""
    return body[:MAX_TEXT], len(body) > MAX_TEXT


def issue_body(raw: dict[str, Any]) -> tuple[str, bool]:
    """An issue's description, cut to ``MAX_ISSUE_BODY``, and whether it was cut."""
    body = str(raw.get("body") or "")
    return body[:MAX_ISSUE_BODY], len(body) > MAX_ISSUE_BODY


def _comment(raw: dict[str, Any], kind: str) -> dict[str, Any]:
    body, truncated = text(raw.get("body"))
    out: dict[str, Any] = {
        "id": int(raw["id"]),
        "kind": kind,
        "author": str((raw.get("user") or {}).get("login", "")),
        "created_at": str(raw["created_at"]),
        "url": str(raw.get("html_url", "")),
        "body": body,
        "truncated": truncated,
    }
    if kind == "review_comment":
        out["path"] = str(raw.get("path", ""))
        out["line"] = raw.get("line") or raw.get("original_line")
        if raw.get("pull_request_review_id") is not None:
            out["review"] = int(raw["pull_request_review_id"])
    return out
