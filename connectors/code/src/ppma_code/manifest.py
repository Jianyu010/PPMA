"""What the connector tells PPMA it can do (docs/contract.md §5).

Senses: the user's local Git activity and the GitHub issues and pull requests that involve them.
It also exposes authenticated read-only GitHub directory/source tools (#1536).
Acts as drafts (PPMA#430): it adds to a pending review it created, which only the user sees
until they submit it, and it can discard that review. Its only public writes claim an issue for
PPMA and give it back (ADR-0039): a marked comment and the ``status/claimed`` label, or an
assignment of PPMA's own account. It never submits, sends, merges, closes or comments otherwise.
It reports who holds each open item as ``app.holder`` (a standard event, not declared here).
Every event is ``personal`` for the flow policy (ADR-0033) until a label for work data exists.

Thresholds (ADR-0006): drafting runs at 0.5, the confidence an uncalibrated PPMA gives every
command (a draft is invisible to others and can be discarded); discarding needs 0.7; claiming
0.8, so a less confident claim is asked; releasing PPMA's own claim 0.5.

``acts_as`` is ``user`` (PPMA writes with the user's token), or ``own_account`` with an acting
token of another login (:func:`manifest`).
"""

from typing import Any

from ppma_contracts.flow import Sensitivity
from ppma_contracts.manifest import (
    ActsAs,
    AppManifest,
    EventTypeDecl,
    ToolDecl,
    ToolEffect,
    ToolHolding,
)

APP = "code"
VERSION = "0.1.0"


def _object(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


_S = {"type": "string"}
_SN = {"type": ["string", "null"]}
_N = {"type": "integer"}
_B = {"type": "boolean"}
_REPO = {"type": "string", "description": "owner/name on GitHub, or the folder name locally."}
_LOGINS = {"type": "array", "items": _S}
_TRUNCATED = {**_B, "description": "The text was longer and is cut to 2000 characters."}
COMMENT = _object(
    {
        "id": _N,
        "kind": {
            "enum": ["comment", "review_comment"],
            "description": "comment: on the conversation; review_comment: on a line of the diff.",
        },
        "author": _S,
        "created_at": _S,
        "url": _S,
        "body": _S,
        "truncated": _TRUNCATED,
        "path": _S,
        "line": {"type": ["integer", "null"]},
        "review": {**_N, "description": "The review a line comment belongs to."},
    },
    ["id", "kind", "author", "created_at", "body"],
)

ALSO = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {"type": _S, "occurred_at": _S},
        "required": ["type", "occurred_at"],
    },
    "description": "Other changes of the same item settled into this report (#1147), oldest "
    "first, at most 20: each change's type, time and own fields; the item's view is this "
    "event's.",
}
ALSO_OMITTED = {
    **_N,
    "description": "How many older changes the `also` list left out beyond its 20, "
    "the newest kept (#1160); a re-folded settled report adds the omissions it "
    "already recorded (#1234).",
}
ALSO_OMITTED_TYPES = {
    "type": "object",
    "additionalProperties": _N,
    "description": "How `also_omitted` splits by the left-out changes' types (#1234): "
    "{change type: count}, summing to `also_omitted`; a re-folded settled report "
    'carries its recorded counts forward, an older report\'s under "unknown".',
}
LOCAL = _object(
    {
        "repo": _REPO,
        "worktree": {"type": "string", "description": "Worktree folder name; main for the repo."},
        "branch": _SN,
        "sha": _S,
        "subject": {"type": "string", "description": "What the reflog says (commit subject)."},
        "from": _SN,
        "to": _SN,
        "also": ALSO,
        "also_omitted": ALSO_OMITTED,
        "also_omitted_types": ALSO_OMITTED_TYPES,
    },
    ["repo", "worktree", "sha", "subject"],
)
ITEM = _object(
    {
        "id": {
            **_S,
            "description": (
                "The item's own id, '<owner/name>#<number>'. PPMA keeps one entry per item and "
                "updates it as the item moves (ADR-0046 point 2, #1279)."
            ),
        },
        "repo": _REPO,
        "number": _N,
        "kind": {"enum": ["pr", "issue"]},
        "title": _S,
        "url": _S,
        "state": {"enum": ["open", "closed", "merged"]},
        "author": _S,
        "mine": {**_B, "description": "Opened by the user."},
        "assignees": _LOGINS,
        "assigned_to_me": _B,
        "labels": {"type": "array", "items": _S, "description": "The item's labels."},
        "added": {**_LOGINS, "description": "Assignees added."},
        "removed": {**_LOGINS, "description": "Assignees removed."},
        "draft": _B,
        "head": _SN,
        "checks": {"enum": ["passing", "failing", "pending", None]},
        "failing": {"type": "array", "items": _S},
        "reviewer": _S,
        "review": {"enum": ["APPROVED", "CHANGES_REQUESTED", "COMMENTED", "DISMISSED"]},
        "review_id": _N,
        "body": {**_S, "description": "The review's own text."},
        "truncated": _TRUNCATED,
        "new_comments": {**_N, "description": "How many new comments others wrote."},
        "unread": {
            **_B,
            "description": "Comments may have arrived but could not be read; "
            "new_comments counts only the conversation's.",
        },
        "comments": {
            "type": "array",
            "items": COMMENT,
            "description": "The new comments, oldest first (at most 20, the newest).",
        },
        "also": ALSO,
        "also_omitted": ALSO_OMITTED,
        "also_omitted_types": ALSO_OMITTED_TYPES,
    },
    # ``id`` is required: the fold onto one entry rests on every event naming its item (F1).
    ["id", "repo", "number", "kind", "title", "url", "state"],
)


