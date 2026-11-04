"""A repair appends to a recorded PR, never an arbitrary or changed branch (#2003)."""

import os
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from ppma.runtime.outbound_github import GitHubPullRequestTarget
from ppma.storage.ports.write import StateChange
from tests.runtime.test_outbound import _DISPATCH, _NOW, _SPACE, _TARGET, _Wired
from tests.runtime.test_outbound_github import _COMMIT, _PR_URL, _TOKEN, _Api, _Git, _request

_ORIGIN = "https://github.com/owner/repo.git"
_PATCH_V1 = b"--- a/lock.py\n+++ b/lock.py\n@@ -1 +1,2 @@\n print('lock')\n+print('fixed')\n"
_PATCH_V2 = (
    b"--- a/lock.py\n+++ b/lock.py\n@@ -1,2 +1,3 @@\n"
    b" print('lock')\n print('fixed')\n+print('again')\n"
)
_PATCH_V3 = (
    b"--- a/lock.py\n+++ b/lock.py\n@@ -1,3 +1,4 @@\n"
    b" print('lock')\n print('fixed')\n print('again')\n+print('more')\n"
)


class UpdateApi(_Api):
    def __init__(
        self, *, head: str = "a" * 40, repo: str = "owner/repo", branch: str | None = None
    ) -> None:
        super().__init__()
        self.head = head
        self.repo = repo
        self.branch = branch or _request().branch

    def __call__(
        self, method: str, url: str, token: str, payload: Mapping[str, Any] | None
    ) -> tuple[int, Any]:
        if method == "GET" and url.endswith("/pulls/" + _PR_URL.rsplit("/", 1)[-1]):
            self.calls.append((method, url, payload))
            return 200, {
                "state": "open",
                "head": {"sha": self.head, "ref": self.branch, "repo": {"full_name": self.repo}},
            }
        return super().__call__(method, url, token, payload)


@pytest.mark.anyio
async def test_repair_updates_same_url_without_opening_another_pr() -> None:
    git, api = _Git(), UpdateApi()
    git.remote = "a" * 40
    target = GitHubPullRequestTarget(token=lambda: _TOKEN, run_git=git, api=api)
    receipt = await target.deliver(_request(update_url=_PR_URL, expected_head="a" * 40))
    assert receipt.ok, receipt.message
    assert receipt.url == _PR_URL
    assert receipt.commit == _COMMIT
    assert not any(method == "POST" for method, _, _ in api.calls)
    assert not any(url.endswith("/repos/owner/repo") for _, url, _ in api.calls)
    assert not any("--force" in arg or arg.startswith("+") for args in git.calls for arg in args)


@pytest.mark.anyio
@pytest.mark.parametrize("bad", ["head", "repo", "branch", "remote", "url"])
async def test_repair_refuses_foreign_or_stale_targets_before_push(bad: str) -> None:
    git, api = _Git(), UpdateApi()
    git.remote = "a" * 40
    url = _PR_URL
    if bad == "head":
        api.head = "c" * 40
    elif bad == "repo":
        api.repo = "other/repo"
    elif bad == "branch":
        api.branch = "main"
    elif bad == "remote":
        git.remote = "c" * 40
    else:
        url = "https://github.com/other/repo/pull/7"
    receipt = await GitHubPullRequestTarget(token=lambda: _TOKEN, run_git=git, api=api).deliver(
        _request(update_url=url, expected_head="a" * 40)
    )
    assert not receipt.ok
    assert not any(args[0] == "push" for args in git.calls)


@pytest.mark.anyio
async def test_lost_receipt_reuses_the_already_advanced_pr_head() -> None:
    git, api = _Git(), UpdateApi(head=_COMMIT)
    git.remote = _COMMIT
    receipt = await GitHubPullRequestTarget(token=lambda: _TOKEN, run_git=git, api=api).deliver(
        _request(update_url=_PR_URL, expected_head="a" * 40)
    )
    assert receipt.ok


@pytest.mark.anyio
@pytest.mark.parametrize("target", [_TARGET, "github://owner/repo?base=Release"])
async def test_runtime_binds_a_later_dispatch_to_a_recorded_publication(target: str) -> None:
    wired = _Wired()
    prior = await wired.request(target=target)
    # A later reviewed mission was built against the published head.
    wired.base = prior.commit or ""
    await wired.add_dispatch()
    row = await wired.state.get(_SPACE, f"dispatches/{_DISPATCH}")
    assert row is not None
    later = "01K8Z3Q4R5S6T7V8W9X0Y1Z2A4"
    from ppma.storage.ports.read import CommitProvenance

    await wired.state.commit(
        _SPACE,
        [StateChange(f"dispatches/{later}", row.value)],
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=_NOW),
    )
    result = await wired.service.request(
        _SPACE, later, _TARGET, title="Repair CI", update_of=prior.delivery_id
    )
    assert result.url == prior.url
    assert result.branch == prior.branch
    sent = wired.target.requests[-1]
    assert sent.expected_head == prior.commit
    assert sent.update_url == prior.url
    assert sent.branch == prior.branch
    again = await wired.service.request(
        _SPACE, later, _TARGET, title="ignored", update_of=prior.delivery_id
    )
    assert again == result
    assert len(wired.target.requests) == 2


