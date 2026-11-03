"""The connector's tools: GitHub source reads (#1536), drafts (#430) and issue claims (ADR-0039).

``draft_review_comment`` writes into a pending review the connector created; if the user already
has their own pending review on that PR, it refuses rather than touch the user's draft.
``discard_draft_review`` deletes only a pending review the connector created. ``pr_status`` and
``issue_status`` read, the second including the issue's description a task needs.
``claim_issue`` and ``release_claim`` take an issue for PPMA and give it back
(``claiming.py``); they are the only writes others see. The runtime has applied the execution
policy before any of these runs.
"""

import re
from typing import Any, Literal

from pydantic import ConfigDict, Field, ValidationError, field_validator, model_validator

from ppma_code.changes import payload
from ppma_code.checks import gate_evidence, summarize
from ppma_code.claiming import Claimer, Refused
from ppma_code.github import GitHub, GitHubError, issue_body, text
from ppma_code.holders import Claim
from ppma_contracts.base import ContractModel, NonEmptyStr


class OnPr(ContractModel):
    repo: NonEmptyStr = Field(pattern=r"^[\w.-]+/[\w.-]+$")
    number: int = Field(ge=1)

    @property
    def key(self) -> str:
        return f"{self.repo}#{self.number}"


class DraftComment(OnPr):
    body: NonEmptyStr
    path: NonEmptyStr | None = None
    line: int | None = Field(default=None, ge=1)
    side: Literal["LEFT", "RIGHT"] = "RIGHT"
    """The diff side a line comment is on: ``LEFT`` for a removed line, else ``RIGHT``."""


class PrStatus(OnPr):
    required_checks: list[str] = Field(default_factory=list, max_length=50)


class ReadyForReview(OnPr):
    expected_head: str = Field(pattern=r"^[0-9a-f]{40,64}$")


class OnIssue(OnPr):
    """An issue (the claim tools refuse a pull request), named by its work URI as the Core
    sends it (``{"work": "code://github/o/r/issues/7"}``, contract §5) or by repo and number."""

    @model_validator(mode="before")
    @classmethod
    def _from_work(cls, raw: Any) -> Any:
        if not isinstance(raw, dict) or raw.get("work") is None:
            return raw
        found = _WORK.match(str(raw["work"]))
        if found is None:
            raise ValueError("work must be code://github/<owner>/<repo>/issues/<number>")
        repo, number = found["repo"], int(found["number"])
        if raw.get("repo", repo) != repo or raw.get("number", number) != number:
            raise ValueError("work names another issue than repo and number")
        return {**raw, "repo": repo, "number": number}


class RepositoryTarget(ContractModel):
    """One GitHub repository addressed with the linked account's token."""

    # Tool inputs have additionalProperties: false; contract message readers stay tolerant.
    model_config = ConfigDict(extra="forbid", frozen=True)

    repo: NonEmptyStr = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", max_length=200)
    ref: str | None = Field(default=None, min_length=1, max_length=255)

    @field_validator("repo")
    @classmethod
    def _repo_not_dot_segments(cls, value: str) -> str:
        if any(part in {".", ".."} for part in value.split("/")):
            raise ValueError("repo must be owner/name")
        return value

    @field_validator("ref")
    @classmethod
    def _safe_ref(cls, value: str | None) -> str | None:
        if value is not None and any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("ref must not contain control characters")
        return value