def _events(schema: dict[str, Any], verbs: dict[str, str]) -> list[EventTypeDecl]:
    return [
        EventTypeDecl(
            type=f"{APP}.{verb}",
            description=text,
            payload_schema=schema,
            sensitivity=Sensitivity.PERSONAL,
            # Activity on the user's own work, by them, others or bots: never a reply to PPMA,
            # whose only public writes are claims it records (ADR-0032 Amendment 3, PPMA#1278).
            responds_to_ppma=False,
        )
        for verb, text in verbs.items()
    ]


LOCAL_EVENTS = {
    "commit_made": "A commit was made in a local repo.",
    "branch_switched": "A local worktree switched branch.",
    "merged": "A merge happened in a local repo.",
    "rebased": "A rebase finished in a local repo.",
    "pulled": "A pull updated a local branch.",
}
GITHUB_EVENTS = {
    "pr_opened": "A pull request involving the user was opened.",
    "pr_updated": "A pull request's title, draft state or head commit changed.",
    "pr_merged": "A pull request was merged.",
    "pr_closed": "A pull request was closed without merging.",
    "pr_reopened": "A pull request was reopened.",
    "issue_opened": "An issue involving the user was opened.",
    "issue_updated": "An issue's title changed.",
    "issue_closed": "An issue was closed.",
    "issue_reopened": "An issue was reopened.",
    "review_requested": "Someone asked the user to review a pull request.",
    "assignees_changed": "Someone was assigned to, or unassigned from, an issue or pull request.",
    "review_submitted": "Someone submitted a review on a pull request involving the user, "
    "with its text.",
    "checks_failed": "Checks on a pull request's head commit failed.",
    "checks_passed": "Checks on a pull request's head commit passed.",
    "commented": "New comments arrived on an issue or pull request: conversation comments "
    "and a pull request's line comments, with their text.",
}


def _tool(
    name: str,
    description: str,
    properties: dict[str, Any],
    required: list[str],
    effect: ToolEffect,
    *,
    threshold: float,
    reversible: bool = True,
    holding: ToolHolding | None = None,
    any_of: list[list[str]] | None = None,
    confirmation: bool = False,
) -> ToolDecl:
    schema = _object(properties, required)
    if any_of:
        schema["anyOf"] = [{"required": names} for names in any_of]
    return ToolDecl(
        name=f"{APP}.{name}",
        description=description,
        input_schema=schema,
        effect=effect,
        reversible=reversible,
        default_threshold=threshold,
        holding=holding,
        requires_confirmation=confirmation,
    )