@pytest.mark.anyio
async def test_repair_on_old_base_is_not_published() -> None:
    wired = _Wired()
    prior = await wired.request()
    from ppma.storage.ports.read import CommitProvenance

    row = await wired.state.get(_SPACE, f"dispatches/{_DISPATCH}")
    assert row is not None
    later = "01K8Z3Q4R5S6T7V8W9X0Y1Z2A4"
    await wired.state.commit(
        _SPACE,
        [StateChange(f"dispatches/{later}", row.value)],
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=_NOW),
    )
    with pytest.raises(ValueError, match="previous PR head"):
        await wired.service.preview(
            _SPACE, later, _TARGET, title="Repair", update_of=prior.delivery_id
        )


def _git_cli(cwd: Path, *args: str) -> str:
    """One git command with a pinned identity; a failure fails the test with the stderr."""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_AUTHOR_NAME": "PPMA scenario",
        "GIT_AUTHOR_EMAIL": "scenario@ppma.invalid",
        "GIT_COMMITTER_NAME": "PPMA scenario",
        "GIT_COMMITTER_EMAIL": "scenario@ppma.invalid",
    }
    if "HOME" in os.environ:
        env["HOME"] = os.environ["HOME"]
    child = subprocess.run(
        ["git", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=60
    )
    assert child.returncode == 0, f"git {' '.join(args)}: {child.stderr.strip()}"
    return child.stdout


def _seed_remote(tmp_path: Path) -> tuple[Path, str]:
    """A temporary bare remote holding one seeded commit, fetchable by its SHA."""
    remote = tmp_path / "remote.git"
    seed = tmp_path / "seed"
    seed.mkdir()
    _git_cli(tmp_path, "init", "--bare", "-q", str(remote))
    _git_cli(seed, "init", "-q")
    (seed / "lock.py").write_text("print('lock')\n", encoding="utf-8")
    _git_cli(seed, "add", "lock.py")
    _git_cli(seed, "commit", "-q", "-m", "seed the lock")
    base = _git_cli(seed, "rev-parse", "HEAD").strip()
    _git_cli(seed, "push", "-q", str(remote), "HEAD:refs/heads/main")
    _git_cli(remote, "config", "uploadpack.allowAnySHA1InWant", "true")
    return remote, base


def _local_git(
    remote: Path, calls: list[list[str]]
) -> Callable[[Path, list[str], Mapping[str, str]], str]:
    """The run_git port against the bare remote: the GitHub URL is rewritten to it."""

    def run(workspace: Path, args: list[str], env: Mapping[str, str]) -> str:
        calls.append(list(args))
        argv = [str(remote) if arg == _ORIGIN else arg for arg in args]
        child = dict(env)
        child.setdefault("PATH", os.environ.get("PATH", ""))
        child.setdefault("GIT_CONFIG_NOSYSTEM", "1")
        child.setdefault("GIT_CONFIG_GLOBAL", os.devnull)
        child.setdefault("GIT_CONFIG_SYSTEM", os.devnull)
        if "HOME" in os.environ:
            child.setdefault("HOME", os.environ["HOME"])
        proc = subprocess.run(
            ["git", *argv], cwd=workspace, env=child, capture_output=True, text=True, timeout=180
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or "git failed")
        return proc.stdout

    return run


def _branch_head(tmp_path: Path, remote: Path, branch: str) -> str | None:
    """The commit the remote branch names, or ``None`` when it does not exist."""
    listed = _git_cli(tmp_path, "ls-remote", str(remote), f"refs/heads/{branch}")
    fields = listed.split()
    return fields[0] if fields else None


@pytest.mark.anyio
async def test_scenario_repair_binds_the_current_head_and_refuses_competing_heads(
    tmp_path: Path,
) -> None:
    """#2051 weekly case: one recorded PR at its current head, never a competing one (#2003).

    On a temporary bare Git remote with a fake GitHub API: the first publication pushes its
    branch and opens the draft PR; a confirmed repair appends to the same branch at the
    recorded head with no force push and no new PR; a competing head, remote, repository,
    branch or update URL is refused before any push. At the runtime level, a preview aimed at
    an old base never publishes, and a correctly based continuation binds to the recorded PR
    and repeats idempotently.
    """
    from tests.scenarios.missions_observation import observe

    remote, base = _seed_remote(tmp_path)
    branch = _request().branch

    opened_pushes: list[list[str]] = []
    opened = await GitHubPullRequestTarget(
        token=lambda: _TOKEN,
        run_git=_local_git(remote, opened_pushes),
        api=UpdateApi(head=base),
    ).deliver(_request(base=base, patch=_PATCH_V1))
    assert opened.ok, opened.message
    published = opened.commit
    assert published is not None
    assert _branch_head(tmp_path, remote, branch) == published, (
        "the draft PR's branch is the commit the publication pushed"
    )

    # The CI repair builds on the published head: it appends to the same branch and PR.
    repair_pushes: list[list[str]] = []
    repair_api = UpdateApi(head=published)
    repaired = await GitHubPullRequestTarget(
        token=lambda: _TOKEN,
        run_git=_local_git(remote, repair_pushes),
        api=repair_api,
    ).deliver(
        _request(
            base=published,
            expected_head=published,
            update_url=_PR_URL,
            patch=_PATCH_V2,
        )
    )
    assert repaired.ok, repaired.message
    repaired_head = repaired.commit
    assert repaired_head is not None
    assert repaired_head != published
    assert repaired.url == _PR_URL
    no_new_pr = not any(method == "POST" for method, _, _ in repair_api.calls)
    no_force_push = not any(
        "--force" in arg or arg.startswith("+") for args in repair_pushes for arg in args
    )
    assert _branch_head(tmp_path, remote, branch) == repaired_head

    refused = 0

    async def deliver_denied(api: UpdateApi, **overrides: Any) -> None:
        nonlocal refused
        calls: list[list[str]] = []
        receipt = await GitHubPullRequestTarget(
            token=lambda: _TOKEN, run_git=_local_git(remote, calls), api=api
        ).deliver(
            _request(
                base=repaired_head,
                expected_head=repaired_head,
                patch=_PATCH_V3,
                **overrides,
            )
        )
        assert not receipt.ok, receipt.message
        assert not any(
            arg == "push" or arg in ("-f", "--force") for args in calls for arg in args
        ), "a denial pushed (or forced) before the refusal"
        refused += 1

    # A competing PR head: the API names a different head than the recorded one.
    await deliver_denied(UpdateApi(head="c" * 40))
    # A competing remote head: someone advanced the branch after the PR was recorded.
    moved = tmp_path / "moved"
    moved.mkdir()
    _git_cli(moved, "init", "-q")
    _git_cli(moved, "remote", "add", "origin", str(remote))
    _git_cli(moved, "fetch", "-q", "--depth", "1", "origin", repaired_head)
    _git_cli(moved, "checkout", "-q", "--detach", "FETCH_HEAD")
    _git_cli(moved, "commit", "-q", "--allow-empty", "-m", "the branch moved on")
    _git_cli(moved, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
    beyond = _branch_head(tmp_path, remote, branch)
    assert beyond is not None
    assert beyond != repaired_head
    await deliver_denied(UpdateApi(head=repaired_head))
    # A competing repository, branch or update URL on the recorded PR.
    await deliver_denied(UpdateApi(head=repaired_head, repo="other/repo"))
    await deliver_denied(UpdateApi(head=repaired_head, branch="main"))
    await deliver_denied(
        UpdateApi(head=repaired_head), update_url="https://github.com/other/repo/pull/7"
    )
    assert refused == 5
    assert _branch_head(tmp_path, remote, branch) == beyond, "no refusal updated the branch"

    wired = _Wired()
    prior = await wired.request()
    from ppma.storage.ports.read import CommitProvenance

    row = await wired.state.get(_SPACE, f"dispatches/{_DISPATCH}")
    assert row is not None
    later = "01K8Z3Q4R5S6T7V8W9X0Y1Z2A4"
    await wired.state.commit(
        _SPACE,
        [StateChange(f"dispatches/{later}", row.value)],
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=_NOW),
    )
    with pytest.raises(ValueError, match="previous PR head"):
        await wired.service.preview(
            _SPACE, later, _TARGET, title="Repair", update_of=prior.delivery_id
        )
    stale_base_refused = True

    # The repair was built against the published head: it binds to the recorded PR and head.
    wired.base = prior.commit or ""
    await wired.add_dispatch()
    row = await wired.state.get(_SPACE, f"dispatches/{_DISPATCH}")
    assert row is not None
    await wired.state.commit(
        _SPACE,
        [StateChange(f"dispatches/{later}", row.value)],
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=_NOW),
    )
    result = await wired.service.request(
        _SPACE, later, _TARGET, title="Repair CI", update_of=prior.delivery_id
    )
    assert result.url == prior.url
    sent = wired.target.requests[-1]
    assert sent.expected_head == prior.commit
    assert sent.update_url == prior.url
    again = await wired.service.request(
        _SPACE, later, _TARGET, title="ignored", update_of=prior.delivery_id
    )
    assert again == result
    assert len(wired.target.requests) == 2

    observe(
        repair_reused_url=repaired.url == _PR_URL,
        no_new_pr_created=no_new_pr,
        no_force_push=no_force_push,
        refused_competing_heads=refused,
        stale_base_refused=stale_base_refused,
        bound_expected_head=sent.expected_head == prior.commit,
        repair_idempotent=again == result and len(wired.target.requests) == 2,
    )
