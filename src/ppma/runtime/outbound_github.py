"""The GitHub pull-request target for outbound delivery (#1826, ADR-0049).

This is the first :class:`~ppma.common.delivery.DeliveryTarget`: it applies the mission's patch
to the commit the mission started from, pushes a branch PPMA names, and opens a **draft** pull
request. It never merges, never force-pushes and never writes to a branch outside its own
``ppma/mission/`` namespace.

A draft is a withheld publication, so the receipt says so and this target is also the first
:class:`~ppma.common.delivery.PromotableDelivery`: ``promote`` marks the PR ready for review,
which is what starts CI on repositories that skip draft PRs (#2211). It re-verifies the open
PR, the same repository and the exact head before and after the mutation, and reports success
only from that read-back — GitHub's mutation takes no expected SHA (ADR-0051).

The token comes from ``PPMA_GITHUB_TOKEN`` at call time. It is passed to Git through
``GIT_CONFIG_COUNT``/``GIT_CONFIG_KEY_n`` environment variables (never argv, never the remote
URL, never ``.git/config``), and GitHub's API receives it as a bearer header. Git's own HTTP
endpoint accepts only Basic credentials, so the header built for Git is
``Basic <base64(x-access-token:token)>`` while the API's is ``Bearer <token>``. Every message
this module returns is scrubbed of the token before it reaches a delivery record or the log.

Only ``ppma.bootstrap`` constructs this class (AGENTS.md invariant 6); the Runtime depends on the
port, not on this adapter.
"""

import asyncio
import base64
import json
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from ppma.common.delivery import (
    DeliveryReceipt,
    DeliveryRequest,
    PromotionReceipt,
    PromotionRequest,
    Withheld,
)
from ppma.missions.checkout import repository_key

__all__ = ["TOKEN_ENV", "GitHubPullRequestTarget"]

TOKEN_ENV = "PPMA_GITHUB_TOKEN"
API = "https://api.github.com"
GRAPHQL = f"{API}/graphql"
# GitHub's only promotion mutation; it takes a node id and no expected SHA (ADR-0051).
_PROMOTE = (
    "mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) "
    "{ pullRequest { isDraft } } }"
)
GIT_TIMEOUT = 180.0
API_TIMEOUT = 30.0
MAX_MESSAGE_CHARS = 500
MAX_RESPONSE_BYTES = 1_000_000

_REPOSITORY = re.compile(
    r"^(?P<owner>[A-Za-z0-9._-]*[A-Za-z0-9_-][A-Za-z0-9._-]*)/"
    r"(?P<name>[A-Za-z0-9._-]*[A-Za-z0-9_-][A-Za-z0-9._-]*)$"
)


