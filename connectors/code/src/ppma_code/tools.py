"""The connector's three tools, drafts only (PPMA#430).

``draft_review_comment`` writes into a pending review the connector created; if the user already
has their own pending review on that PR, it refuses rather than touch the user's draft.
``discard_draft_review`` deletes only a pending review the connector created. ``pr_status``
reads. The runtime has applied the execution policy before any of these runs.
"""

from typing import Any, Literal

from pydantic import Field, ValidationError

from ppma_code.changes import payload
from ppma_code.github import GitHub, GitHubError, text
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


class Refused(Exception):
    """The tool will not do this; the message says why."""


class Tools:
    """Run tools against GitHub; remembers which pending reviews are its own.

    That memory is state the runtime saves (``dump``/``load``): GitHub shows a pending review
    created with the user's token as the user's own, so after a restart only this record tells
    PPMA's draft from the user's.
    """

    def __init__(self, github: GitHub) -> None:
        self.github = github
        self.own_reviews: dict[str, int] = {}

    def load(self, raw: dict[str, Any]) -> None:
        self.own_reviews = {str(k): int(v) for k, v in raw.get("own_reviews", {}).items()}

    def dump(self) -> dict[str, Any]:
        return {"own_reviews": dict(self.own_reviews)}

    async def run(self, name: str, args: dict[str, Any]) -> tuple[str, Any]:
        """``("executed", result)`` or ``("rejected", reason)``; GitHub failures raise."""
        try:
            if name == "draft_review_comment":
                return "executed", await self.draft(DraftComment.model_validate(args))
            if name == "discard_draft_review":
                return "executed", await self.discard(OnPr.model_validate(args))
            if name == "pr_status":
                return "executed", await self.status(OnPr.model_validate(args))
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

    async def status(self, args: OnPr) -> dict[str, Any]:
        try:
            hit = await self.github.issue(args.repo, args.number)
        except GitHubError as exc:
            raise Refused(str(exc)) from exc
        if "pull_request" not in hit:
            raise Refused(f"{args.key} is an issue, not a pull request.")
        item = await self.github.item(hit, detail=True)
        login = await self.github.me()
        bodies = dict(item.review_text)
        return {
            **payload(item, login),
            "failing": list(item.failing),
            "reviews": [_review(r, s, bodies.get(i)) for i, r, s in item.reviews],
        }


def _review(reviewer: str, state: str, raw: str | None) -> dict[str, Any]:
    body, truncated = text(raw)
    return {"reviewer": reviewer, "state": state, "body": body, "truncated": truncated}