_GH_REPO = {
    "type": "string",
    "description": "GitHub owner/name; private repos need the linked user's access.",
}
_CONTENTS_TARGET = {
    "repo": _GH_REPO,
    "path": {"type": "string", "maxLength": 1024},
    "ref": {"type": ["string", "null"], "minLength": 1, "maxLength": 255},
}
_FILE_PATH = {"type": "string", "minLength": 1, "maxLength": 1024}
_PR = {"repo": _REPO, "number": _N}
_WORK = {
    "work": {
        "type": "string",
        "pattern": r"^code://github/[\w.-]+/[\w.-]+/issues/[1-9][0-9]*$",
        "description": "The issue's work URI, as in app.holder (or give repo and number).",
    },
    **_PR,
}
MANIFEST = AppManifest(
    app=APP,
    version=VERSION,
    display_name="Git & GitHub",
    emits=(*_events(LOCAL, LOCAL_EVENTS), *_events(ITEM, GITHUB_EVENTS)),
    tools=(
        _tool(
            "draft_review_comment",
            "Add a comment to the user's pending review on a pull request (only they see it "
            "until they submit). With path and line it is a line comment, on the diff's RIGHT "
            "(new) side unless side is LEFT (a removed line).",
            {
                **_PR,
                "body": _S,
                "path": {**_S, "minLength": 1},
                "line": _N,
                "side": {"enum": ["LEFT", "RIGHT"]},
            },
            ["repo", "number", "body"],
            ToolEffect.EXTERNAL,
            threshold=0.5,
        ),
        _tool(
            "discard_draft_review",
            "Delete the pending review this connector created on a pull request.",
            _PR,
            ["repo", "number"],
            ToolEffect.EXTERNAL,
            threshold=0.7,
            reversible=False,
        ),
        _tool(
            "pr_status",
            "Read a PR's current head, checks and reviews. Supply required_checks to assess "
            "specific gates; gate.passed is false for missing, skipped or stale evidence. "
            "checks=passing alone is not merge authorization.",
            {
                **_PR,
                "required_checks": {
                    "type": "array",
                    "maxItems": 50,
                    "items": {"type": "string", "minLength": 1},
                },
            },
            ["repo", "number"],
            ToolEffect.NONE,
            threshold=0.0,
        ),
        _tool(
            "ready_for_review",
            "After owner confirmation, mark an open draft PR ready for review so CI can run. "
            "Requires the exact expected_head from pr_status; never merges or changes code.",
            {**_PR, "expected_head": {"type": "string", "pattern": "^[0-9a-f]{40,64}$"}},
            ["repo", "number", "expected_head"],
            ToolEffect.EXTERNAL,
            threshold=0.85,
            reversible=False,
            confirmation=True,
        ),
        _tool(
            "issue_status",
            "An issue's title, description, state, labels and assignees with the linked "
            "account's access. Give its work URI or repo and number. The description is cut "
            "at 8000 characters and marked truncated; a pull request is refused (use "
            "pr_status).",
            _WORK,
            [],
            ToolEffect.NONE,
            threshold=0.0,
            any_of=[["work"], ["repo", "number"]],
        ),
        _tool(
            "list_repository_files",
            "List one GitHub repository directory with the linked account's access, "
            "including authorized private repositories. path defaults to the root; "
            "ref is an optional branch, tag or commit. Returns up to 100 entries per "
            "page, next_offset and an incomplete flag for GitHub's 1000-entry cap.",
            {
                **_CONTENTS_TARGET,
                "offset": {"type": "integer", "minimum": 0, "maximum": 999},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            ["repo"],
            ToolEffect.NONE,
            threshold=0.0,
        ),
        _tool(
            "read_repository_file",
            "Read a UTF-8 source file from a GitHub repository with the linked account's "
            "access. Accepts optional branch, tag or commit ref and 1-based line/column "
            "windows. At most 200 lines or 16000 characters per call; use next_line and "
            "next_column together to continue, even through minified long lines. "
            "Binary files, >1 MiB files and unsupported content are refused.",
            {
                **_CONTENTS_TARGET,
                "path": _FILE_PATH,
                "start_line": {"type": "integer", "minimum": 1},
                "start_column": {"type": "integer", "minimum": 1},
                "max_lines": {"type": "integer", "minimum": 1, "maximum": 200},
            },
            ["repo", "path"],
            ToolEffect.NONE,
            threshold=0.0,
        ),
        _tool(
            "search_repositories",
            "Search public GitHub repositories by query and minimum stars. Returns at most 30 "
            "candidates with repository metadata; it does not judge quality or novelty. A failed "
            "search is an error, not an empty result.",
            {
                "query": {**_S, "minLength": 1, "maxLength": 200},
                "min_stars": {"type": "integer", "minimum": 0, "maximum": 100000000},
                "sort": {"enum": ["stars", "updated"]},
                "limit": {"type": "integer", "minimum": 1, "maximum": 30},
            },
            ["query"],
            ToolEffect.NONE,
            threshold=0.0,
        ),
        _tool(
            "claim_issue",
            "Take an open issue for PPMA, so nobody else starts on it: with the user's token a "
            "comment saying PPMA works on it and the status/claimed label, with PPMA's own "
            "account an assignment. The earliest claim wins; a later one is refused.",
            _WORK,
            [],
            ToolEffect.EXTERNAL,
            threshold=0.8,
            holding=ToolHolding.CLAIM,
            any_of=[["work"], ["repo", "number"]],
        ),
        _tool(
            "release_claim",
            "Give back an issue PPMA claimed: remove only PPMA's own claim.",
            _WORK,
            [],
            ToolEffect.EXTERNAL,
            threshold=0.5,
            holding=ToolHolding.RELEASE,
            any_of=[["work"], ["repo", "number"]],
        ),
        _tool(
            "open_issue",
            "Open a new issue on GitHub with the linked account's token.",
            {
                "repo": _GH_REPO,
                "title": {"type": "string", "minLength": 1, "maxLength": 1024},
                "body": {"type": "string", "maxLength": 65536},
                "labels": {
                    "type": "array",
                    "items": _S,
                    "description": "Optional labels to apply to the created issue.",
                },
            },
            ["repo", "title", "body"],
            ToolEffect.EXTERNAL,
            threshold=0.85,
            reversible=False,
        ),
    ),
)


def manifest(acts_as: ActsAs = ActsAs.USER) -> AppManifest:
    """The manifest, saying how PPMA's writes appear on GitHub (ADR-0039 point 7)."""
    return MANIFEST.model_copy(update={"acts_as": acts_as})
