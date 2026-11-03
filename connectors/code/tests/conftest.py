"""Offline fixtures: real Git repos in a temp dir, and a fake GitHub behind an HTTP mock."""

import json
import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from ppma_code.github import GitHub

NOW = datetime(2026, 10, 19, 9, 0, tzinfo=UTC)
ME = "owner"
BOT = "ppma-bot"
"""The login of PPMA's own account (the acting token ``acting``)."""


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
        self.repository_hits: list[dict[str, Any]] = []
        self.repository_search: dict[str, str] = {}
        self.fail_repository_search = False
        self.incomplete_repository_search = False
        self.pulls: dict[int, dict[str, Any]] = {}
        self.reviews: dict[int, list[dict[str, Any]]] = {}
        self.checks: dict[str, list[dict[str, Any]]] = {}
        self.comments: dict[tuple[str, int], list[dict[str, Any]]] = {}
        """``("issues" | "pulls", number)`` → comments, as GitHub lists them."""
        self.writes: list[tuple[str, str, Any]] = []
        self.next_id = 100
        self.fail_delete = False
        self.fail_comments = False
        self.fail_open_issue = False
        self.fetched: list[int] = []
        """Items fetched by number (``/repos/o/r/issues/{n}``)."""
        self.closing: dict[int, list[dict[str, Any]]] = {}
        """Issue → the pull requests GraphQL says close it (``number``, ``state``, ``author``)."""
        self.fail_closing = False
        self.events: dict[int, list[dict[str, Any]]] = {}
        """Issue → its events (``assigned``, ``labeled``), as GitHub lists them."""
        self.now = "2026-10-19T09:00:05Z"
        """GitHub's time for a write."""
        self.fail_label = False
        self.fail_events = 0
        """How many event reads fail next."""
        self.race: Any = None
        """Called with the write after each claim write: a competitor acting meanwhile."""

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
        labels: tuple[str, ...] = (),
        body_text: str = "",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "number": number,
            "title": title,
            "body": body_text,
            "state": state,
            "comments": comments,
            "html_url": f"https://github.com/o/r/pull/{number}",
            "updated_at": updated,
            "user": {"login": author},
            "repository_url": "https://api.github.com/repos/o/r",
            "created_at": created,
            "closed_at": None if state == "open" else updated,
            "assignees": [{"login": login} for login in assignees],
            "labels": [{"name": name} for name in labels],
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

    def event(self, number: int, kind: str, at: str, *, actor: str = "bob", **fields: Any) -> None:
        """An issue event: ``assigned`` (``assignee``) or ``labeled`` (``label``), by ``actor``."""
        raw: dict[str, Any] = {"event": kind, "created_at": at, "actor": {"login": actor}}
        if "assignee" in fields:
            raw["assignee"] = {"login": fields["assignee"]}
        if "label" in fields:
            raw["label"] = {"name": fields["label"]}
        self.events.setdefault(number, []).append(raw)

    def _issue(self, number: int) -> dict[str, Any]:
        return next(h for h in self.hits if h["number"] == number)

    def _claim_write(self, request: httpx.Request, parts: list[str]) -> httpx.Response | None:
        """Comments, labels and assignees on an issue; ``None`` when it is none of those."""
        method = request.method
        who = BOT if request.headers["Authorization"] == "Bearer acting" else ME
        if parts[3] == "issues" and len(parts) == 6 and parts[4] == "comments":
            if method == "DELETE":
                comment_id = int(parts[5])
                for key, listed in self.comments.items():
                    self.comments[key] = [c for c in listed if c["id"] != comment_id]
                self.writes.append(("uncomment", "/" + "/".join(parts), None))
                return httpx.Response(204)
            return None
        if parts[3] != "issues" or len(parts) < 6:
            return None
        number = int(parts[4])
        body = json.loads(request.content) if request.content else {}
        if parts[5] == "comments" and method == "POST":
            self.comment(number, body["body"], at=self.now, author=who)
            created = self.comments[("issues", number)][-1]
            self.writes.append(("comment", str(number), body["body"]))
            self._raced("comment")
            return httpx.Response(201, json=created)
        hit = self._issue(number)
        if parts[5] == "labels" and method == "POST":
            if self.fail_label:
                return httpx.Response(502)
            for name in body["labels"]:
                if name not in [x["name"] for x in hit["labels"]]:
                    hit["labels"].append({"name": name})
                    self.event(number, "labeled", self.now, actor=who, label=name)
            self.writes.append(("label", str(number), body["labels"]))
            self._raced("label")
            return httpx.Response(200, json=hit["labels"])
        if parts[5] == "labels" and method == "DELETE":
            name = "/".join(parts[6:]).replace("%2F", "/")
            if name in [x["name"] for x in hit["labels"]]:
                self.event(number, "unlabeled", self.now, actor=who, label=name)
            hit["labels"] = [x for x in hit["labels"] if x["name"] != name]
            self.writes.append(("unlabel", str(number), name))
            return httpx.Response(200, json=hit["labels"])
        if parts[5] == "assignees" and method in ("POST", "DELETE"):
            names = body["assignees"]
            have = [a["login"] for a in hit["assignees"]]
            if method == "POST":
                for name in names:
                    if name not in have:
                        hit["assignees"].append({"login": name})
                        self.event(number, "assigned", self.now, actor=who, assignee=name)
                self.writes.append(("assign", str(number), names))
                self._raced("assign")
            else:
                hit["assignees"] = [a for a in hit["assignees"] if a["login"] not in names]
                self.writes.append(("unassign", str(number), names))
            return httpx.Response(201, json=hit)
        if parts[5] == "events" and method == "GET":
            if self.fail_events:
                self.fail_events -= 1
                return httpx.Response(502)
            return _paged(request, self.events.get(number, []))
        return None

    def _raced(self, write: str) -> None:
        if self.race is not None:
            race, self.race = self.race, None
            race(write)

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        parts = path.strip("/").split("/")
        if path == "/user":
            acting = request.headers["Authorization"] == "Bearer acting"
            return httpx.Response(200, json={"login": BOT if acting else ME})
        if len(parts) >= 5 and parts[0] == "repos":
            answer = self._claim_write(request, parts)
            if answer is not None:
                return answer
        if path == "/search/issues":
            query = request.url.params["q"].split()
            since = next((t.removeprefix("updated:>=") for t in query if "updated:" in t), "")
            hits = [
                h
                for h in self.hits
                if h["updated_at"] >= since and ("is:open" not in query or h["state"] == "open")
            ]
            return httpx.Response(200, json={"items": hits})
        if path == "/search/repositories":
            self.repository_search = dict(request.url.params)
            if self.fail_repository_search:
                return httpx.Response(502)
            return httpx.Response(
                200,
                json={
                    "items": self.repository_hits,
                    "incomplete_results": self.incomplete_repository_search,
                },
            )
        if method == "GET" and len(parts) == 6 and parts[5] == "comments":
            if self.fail_comments:
                return httpx.Response(502)
            since = request.url.params.get("since", "")
            listed = self.comments.get((parts[3], int(parts[4])), [])
            found = [c for c in listed if c["updated_at"] > since]
            if "page" in request.url.params and not since:
                return _paged(request, found)
            return httpx.Response(200, json=found)
        if method == "GET" and len(parts) == 5 and parts[3] == "issues":
            self.fetched.append(int(parts[4]))
            hit = next((h for h in self.hits if h["number"] == int(parts[4])), None)
            return httpx.Response(200, json=hit) if hit else httpx.Response(404)
        if method == "POST" and len(parts) == 4 and parts[0] == "repos" and parts[3] == "issues":
            if self.fail_open_issue:
                return httpx.Response(403)
            repo = f"{parts[1]}/{parts[2]}"
            body = json.loads(request.content)
            number = self.next_id
            self.next_id += 1
            hit = self.hit(
                number,
                pr=False,
                title=body.get("title", ""),
                body_text=body.get("body", ""),
                labels=tuple(body.get("labels", ())),
            )
            hit["html_url"] = f"https://github.com/{repo}/issues/{number}"
            self.writes.append(("open_issue", str(number), body))
            return httpx.Response(201, json=hit)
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
        if parts[-1] == "statuses":
            page = int(request.url.params.get("page", "1"))
            rows = getattr(self, "status_contexts", {}).get(parts[4], [])
            return httpx.Response(200, json=rows[(page - 1) * 100 : page * 100])
        if parts[-1] == "check-runs":
            page = int(request.url.params.get("page", "1"))
            runs = self.checks.get(parts[4], [])[(page - 1) * 100 : page * 100]
            return httpx.Response(200, json={"check_runs": runs})
        if path == "/graphql" and "closedByPullRequestsReferences" in str(request.content):
            if self.fail_closing:
                return httpx.Response(502)
            query = json.loads(request.content)["query"]
            numbers = [int(n) for n in re.findall(r"issue\(number: (\d+)\)", query)]
            repository = {
                f"i{n}": {"closedByPullRequestsReferences": {"nodes": self.closing.get(n, [])}}
                for n in numbers
            }
            return httpx.Response(200, json={"data": {"repository": repository}})
        if path == "/graphql":
            if "markPullRequestReadyForReview" in str(request.content):
                variables = json.loads(request.content)["variables"]
                number = int(variables["id"].removeprefix("PR"))
                self.pulls[number]["draft"] = False
                self.writes.append(("ready", path, variables))
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "markPullRequestReadyForReview": {
                                "pullRequest": {"id": variables["id"]}
                            }
                        }
                    },
                )
            self.writes.append(("thread", path, json.loads(request.content)["variables"]))
            return httpx.Response(200, json={"data": {}})
        return httpx.Response(404)

    def client(self, token: str = "token") -> GitHub:
        """The user's client; ``token="acting"`` is PPMA's own account (``BOT``)."""
        return GitHub(token, transport=httpx.MockTransport(self.handler))


def _paged(request: httpx.Request, listed: list[dict[str, Any]]) -> httpx.Response:
    """One page of 100, with GitHub's ``Link: rel="last"`` when there is more than one."""
    page = int(request.url.params.get("page", "1"))
    pages = max(1, -(-len(listed) // 100))
    headers = {}
    if pages > 1:
        headers["Link"] = f'<{request.url.copy_merge_params({"page": pages})}>; rel="last"'
    return httpx.Response(200, json=listed[(page - 1) * 100 : page * 100], headers=headers)


@pytest.fixture
def github() -> FakeGitHub:
    return FakeGitHub()
