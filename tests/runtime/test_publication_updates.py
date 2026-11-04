"""A repair appends to a recorded PR, never an arbitrary or changed branch (#2003)."""

from collections.abc import Mapping
from typing import Any

import pytest

from ppma.runtime.outbound_github import GitHubPullRequestTarget
from ppma.storage.ports.write import StateChange
from tests.runtime.test_outbound import _DISPATCH, _NOW, _SPACE, _TARGET, _Wired
from tests.runtime.test_outbound_github import _COMMIT, _PR_URL, _TOKEN, _Api, _Git, _request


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


@pytest.mark.anyio
async def test_scenario_repair_binds_the_current_head_and_refuses_competing_heads() -> None:
    """#2051 weekly case: one recorded PR at its current head, never a competing one (#2003).

    A confirmed repair updates the recorded PR at its current head with no force push and no new
    PR; a foreign head, repo, branch, remote or URL is refused before any push; a preview aimed
    at an old base never publishes; a correctly based continuation binds to the recorded PR and
    repeats idempotently.
    """
    from tests.scenarios.missions_observation import observe

    git, api = _Git(), UpdateApi()
    git.remote = "a" * 40
    receipt = await GitHubPullRequestTarget(token=lambda: _TOKEN, run_git=git, api=api).deliver(
        _request(update_url=_PR_URL, expected_head="a" * 40)
    )
    assert receipt.ok, receipt.message
    no_new_pr = not any(method == "POST" for method, _, _ in api.calls)
    no_force_push = not any(
        "--force" in arg or arg.startswith("+") for args in git.calls for arg in args
    )

    refused = 0
    for bad in ("head", "repo", "branch", "remote", "url"):
        g, a = _Git(), UpdateApi()
        g.remote = "a" * 40
        url = _PR_URL
        if bad == "head":
            a.head = "c" * 40
        elif bad == "repo":
            a.repo = "other/repo"
        elif bad == "branch":
            a.branch = "main"
        elif bad == "remote":
            g.remote = "c" * 40
        else:
            url = "https://github.com/other/repo/pull/7"
        denied = await GitHubPullRequestTarget(token=lambda: _TOKEN, run_git=g, api=a).deliver(
            _request(update_url=url, expected_head="a" * 40)
        )
        assert not denied.ok
        assert not any(args[0] == "push" for args in g.calls), f"{bad} pushed before refusal"
        refused += 1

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
        repair_reused_url=receipt.url == _PR_URL,
        no_new_pr_created=no_new_pr,
        no_force_push=no_force_push,
        refused_competing_heads=refused,
        stale_base_refused=stale_base_refused,
        bound_expected_head=sent.expected_head == prior.commit,
        repair_idempotent=again == result and len(wired.target.requests) == 2,
    )