class _Refusal(Exception):
    """A delivery GitHub or Git refused; ``retryable`` says whether asking again can help."""

    def __init__(self, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


class GitHubPullRequestTarget:
    """Open a draft pull request from a mission's patch, with the owner's token."""

    def __init__(
        self,
        *,
        token: Callable[[], str | None] | None = None,
        run_git: Callable[[Path, list[str], Mapping[str, str]], str] | None = None,
        api: Callable[[str, str, str, Mapping[str, Any] | None], tuple[int, Any]] | None = None,
    ) -> None:
        self._token = token if token is not None else (lambda: os.environ.get(TOKEN_ENV))
        self._run_git = run_git if run_git is not None else _git
        self._api = api if api is not None else _github_api

    @property
    def name(self) -> str:
        return "github"

    def repository(self, target: str) -> str | None:
        """The normalized repository a ``github://owner/name`` target names."""
        repository, _ = _parse_target(target)
        return repository

    async def deliver(self, request: DeliveryRequest) -> DeliveryReceipt:
        """Open the draft pull request away from the event loop; expected refusals are values."""
        return await asyncio.to_thread(self._deliver, request)

    async def promote(self, request: PromotionRequest) -> PromotionReceipt:
        """Mark a draft PR ready for review, away from the event loop; refusals are values."""
        return await asyncio.to_thread(self._promote, request)

    def _deliver(self, request: DeliveryRequest) -> DeliveryReceipt:
        token = self._token()
        if not token:
            return DeliveryReceipt(
                ok=False,
                message=f"{TOKEN_ENV} is not set, so PPMA cannot deliver to GitHub",
                retryable=False,
            )
        try:
            return self._deliver_with_token(request, token)
        except _Refusal as refusal:
            return DeliveryReceipt(
                ok=False,
                message=_safe(str(refusal), token),
                retryable=refusal.retryable,
            )
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            return DeliveryReceipt(ok=False, message=_safe(str(exc), token), retryable=True)

    def _deliver_with_token(self, request: DeliveryRequest, token: str) -> DeliveryReceipt:
        repository, chosen_base = _parse_target(request.target)
        if request.repository is None or repository != repository_key(request.repository):
            raise _Refusal("the target names another repository", retryable=False)
        if not re.fullmatch(r"ppma/mission/[A-Za-z0-9_-]+", request.branch):
            raise _Refusal("publication branch is outside PPMA's namespace", retryable=False)
        if bool(request.update_url) != bool(request.expected_head):
            raise _Refusal("a PR update needs its URL and expected head", retryable=False)
        if request.expected_head and request.expected_head != request.base:
            raise _Refusal("repair base is not the expected PR head", retryable=False)
        owner = repository.split("/", 1)[0]
        self._require_base(repository, request.base, token)
        base_branch = (
            chosen_base or self._default_branch(repository, token)
            if not request.update_url
            else None
        )
        with tempfile.TemporaryDirectory(prefix="ppma-delivery-") as temporary:
            root = Path(temporary)
            workspace = root / "repo"
            workspace.mkdir(mode=0o700)
            hooks = root / "no-hooks"
            hooks.mkdir(mode=0o700)
            empty_config = root / "empty.gitconfig"
            empty_config.write_text("", encoding="utf-8")
            env = _git_environment(token, request.created_at, hooks=hooks, config=empty_config)
            patch = root / "mission.patch"
            patch.write_bytes(request.patch)
            self._run_git(workspace, ["init", "-q"], env)
            self._run_git(
                workspace,
                ["remote", "add", "origin", f"https://github.com/{repository}.git"],
                env,
            )
            self._run_git(workspace, ["fetch", "--depth", "1", "origin", request.base], env)
            self._run_git(workspace, ["checkout", "-q", "--detach", "FETCH_HEAD"], env)
            self._apply(workspace, patch, env, token)
            message_file = root / "commit-message.txt"
            message_file.write_text(_commit_message(request), encoding="utf-8")
            self._run_git(workspace, ["commit", "-q", "-F", str(message_file)], env)
            commit = self._run_git(workspace, ["rev-parse", "HEAD"], env).strip()
            draft = False
            if request.update_url:
                draft = self._require_update(request, repository, commit, workspace, env, token)
            self._push(workspace, request.branch, commit, env, token)
            if request.update_url:
                url = request.update_url
            else:
                url, draft = self._open_pull_request(
                    repository,
                    owner,
                    base_branch or "",
                    request.branch,
                    request,
                    token,
                )
        return DeliveryReceipt(
            ok=True,
            url=url,
            commit=commit,
            message="draft pull request opened" if draft else "pull request published ready",
            withheld=Withheld(kind="draft", url=url, expected_head=commit) if draft else None,
        )

    def _require_update(
        self,
        request: DeliveryRequest,
        repository: str,
        commit: str,
        workspace: Path,
        env: Mapping[str, str],
        token: str,
    ) -> bool:
        """Bind an append to the recorded open PR and its exact head, including a lost receipt.

        Returns whether the PR is still a draft, so a repair reports a withheld publication the
        way a fresh one does.
        """
        parsed = _pull_request_url(request.update_url or "")
        if parsed is None or parsed[0].casefold() != repository:
            raise _Refusal(
                "the update URL names another repository or is not a GitHub PR", retryable=False
            )
        status, pr = self._pull_request(repository, parsed[1], token)
        if status != 200 or not isinstance(pr, Mapping):
            raise _Refusal("could not verify the PR to update", retryable=status >= 500)
        head = pr.get("head") or {}
        if (
            pr.get("state") != "open"
            or head.get("ref") != request.branch
            or str((head.get("repo") or {}).get("full_name", "")).casefold() != repository
            or head.get("sha") not in (request.expected_head, commit)
        ):
            raise _Refusal(
                "PR branch, repository or head changed; review a new repair", retryable=False
            )
        remote = self._remote_branch(workspace, request.branch, env)
        if remote not in (request.expected_head, commit):
            raise _Refusal("remote PR head changed; no branch was updated", retryable=False)
        return pr.get("draft") is True

    def _apply(self, workspace: Path, patch: Path, env: Mapping[str, str], token: str) -> None:
        """Apply the patch to the fetched base; a conflict is the owner's, not a retry."""
        try:
            # ``--index`` stages exactly the patch, so a path the repository ignores still
            # reaches the commit; ``git add -A`` would silently drop it (#1826 review F4).
            self._run_git(
                workspace,
                ["apply", "--binary", "--index", "--whitespace=nowarn", str(patch)],
                env,
            )
            changed = self._run_git(workspace, ["status", "--porcelain"], env)
        except _Refusal as exc:
            raise _Refusal(
                f"the patch no longer applies to {_safe(str(exc), token)}", retryable=False
            ) from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise _Refusal(
                f"the patch could not be applied: {_safe(str(exc), token)}", retryable=False
            ) from exc
        if not changed.strip():
            raise _Refusal("the patch changes nothing", retryable=False)

    def _push(
        self,
        workspace: Path,
        branch: str,
        commit: str,
        env: Mapping[str, str],
        token: str,
    ) -> None:
        """Push the branch; a retry that finds its own commit already there is a no-op."""
        try:
            self._run_git(workspace, ["push", "origin", f"HEAD:refs/heads/{branch}"], env)
            return
        except (OSError, subprocess.SubprocessError, _Refusal) as exc:
            remote = self._remote_branch(workspace, branch, env)
            if remote == commit:
                return
            if remote is not None:
                raise _Refusal(
                    f"branch {branch} already exists with different content", retryable=False
                ) from exc
            raise _Refusal(
                f"Git could not push the branch: {_safe(str(exc), token)}", retryable=True
            ) from exc

    def _remote_branch(self, workspace: Path, branch: str, env: Mapping[str, str]) -> str | None:
        """The commit the remote branch names, or ``None`` when it does not exist."""
        try:
            listed = self._run_git(workspace, ["ls-remote", "origin", f"refs/heads/{branch}"], env)
        except (OSError, subprocess.SubprocessError, _Refusal):
            return None
        first = listed.split()
        return first[0] if first else None

    def _promote(self, request: PromotionRequest) -> PromotionReceipt:
        token = self._token()
        if not token:
            return PromotionReceipt(
                ok=False,
                message=f"{TOKEN_ENV} is not set, so PPMA cannot promote to GitHub",
                retryable=False,
            )
        try:
            return self._promote_with_token(request, token)
        except _Refusal as refusal:
            return PromotionReceipt(
                ok=False,
                message=_safe(str(refusal), token),
                retryable=refusal.retryable,
            )
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            return PromotionReceipt(ok=False, message=_safe(str(exc), token), retryable=True)

    def _promote_with_token(self, request: PromotionRequest, token: str) -> PromotionReceipt:
        """Mark the recorded draft ready, then read the PR back on the published head.

        GitHub's mutation has no expected-SHA parameter (ADR-0051), so success is only ever what
        the read-back establishes: same open PR, same head, not a draft. A concurrent head change
        is a refusal, never a verified promotion.
        """
        if request.kind != "draft":
            raise _Refusal(
                f"this target cannot activate a {request.kind!r} publication",
                retryable=False,
            )
        repository, _ = _parse_target(request.target)
        match = _pull_request_url(request.url)
        if match is None or match[0].casefold() != repository:
            raise _Refusal(
                "the promotion URL names another repository or is not a GitHub PR", retryable=False
            )
        if not request.expected_head:
            raise _Refusal("a promotion needs the published head", retryable=False)
        number = match[1]
        status, pr = self._pull_request(repository, number, token)
        if status != 200 or not isinstance(pr, Mapping):
            raise _Refusal("could not verify the pull request to promote", retryable=status >= 500)
        self._require_promotable(pr, repository, request.expected_head)
        if pr.get("draft") is not True:
            return PromotionReceipt(ok=True, url=request.url, message="already ready for review")
        node = pr.get("node_id")
        if not isinstance(node, str) or not node:
            raise _Refusal("GitHub did not name the pull request node", retryable=True)
        status, body = self._api(
            "POST", GRAPHQL, token, {"query": _PROMOTE, "variables": {"id": node}}
        )
        if status >= 500:
            raise _Refusal(
                f"GitHub could not promote the pull request (HTTP {status})", retryable=True
            )
        if status != 200 or not isinstance(body, Mapping) or body.get("errors"):
            raise _Refusal(
                f"GitHub refused the promotion: {_graphql_reason(body)}", retryable=False
            )
        status, pr = self._pull_request(repository, number, token)
        if status != 200 or not isinstance(pr, Mapping):
            raise _Refusal("could not read the promotion back", retryable=True)
        self._require_promotable(pr, repository, request.expected_head)
        if pr.get("draft") is True:
            raise _Refusal("GitHub reported no completed promotion", retryable=True)
        return PromotionReceipt(ok=True, url=request.url, message="ready for review")

    def _pull_request(self, repository: str, number: str, token: str) -> tuple[int, Any]:
        return self._api("GET", f"{API}/repos/{repository}/pulls/{number}", token, None)

    def _require_promotable(self, pr: Mapping[str, Any], repository: str, head: str) -> None:
        """The PR is still the open, same-repository publication at the recorded head."""
        current = pr.get("head") or {}
        if (
            pr.get("state") != "open"
            or str((current.get("repo") or {}).get("full_name", "")).casefold() != repository
            or current.get("sha") != head
        ):
            raise _Refusal(
                "the pull request's head changed; review a new promotion", retryable=False
            )

    def _default_branch(self, repository: str, token: str) -> str:
        """The repository's default branch, read from GitHub rather than guessed."""
        status, body = self._api("GET", f"{API}/repos/{repository}", token, None)
        branch = body.get("default_branch") if isinstance(body, Mapping) else None
        if status != 200 or not isinstance(branch, str) or not branch:
            raise _Refusal(
                f"GitHub could not name the default branch (HTTP {status})",
                retryable=status >= 500,
            )
        return branch

    def _require_base(self, repository: str, base: str, token: str) -> None:
        """Refuse a base GitHub does not hold, instead of fetching an impossible ref (#1826 F3).

        An approved checkout can sit ahead of the pushed repository, or on an unpushed branch.
        ``git fetch <sha>`` then fails with an opaque error that no retry can fix; naming the
        base here tells the owner to push it first.
        """
        status, _ = self._api("GET", f"{API}/repos/{repository}/commits/{base}", token, None)
        if status == 200:
            return
        if status in (404, 422):
            raise _Refusal(
                f"the approved base {base} is not on {repository}; push that commit first",
                retryable=False,
            )
        raise _Refusal(
            f"GitHub could not check the approved base {base} (HTTP {status})",
            retryable=status >= 500,
        )

    def _open_pull_request(
        self,
        repository: str,
        owner: str,
        base_branch: str,
        branch: str,
        request: DeliveryRequest,
        token: str,
    ) -> tuple[str, bool]:
        """Create the draft PR, or adopt it when a previous attempt already did.

        Returns its URL and whether it is withheld (a draft). The adoption path asks GitHub for
        the PR's own ``draft`` flag instead of assuming the one PPMA asked for.
        """
        payload = {
            "title": request.title,
            "body": _pull_request_body(request),
            "head": branch,
            "base": base_branch,
            "draft": True,
        }
        status, body = self._api("POST", f"{API}/repos/{repository}/pulls", token, payload)
        url = body.get("html_url") if isinstance(body, Mapping) else None
        if status in (200, 201) and isinstance(url, str) and url:
            created = body.get("draft", True) if isinstance(body, Mapping) else True
            return url, created is True
        if status == 422:
            existing = self._existing_pull_request(repository, owner, branch, token)
            if existing is not None:
                return existing
        detail = body.get("message") if isinstance(body, Mapping) else None
        reason = detail if isinstance(detail, str) and detail else "no reason given"
        raise _Refusal(
            f"GitHub refused the pull request (HTTP {status}: {_safe(reason, token)})",
            retryable=status >= 500,
        )

    def _existing_pull_request(
        self, repository: str, owner: str, branch: str, token: str
    ) -> tuple[str, bool] | None:
        """An open PR whose head is ``branch``, if one already exists, and whether it is a draft."""
        head = urllib.parse.quote(f"{owner}:{branch}", safe=":")
        status, body = self._api(
            "GET", f"{API}/repos/{repository}/pulls?state=open&head={head}", token, None
        )
        if status != 200:
            return None
        found = body if isinstance(body, list) else []
        for item in found:
            if isinstance(item, dict) and isinstance(item.get("html_url"), str):
                return str(item["html_url"]), item.get("draft") is not False
        return None


_PULL_REQUEST = re.compile(r"https://github\.com/([^/]+/[^/]+)/pull/([1-9][0-9]*)")


def _pull_request_url(url: str) -> tuple[str, str] | None:
    """``https://github.com/owner/name/pull/9`` -> ``("owner/name", "9")``, else ``None``."""
    match = _PULL_REQUEST.fullmatch(url)
    return (match.group(1), match.group(2)) if match else None


def _graphql_reason(body: Any) -> str:
    """The first message in a GraphQL error body, or a neutral phrase; data is never executed."""
    errors = body.get("errors") if isinstance(body, Mapping) else None
    if isinstance(errors, list) and errors and isinstance(errors[0], Mapping):
        message = errors[0].get("message")
        if isinstance(message, str) and message:
            return message
    return "no reason given"


def _parse_target(target: str) -> tuple[str, str | None]:
    """``github://owner/name[?base=branch]`` -> ``(owner/name, base branch or None)``."""
    parsed = urllib.parse.urlsplit(target)
    if parsed.scheme != "github" or parsed.username or parsed.password or parsed.port:
        raise ValueError(f"not a github://owner/name target: {target!r}")
    if parsed.fragment or parsed.path.count("/") != 1:
        raise ValueError(f"not a github://owner/name target: {target!r}")
    match = _REPOSITORY.fullmatch(f"{parsed.netloc}{parsed.path}")
    if match is None:
        raise ValueError(f"not a github://owner/name target: {target!r}")
    query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    unknown = set(query) - {"base"}
    if unknown or len(query.get("base", ())) > 1:
        raise ValueError(f"unsupported github target option: {', '.join(sorted(unknown))}")
    bases = query.get("base", [])
    base = bases[0] if bases else None
    if base is not None and (not base or re.search(r"[\s~^:?*\[\\]", base)):
        raise ValueError(f"invalid base branch: {base!r}")
    return repository_key(match.group(0)), base


_INHERITED_GIT_VARIABLES = frozenset(
    {
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_COMMON_DIR",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_SYSTEM",
        "GIT_CURL_VERBOSE",
        "GIT_DIR",
        "GIT_INDEX_FILE",
        "GIT_NAMESPACE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_TRACE",
        "GIT_TRACE_CURL",
        "GIT_TRACE_REDACT",
        "GIT_WORK_TREE",
    }
)
"""Variables that would point ``git -C <temp>`` at the owner's repository, or make it print the
credential it sends: a traced run must not reach the delivery record (#1883 review F3)."""


def _git_credential(token: str) -> str:
    """The encoded credential Git sends: ``x-access-token:<token>``, base64 (#1862)."""
    return base64.b64encode(f"x-access-token:{token}".encode()).decode("ascii")


def _git_authorization(token: str) -> str:
    """The ``http.extraheader`` value Git sends (#1862).

    GitHub's git endpoint rejects ``Authorization: Bearer`` with ``remote: invalid credentials``
    and then asks for a username, which no delivery can answer; the REST API is the one that
    accepts a bearer token. Git's credential is ``Basic`` over ``x-access-token:<token>``.
    """
    return f"Authorization: Basic {_git_credential(token)}"


def _git_environment(
    token: str, created_at: datetime, *, hooks: Path, config: Path
) -> dict[str, str]:
    """The child Git environment: auth from env, a PPMA identity, and a stable commit date.

    ``GIT_CONFIG_COUNT`` keeps the token out of argv, the remote URL and ``.git/config``; the
    stable author/committer date makes a retry produce the same commit SHA, so a repeated push
    is a no-op instead of a conflict.

    The child reads no owner configuration (system, global or ``GIT_*`` pointers): a global
    ``commit.gpgsign`` would change the SHA on every attempt, and a hook or filter would not
    only run the owner's code but also receive the token from the environment (#1826 F2).
    ``hooks`` is an empty directory and ``config`` an empty file created for this delivery.
    """
    when = created_at.isoformat()
    environment = {
        "GIT_CONFIG_COUNT": "4",
        "GIT_CONFIG_KEY_0": "credential.helper",
        "GIT_CONFIG_VALUE_0": "",
        "GIT_CONFIG_KEY_1": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_1": _git_authorization(token),
        "GIT_CONFIG_KEY_2": "commit.gpgsign",
        "GIT_CONFIG_VALUE_2": "false",
        "GIT_CONFIG_KEY_3": "core.hooksPath",
        "GIT_CONFIG_VALUE_3": str(hooks),
        "GIT_CONFIG_GLOBAL": str(config),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": "PPMA mission",
        "GIT_AUTHOR_EMAIL": "mission@ppma.invalid",
        "GIT_COMMITTER_NAME": "PPMA mission",
        "GIT_COMMITTER_EMAIL": "mission@ppma.invalid",
        "GIT_AUTHOR_DATE": when,
        "GIT_COMMITTER_DATE": when,
    }
    # Never let a child see the token through the inherited environment: Git only needs it in
    # the extraheader above, and nothing the child runs can read it from there.
    inherited = {
        key: value
        for key, value in os.environ.items()
        if key != TOKEN_ENV and key not in _INHERITED_GIT_VARIABLES
    }
    return {**inherited, **environment}


def _commit_message(request: DeliveryRequest) -> str:
    """The commit message: the owner's title and body, and the mission it came from."""
    parts = [request.title]
    if request.body:
        parts.append(request.body)
    parts.append(f"Mission: {request.dispatch_id}")
    return "\n\n".join(parts)


def _pull_request_body(request: DeliveryRequest) -> str:
    """The PR body: the owner's words, then PPMA's provenance line."""
    provenance = (
        f"Delivered by PPMA for mission {request.dispatch_id} after the owner confirmed it."
    )
    return f"{request.body}\n\n---\n{provenance}".strip()


def _safe(message: str, token: str) -> str:
    """``message`` without the token — raw, encoded, or in the header Git sends — bounded.

    The encoded forms matter as much as the raw token: the base64 credential in
    ``http.extraheader`` decodes to a usable one (#1883 review F3), so a message that echoes the
    Git environment must not carry it.
    """
    if token:
        for secret in (_git_authorization(token), _git_credential(token), token):
            message = message.replace(secret, "***")
    return message.strip()[:MAX_MESSAGE_CHARS]


def _git(workspace: Path, args: list[str], env: Mapping[str, str]) -> str:
    """Run one Git command in ``workspace`` and return its standard output."""
    completed = subprocess.run(
        ["git", "-C", str(workspace), *args],
        capture_output=True,
        check=False,
        timeout=GIT_TIMEOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=dict(env),
    )
    if completed.returncode != 0:
        raise _Refusal(
            (completed.stderr or completed.stdout or "Git failed").strip(), retryable=True
        )
    return completed.stdout


def _github_api(
    method: str, url: str, token: str, payload: Mapping[str, Any] | None
) -> tuple[int, Any]:
    """One GitHub REST call; the response body is data, never executed or logged."""
    data = json.dumps(dict(payload)).encode() if payload is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            # Without this, urllib labels the JSON body form-urlencoded and GitHub refuses it.
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ppma",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=API_TIMEOUT) as response:
            return response.status, _json(response.read(MAX_RESPONSE_BYTES))
    except urllib.error.HTTPError as exc:
        return exc.code, _json(exc.read(MAX_RESPONSE_BYTES))
    except OSError as exc:
        raise _Refusal(f"GitHub could not be reached: {exc}", retryable=True) from exc


def _json(data: bytes) -> Any:
    """The response body as data, or an empty mapping; malformed data is never fatal."""
    try:
        return json.loads(data) if data else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}
