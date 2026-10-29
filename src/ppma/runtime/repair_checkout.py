"""Prepare an approved PR head before a repair agent runs, without handing it credentials."""

import asyncio
import json
import os
import re
import tempfile
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

from ppma.core.delivery import DELIVERY_PREFIX, DeliveryState, parse_delivery_record
from ppma.hyper_agent.ports.harness import DispatchEnvelope
from ppma.missions.checkout import MAX_CHECKOUT_BYTES, mission_branch
from ppma.runtime.outbound_github import API, TOKEN_ENV, _git, _git_environment, _github_api, _safe
from ppma.storage.ports.read import StateReader

_PULL = re.compile(r"^code://github/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pulls/([1-9][0-9]*)$")
TrustedHead = tuple[str, str, str]
"""The immutable URL, branch and SHA of a Core-recorded successful delivery."""


class RepairCheckout:
    """A preparation callback; the agent retains its existing workspace/tool scope."""

    def __init__(
        self,
        repositories: Mapping[str, Path],
        *,
        enabled: bool,
        state: StateReader | None = None,
        prepare: Callable[[DispatchEnvelope, str, str, tuple[TrustedHead, ...]], None]
        | None = None,
    ) -> None:
        self._repos = {r.casefold() for r in repositories}
        self._enabled = enabled
        self._state = state
        self._prepare = prepare or prepare_pr_checkout

    async def __call__(self, envelope: DispatchEnvelope) -> bool:
        match = _PULL.fullmatch(envelope.work or "")
        if self._enabled and match and match[1].casefold() in self._repos:
            if self._state is None or not envelope.space:
                raise ValueError("repair preparation requires recorded delivery state and space")
            repository, number = match[1].casefold(), match[2]
            url = f"https://github.com/{repository}/pull/{number}"
            trusted: list[TrustedHead] = []
            for row in await self._state.list(envelope.space, prefix=DELIVERY_PREFIX):
                try:
                    record = parse_delivery_record(row.key, row.value)
                except ValueError:
                    continue
                if (
                    record.state is DeliveryState.SUCCEEDED
                    and record.space == envelope.space
                    and record.repository == repository
                    and record.url
                    and record.url.casefold() == url
                    and record.commit
                ):
                    trusted.append((url, record.branch, record.commit))
            if not trusted:
                raise ValueError("repair PR has no matching succeeded recorded delivery")
            await asyncio.to_thread(self._prepare, envelope, repository, number, tuple(trusted))
            return True
        return False


def prepare_pr_checkout(
    envelope: DispatchEnvelope,
    repository: str,
    number: str,
    publications: tuple[TrustedHead, ...] = (),
) -> None:
    """Fetch an open, same-repository PPMA branch into a credential-free shallow checkout."""
    root = envelope.workspace.resolve()
    destination = root / "repo"
    marker = destination / ".git" / "ppma-repair-work"
    url = f"https://github.com/{repository}/pull/{number}".casefold()
    if destination.is_symlink() or (destination / ".git").is_symlink() or marker.is_symlink():
        raise ValueError("unsafe repair checkout link")
    if marker.is_file():
        saved = json.loads(marker.read_text(encoding="utf-8"))
        if (
            not isinstance(saved, dict)
            or saved.get("work") != envelope.work
            or (url, saved.get("branch"), saved.get("head")) not in publications
        ):
            raise ValueError("repair workspace does not match a recorded delivery")
        return  # resume the same attempt; never reset its edits
    if destination.is_symlink() or not destination.resolve().is_relative_to(root):
        raise ValueError("unsafe repair checkout path")
    if destination.exists():
        raise ValueError("existing checkout has no repair marker; refusing to overwrite its work")
    if not publications:
        raise ValueError("repair PR has no succeeded recorded delivery")
    token = os.environ.get(TOKEN_ENV)
    if not token:
        raise ValueError(f"{TOKEN_ENV} is needed to prepare the approved PR head")
    try:
        status, pr = _github_api("GET", f"{API}/repos/{repository}/pulls/{number}", token, None)
        head = pr.get("head", {}) if isinstance(pr, dict) else {}
        sha = head.get("sha", "")
        if (
            status != 200
            or pr.get("state") != "open"
            or str((head.get("repo") or {}).get("full_name", "")).casefold() != repository
            or not str(head.get("ref", "")).startswith("ppma/mission/")
            or re.fullmatch(r"[0-9a-f]{40,64}", sha) is None
        ):
            raise ValueError("repair requires an open same-repository PPMA PR with a verified head")
        if (url, head.get("ref"), sha) not in publications:
            raise ValueError("repair head does not match a succeeded recorded delivery")
        with tempfile.TemporaryDirectory(prefix=".repair-", dir=root) as temporary:
            staging = Path(temporary)
            assert staging.resolve().is_relative_to(root)
            hooks = staging / "hooks"
            hooks.mkdir()
            config = staging / "empty.gitconfig"
            config.write_text("", encoding="utf-8")
            repo = staging / "repo"
            repo.mkdir()
            env = _git_environment(token, datetime.now(UTC), hooks=hooks, config=config)
            _git(repo, ["init", "-q"], env)
            _git(repo, ["fetch", "--depth", "1", f"https://github.com/{repository}.git", sha], env)
            _git(
                repo,
                ["checkout", "-q", "-b", mission_branch(envelope.dispatch_id), "FETCH_HEAD"],
                env,
            )
            _git(repo, ["config", "user.name", "PPMA mission"], env)
            _git(repo, ["config", "user.email", "mission@ppma.invalid"], env)
            (repo / ".git" / "FETCH_HEAD").unlink(missing_ok=True)
            (repo / ".git" / "ppma-repair-work").write_text(
                json.dumps({"work": envelope.work, "branch": head["ref"], "head": sha}),
                encoding="utf-8",
            )
            if sum(p.stat().st_size for p in repo.rglob("*") if p.is_file()) > MAX_CHECKOUT_BYTES:
                raise ValueError("repair checkout exceeds its size bound")
            os.replace(repo, destination)
    except Exception as exc:
        raise ValueError(f"could not prepare PR head: {_safe(str(exc), token)}") from None