def _safe_repository_path(value: str) -> str:
    if value and (
        value.startswith("/")
        or any(part in {"", ".", ".."} for part in value.split("/"))
        or any(char in value for char in ("\\", "?", "#", "%"))
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise ValueError("path must be a relative slash-separated repository path")
    return value


class RepositoryDirectory(RepositoryTarget):
    path: str = Field(default="", max_length=1024)
    offset: int = Field(default=0, ge=0, le=999)
    limit: int = Field(default=100, ge=1, le=100)

    @field_validator("path")
    @classmethod
    def _safe_path(cls, value: str) -> str:
        return _safe_repository_path(value)


class RepositoryFile(RepositoryTarget):
    path: NonEmptyStr = Field(max_length=1024)
    start_line: int = Field(default=1, ge=1)
    start_column: int = Field(default=1, ge=1)
    max_lines: int = Field(default=120, ge=1, le=200)

    @field_validator("path")
    @classmethod
    def _safe_path(cls, value: str) -> str:
        return _safe_repository_path(value)


class RepositorySearch(ContractModel):
    query: NonEmptyStr = Field(min_length=1, max_length=200)
    min_stars: int = Field(default=0, ge=0, le=100_000_000)
    sort: Literal["stars", "updated"] = "stars"
    limit: int = Field(default=10, ge=1, le=30)

    @field_validator("query")
    @classmethod
    def _query_is_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("query must contain a search term")
        if re.search(r"(?i)(?:^|\s)-?(?:is|visibility)\s*:", value):
            raise ValueError("query must not set is: or visibility: qualifiers (public only)")
        return value


class OpenIssue(ContractModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    repo: NonEmptyStr = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", max_length=200)
    title: NonEmptyStr = Field(max_length=1024)
    body: str = Field(max_length=65536)
    labels: list[NonEmptyStr] = Field(default_factory=list, max_length=100)

    @field_validator("repo")
    @classmethod
    def _repo_not_dot_segments(cls, value: str) -> str:
        if any(part in {".", ".."} for part in value.split("/")):
            raise ValueError("repo must be owner/name")
        return value

    @field_validator("title")
    @classmethod
    def _title_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("title must not be blank")
        return value


_WORK = re.compile(r"^code://github/(?P<repo>[\w.-]+/[\w.-]+)/issues/(?P<number>[1-9]\d*)$")


class Tools:
    """Run tools against GitHub; remembers which pending reviews are its own.

    That memory is state the runtime saves (``dump``/``load``): GitHub shows a pending review
    created with the user's token as the user's own, so after a restart only this record tells
    PPMA's draft from the user's.
    """

    def __init__(
        self, github: GitHub, acting: GitHub | None = None, acting_login: str | None = None
    ) -> None:
        self.github = github
        self.claimer = Claimer(github, acting, acting_login)
        self.own_reviews: dict[str, int] = {}
        self.claims: dict[str, Claim] = {}
        """PPMA's claims, by item key; like its reviews, GitHub shows them as the user's."""

    @property
    def acting_login(self) -> str | None:
        """The login of PPMA's own account, when claims are made with it."""
        return self.claimer.acting_login

    def load(self, raw: dict[str, Any]) -> None:
        self.own_reviews = {str(k): int(v) for k, v in raw.get("own_reviews", {}).items()}
        self.claims = {str(k): Claim(**v) for k, v in raw.get("claims", {}).items()}

    def dump(self) -> dict[str, Any]:
        return {
            "own_reviews": dict(self.own_reviews),
            "claims": {k: vars(v) for k, v in self.claims.items()},
        }

    async def run(self, name: str, args: dict[str, Any], command_id: str = "") -> tuple[str, Any]:
        """``("executed", result)`` or ``("rejected", reason)``; GitHub failures raise."""
        try:
            if name == "claim_issue":
                return "executed", await self.claim(OnIssue.model_validate(args), command_id)
            if name == "release_claim":
                return "executed", await self.release(OnIssue.model_validate(args))
            if name == "open_issue":
                return "executed", await self.open_issue(OpenIssue.model_validate(args))
            if name == "draft_review_comment":
                return "executed", await self.draft(DraftComment.model_validate(args))
            if name == "discard_draft_review":
                return "executed", await self.discard(OnPr.model_validate(args))
            if name == "pr_status":
                return "executed", await self.status(PrStatus.model_validate(args))
            if name == "ready_for_review":
                ready = ReadyForReview.model_validate(args)
                try:
                    return "executed", await self.github.ready_for_review(
                        ready.repo, ready.number, ready.expected_head
                    )
                except GitHubError as exc:
                    raise Refused(str(exc)) from exc
            if name == "issue_status":
                return "executed", await self.issue_status(OnIssue.model_validate(args))
            if name == "search_repositories":
                return "executed", await self.search_repositories(
                    RepositorySearch.model_validate(args)
                )
            if name == "list_repository_files":
                return "executed", await self.list_repository_files(
                    RepositoryDirectory.model_validate(args)
                )
            if name == "read_repository_file":
                return "executed", await self.read_repository_file(
                    RepositoryFile.model_validate(args)
                )
        except ValidationError as exc:
            return "rejected", f"Invalid arguments: {exc.errors()}"
        except Refused as exc:
            return "rejected", str(exc)
        return "rejected", f"code has no tool {name}."

    async def draft(self, args: DraftComment) -> dict[str, Any]:
        if (args.path is None) != (args.line is None):
            raise Refused("A line comment needs both path and line.")
        comment = (
            {"path": args.path, "line": args.line, "side": args.side, "body": args.body}
            if args.path is not None
            else None
        )
        pending = await self.github.pending_review(args.repo, args.number)
        own = self.own_reviews.get(args.key)
        if pending is not None and pending["id"] != own:
            raise Refused("You have your own pending review on this pull request; PPMA leaves it.")
        if pending is None:
            pending = await self.github.start_review(args.repo, args.number, args.body, comment)
            self.own_reviews[args.key] = int(pending["id"])
        else:
            await self.github.add_to_review(pending, args.body, comment, args.repo, args.number)
        return {
            "review_id": int(pending["id"]),
            "pending": True,
            "url": f"https://github.com/{args.repo}/pull/{args.number}",
        }

    async def discard(self, args: OnPr) -> dict[str, Any]:
        own = self.own_reviews.get(args.key)
        if own is None:
            raise Refused("PPMA has no draft review on this pull request.")
        pending = await self.github.pending_review(args.repo, args.number)
        if pending is None or pending["id"] != own:
            self.own_reviews.pop(args.key)
            raise Refused("The draft is gone: it was submitted or deleted already.")
        await self.github.delete_review(args.repo, args.number, own)  # kept if this fails
        self.own_reviews.pop(args.key)
        return {"review_id": own, "discarded": True}

    async def claim(self, args: OnIssue, command_id: str) -> dict[str, Any]:
        held = self.claims.get(args.key)
        claim = await self.claimer.claim(args.repo, args.number, command_id, held)
        self.claims[args.key] = claim
        return {"claimed": True, "work": _work(args), "via": claim.via, "command": claim.command}

    async def release(self, args: OnIssue) -> dict[str, Any]:
        await self.claimer.release(args.repo, args.number, self.claims.get(args.key))
        self.claims.pop(args.key, None)
        return {"released": True, "work": _work(args)}

    async def status(self, args: PrStatus) -> dict[str, Any]:
        try:
            hit = await self.github.issue(args.repo, args.number)
        except GitHubError as exc:
            raise Refused(str(exc)) from exc
        if "pull_request" not in hit:
            raise Refused(f"{args.key} is an issue, not a pull request.")
        pr = dict(await self.github._call("GET", f"/repos/{args.repo}/pulls/{args.number}"))
        runs, complete = await self.github.gate_runs(args.repo, str(pr["head"]["sha"]))
        item = await self.github.item(
            hit, detail=True, pr_snapshot=pr, check_snapshot=summarize(runs, complete=complete)
        )
        login = await self.github.me()
        bodies = dict(item.review_text)
        # This second PR read brackets all paginated checks/statuses and review reads. It is
        # intentional: a changed head must invalidate the evidence gathered for the old SHA.
        fresh = await self.github._call("GET", f"/repos/{args.repo}/pulls/{args.number}")
        return {
            **payload(item, login),
            "failing": list(item.failing),
            "reviews": [_review(r, s, bodies.get(i)) for i, r, s in item.reviews],
            "gate": gate_evidence(
                runs,
                args.required_checks,
                item.head or "",
                complete=complete,
                draft=bool(fresh.get("draft")),
                unchanged=fresh.get("head", {}).get("sha") == item.head
                and fresh.get("state") == "open",
            ),
        }

    async def issue_status(self, args: OnIssue) -> dict[str, Any]:
        """An issue as a task states it, description included; a pull request is refused.

        The sensor reports an item's title and comments, never its description, so this is how a
        delegation learns what an issue asks for before a mission is dispatched on it.
        """
        try:
            hit = await self.github.issue(args.repo, args.number)
        except GitHubError as exc:
            raise Refused(str(exc)) from exc
        if "pull_request" in hit:
            raise Refused(f"{args.key} is a pull request, not an issue; use pr_status.")
        item = await self.github.item(hit)
        login = await self.github.me()
        body, truncated = issue_body(hit)
        return {**payload(item, login), "body": body, "truncated": truncated}

    async def list_repository_files(self, args: RepositoryDirectory) -> dict[str, Any]:
        return await self.github.list_repository_files(
            args.repo, args.path, ref=args.ref, offset=args.offset, limit=args.limit
        )

    async def read_repository_file(self, args: RepositoryFile) -> dict[str, Any]:
        return await self.github.read_repository_file(
            args.repo,
            args.path,
            ref=args.ref,
            start_line=args.start_line,
            start_column=args.start_column,
            max_lines=args.max_lines,
        )

    async def search_repositories(self, args: RepositorySearch) -> dict[str, Any]:
        """Return bounded public GitHub candidates; GitHub errors propagate as failed commands."""
        repositories = await self.github.search_repositories(
            args.query, min_stars=args.min_stars, sort=args.sort, limit=args.limit
        )
        return {"query": args.query, "count": len(repositories), "repositories": repositories}

    async def open_issue(self, args: OpenIssue) -> dict[str, Any]:
        try:
            hit = await self.github.open_issue(
                args.repo, args.title, args.body, args.labels or None
            )
        except GitHubError as exc:
            raise Refused(str(exc)) from exc
        number = int(hit["number"])
        return {
            "number": number,
            "work": f"code://github/{args.repo}/issues/{number}",
            "url": str(hit.get("html_url") or f"https://github.com/{args.repo}/issues/{number}"),
        }


def _work(args: OnIssue) -> str:
    return f"code://github/{args.repo}/issues/{args.number}"


def _review(reviewer: str, state: str, raw: str | None) -> dict[str, Any]:
    body, truncated = text(raw)
    return {"reviewer": reviewer, "state": state, "body": body, "truncated": truncated}
