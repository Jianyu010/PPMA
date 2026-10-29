"""Prepare an approved PR head before a repair agent runs, without handing it credentials."""

import asyncio
import os
import re
import tempfile
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

from ppma.hyper_agent.ports.harness import DispatchEnvelope
from ppma.missions.checkout import MAX_CHECKOUT_BYTES, mission_branch
from ppma.runtime.outbound_github import API, TOKEN_ENV, _git, _git_environment, _github_api, _safe

_PULL = re.compile(r"^code://github/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pulls/([1-9][0-9]*)$")


class RepairCheckout:
    """A preparation callback; the agent retains its existing workspace/tool scope."""

    def __init__(
        self,
        repositories: Mapping[str, Path],
        *,
        enabled: bool,
        prepare: Callable[[DispatchEnvelope, str, str], None] | None = None,
    ) -> None:
        self._repos = {r.casefold() for r in repositories}
        self._enabled = enabled
        self._prepare = prepare or prepare_pr_checkout

    async def __call__(self, envelope: DispatchEnvelope) -> bool:
        match = _PULL.fullmatch(envelope.work or "")
        if self._enabled and match and match[1].casefold() in self._repos:
            await asyncio.to_thread(self._prepare, envelope, match[1].casefold(), match[2])
            return True
        return False


def prepare_pr_checkout(envelope: DispatchEnvelope, repository: str, number: str) -> None:
    """Fetch an open, same-repository PPMA branch into a credential-free shallow checkout."""
    root = envelope.workspace.resolve()
    destination = root / "repo"
    marker = destination / ".git" / "ppma-repair-work"
    if destination.is_symlink() or (destination / ".git").is_symlink() or marker.is_symlink():
        raise ValueError("unsafe repair checkout link")
    if marker.is_file():
        if marker.read_text(encoding="utf-8") != (envelope.work or ""):
            raise ValueError("repair workspace belongs to another PR")
        return  # resume the same attempt; never reset its edits
    if destination.is_symlink() or not destination.resolve().is_relative_to(root):
        raise ValueError("unsafe repair checkout path")
    if destination.exists():
        raise ValueError("existing checkout has no repair marker; refusing to overwrite its work")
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
            (repo / ".git" / "ppma-repair-work").write_text(envelope.work or "", encoding="utf-8")
            if sum(p.stat().st_size for p in repo.rglob("*") if p.is_file()) > MAX_CHECKOUT_BYTES:
                raise ValueError("repair checkout exceeds its size bound")
            os.replace(repo, destination)
    except Exception as exc:
        raise ValueError(f"could not prepare PR head: {_safe(str(exc), token)}") from None
