"""GitHub's REST API, just what the connector needs; the token never leaves this process.

Reads: the user's login, issues and pull requests that involve them updated since a time
(``/search/issues``), a pull request's details, reviews and checks. Writes: only the user's
*pending* review (create, add a comment, delete), which GitHub shows to no one else until the
user submits it. Every call is bounded and never follows redirects.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

API = "https://api.github.com"
MAX_PAGES = 5
"""Search pages per poll (100 items each)."""
MAX_REVIEW_PAGES = 10
"""Review pages read per pull request (100 each); GitHub lists reviews oldest first."""


class GitHubError(Exception):
    """GitHub refused or failed; the message is safe to show (no token, no response body)."""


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
        if response.status_code >= 400:
            raise GitHubError(
                f"GitHub refused {method} {path.split('?')[0]} ({response.status_code})."
            )
        return response.json() if response.content else None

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

    async def issue(self, repo: str, number: int) -> dict[str, Any]:
        """One issue or PR in the search-hit shape."""
        return dict(await self._call("GET", f"/repos/{repo}/issues/{number}"))

    async def item(self, hit: dict[str, Any], *, detail: bool = False) -> Item:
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
        }
        if "pull_request" not in hit:
            return Item(kind="issue", state=str(hit["state"]), **base)
        if hit["state"] != "open" and not detail:
            merged = hit["pull_request"].get("merged_at") is not None
            return Item(kind="pr", state="merged" if merged else "closed", **base)
        pr = await self._call("GET", f"/repos/{repo}/pulls/{base['number']}")
        reviews = await self._reviews(repo, base["number"])
        head = str(pr["head"]["sha"])
        checks, failing = await self.checks(repo, head)
        return Item(
            kind="pr",
            state="merged" if pr.get("merged") else str(pr["state"]),
            draft=bool(pr.get("draft")),
            head=head,
            checks=checks,
            failing=failing,
            reviews=tuple(
                (int(r["id"]), str(r["user"]["login"]), str(r["state"]))
                for r in reviews
                if r.get("state") != "PENDING"
            ),
            requested=any(u.get("login") == login for u in pr.get("requested_reviewers", [])),
            **base,
        )

    async def checks(self, repo: str, sha: str) -> tuple[str | None, tuple[str, ...]]:
        """``passing``, ``failing``, ``pending`` or ``None`` (no checks), and the failing names."""
        runs: list[dict[str, Any]] = []
        for page in range(1, MAX_PAGES + 1):
            body = await self._call(
                "GET",
                f"/repos/{repo}/commits/{sha}/check-runs",
                params={"per_page": 100, "page": page},
            )
            batch = body.get("check_runs", [])
            runs.extend(batch)
            if len(batch) < 100:
                break
        else:
            return "pending", ()  # more runs than read: no verdict from part of them
        if not runs:
            return None, ()
        failing = tuple(
            sorted(
                str(r["name"])
                for r in runs
                if r.get("conclusion") in {"failure", "timed_out", "cancelled", "action_required"}
            )
        )
        if failing:
            return "failing", failing
        if any(r.get("status") != "completed" or r.get("conclusion") == "stale" for r in runs):
            return "pending", ()  # a stale run is waiting to be run again, not a pass
        return "passing", ()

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
