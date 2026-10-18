"""Offline fixtures: real Git repos in a temp dir, and a fake GitHub behind an HTTP mock."""

import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from ppma_code.github import GitHub

NOW = datetime(2026, 10, 19, 9, 0, tzinfo=UTC)
ME = "owner"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class Repo:
    """A throwaway Git repo; commits are made through the real ``git``."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True)
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str, cwd: Path | None = None) -> str:
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "T",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "T",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        }
        done = subprocess.run(
            ["git", *args],
            cwd=cwd or self.root,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        return done.stdout.strip()

    def commit(self, subject: str, cwd: Path | None = None) -> str:
        self.git("commit", "-q", "--allow-empty", "-m", subject, cwd=cwd)
        return self.git("rev-parse", "HEAD", cwd=cwd)


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    return Repo(tmp_path / "proj")


class FakeGitHub:
    """Issues, PRs, reviews and check runs in memory; records every write."""

    def __init__(self) -> None:
        self.hits: list[dict[str, Any]] = []
        self.pulls: dict[int, dict[str, Any]] = {}
        self.reviews: dict[int, list[dict[str, Any]]] = {}
        self.checks: dict[str, list[dict[str, Any]]] = {}
        self.comments: dict[tuple[str, int], list[dict[str, Any]]] = {}
        """``("issues" | "pulls", number)`` → comments, as GitHub lists them."""
        self.writes: list[tuple[str, str, Any]] = []
        self.next_id = 100
        self.fail_delete = False
        self.fail_comments = False
        self.fetched: list[int] = []
        """Items fetched by number (``/repos/o/r/issues/{n}``)."""

    def hit(
        self,
        number: int,
        *,
        pr: bool = True,
        state: str = "open",
        title: str = "T",
        author: str = ME,
        updated: str = "2026-10-19T08:00:00Z",
        comments: int = 0,
        merged: bool = False,
        created: str = "2026-10-01T00:00:00Z",
        assignees: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "number": number,
            "title": title,
            "state": state,
            "comments": comments,
            "html_url": f"https://github.com/o/r/pull/{number}",
            "updated_at": updated,
            "user": {"login": author},
            "repository_url": "https://api.github.com/repos/o/r",
            "created_at": created,
            "closed_at": None if state == "open" else updated,
            "assignees": [{"login": login} for login in assignees],
        }
        if pr:
            body["pull_request"] = {"merged_at": "2026-10-18T00:00:00Z" if merged else None}
            self.pulls.setdefault(
                number,
                {
                    "merged": merged,
                    "draft": False,
                    "state": state,
                    "head": {"sha": f"sha{number}"},
                    "requested_reviewers": [],
                },
            )
            self.reviews.setdefault(number, [])
        self.hits = [h for h in self.hits if h["number"] != number] + [body]
        return body

    def comment(
        self, number: int, body: str, *, at: str, author: str = "alice", line: int | None = None
    ) -> None:
        """A conversation comment, or with ``line`` a line comment on the PR's diff."""
        where = "pulls" if line is not None else "issues"
        raw: dict[str, Any] = {
            "id": self.next_id,
            "user": {"login": author},
            "body": body,
            "created_at": at,
            "updated_at": at,
            "html_url": f"https://github.com/o/r/pull/{number}#c{self.next_id}",
        }
        if line is not None:
            raw.update({"path": "a.py", "line": line, "pull_request_review_id": 55})
        self.next_id += 1
        self.comments.setdefault((where, number), []).append(raw)

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        parts = path.strip("/").split("/")
        if path == "/user":
            return httpx.Response(200, json={"login": ME})
        if path == "/search/issues":
            query = request.url.params["q"].split()
            since = next((t.removeprefix("updated:>=") for t in query if "updated:" in t), "")
            hits = [
                h
                for h in self.hits
                if h["updated_at"] >= since and ("is:open" not in query or h["state"] == "open")
            ]
            return httpx.Response(200, json={"items": hits})
        if method == "GET" and len(parts) == 6 and parts[5] == "comments":
            if self.fail_comments:
                return httpx.Response(502)
            since = request.url.params.get("since", "")
            listed = self.comments.get((parts[3], int(parts[4])), [])
            found = [c for c in listed if c["updated_at"] > since]
            return httpx.Response(200, json=found)
        if method == "GET" and len(parts) == 5 and parts[3] == "issues":
            self.fetched.append(int(parts[4]))
            hit = next((h for h in self.hits if h["number"] == int(parts[4])), None)
            return httpx.Response(200, json=hit) if hit else httpx.Response(404)
        if len(parts) >= 5 and parts[3] == "pulls":
            number = int(parts[4])
            if len(parts) == 5:
                return httpx.Response(200, json=self.pulls[number])
            reviews = self.reviews[number]
            if method == "GET":
                page = int(request.url.params.get("page", "1"))
                return httpx.Response(200, json=reviews[(page - 1) * 100 : page * 100])
            if method == "POST":
                body = json.loads(request.content)
                review = {
                    "id": self.next_id,
                    "node_id": f"R{self.next_id}",
                    "state": "PENDING",
                    "user": {"login": ME},
                    "body": body.get("body", ""),
                    "comments": body.get("comments", []),
                }
                self.next_id += 1
                reviews.append(review)
                self.writes.append(("start", path, body))
                return httpx.Response(200, json=review)
            review_id = int(parts[6])
            if method == "PUT":
                body = json.loads(request.content)
                next(r for r in reviews if r["id"] == review_id)["body"] = body["body"]
                self.writes.append(("update", path, body))
                return httpx.Response(200, json={})
            if method == "DELETE":
                if self.fail_delete:
                    return httpx.Response(502)
                self.reviews[number] = [r for r in reviews if r["id"] != review_id]
                self.writes.append(("delete", path, None))
                return httpx.Response(200, json={})
        if parts[-1] == "check-runs":
            page = int(request.url.params.get("page", "1"))
            runs = self.checks.get(parts[4], [])[(page - 1) * 100 : page * 100]
            return httpx.Response(200, json={"check_runs": runs})
        if path == "/graphql":
            self.writes.append(("thread", path, json.loads(request.content)["variables"]))
            return httpx.Response(200, json={"data": {}})
        return httpx.Response(404)

    def client(self) -> GitHub:
        return GitHub("token", transport=httpx.MockTransport(self.handler))


@pytest.fixture
def github() -> FakeGitHub:
    return FakeGitHub()
