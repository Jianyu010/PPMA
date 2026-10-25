"""Read-only GitHub metadata adapter for the offline #1292 hygiene policy.

The PR runner supplies the API client. This module neither mutates GitHub nor makes
requests on import; unit tests use an in-memory fake API with no network.
"""

from __future__ import annotations

from typing import Any, Protocol
from urllib.parse import quote


class ReadOnlyApi(Protocol):
    """The narrow GitHub API surface needed for feature-close hygiene."""

    repo: str

    def json(self, path: str) -> Any:
        """Read one JSON document."""
        ...

    def pages(self, path: str) -> list[Any]:
        """Read all pages of a JSON collection."""
        ...


def gather(
    api: ReadOnlyApi,
    *,
    closing: set[int],
    pr: int,
    head_sha: str,
    need_approval: bool,
    api_error: type[Exception],
) -> tuple[dict[int, set[str] | None], bool]:
    """Return issue labels and whether a current-HEAD maintainer approved the PR.

    An inaccessible issue is UNKNOWN, not silently assumed to be non-feature.
    Only an OWNER/admin/maintain approval counts; OpenCode, write-only collaborators,
    stale commit approvals and superseded reviews do not count.
    """
    labels: dict[int, set[str] | None] = {}
    for number in sorted(closing):
        try:
            issue = api.json(f"/issues/{number}")
            labels[number] = {
                str(label["name"])
                for label in issue.get("labels", [])
                if isinstance(label, dict) and isinstance(label.get("name"), str)
            }
        except api_error:
            labels[number] = None
    if not need_approval or not any(
        names is not None and "type/feature" in names for names in labels.values()
    ):
        return labels, False
    try:
        reviews = api.pages(f"/pulls/{pr}/reviews")
    except api_error:
        return labels, False
    latest: dict[str, dict[str, Any]] = {}
    for review in sorted(
        reviews, key=lambda item: (item.get("submitted_at") or "", item.get("id") or 0)
    ):
        # A later COMMENTED review does not revoke an earlier approval.
        if review.get("state") not in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
            continue
        user = review.get("user") or {}
        login = user.get("login")
        if isinstance(login, str) and login:
            latest[login.casefold()] = review
    owner = api.repo.split("/", 1)[0].casefold()
    for login, review in latest.items():
        if review.get("state") != "APPROVED" or review.get("commit_id") != head_sha:
            continue
        if (review.get("user") or {}).get("type") == "Bot":
            continue
        if login == owner:
            return labels, True
        try:
            permission = api.json(f"/collaborators/{quote(login, safe='')}/permission")
        except api_error:
            continue
        if permission.get("role_name") in {"admin", "maintain"} or permission.get("permission") in {
            "admin",
            "maintain",
        }:
            return labels, True
    return labels, False
