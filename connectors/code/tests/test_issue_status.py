"""Issue reads: a task learns what an issue asks for, bounded, and never over a pull request."""

from typing import Any

import httpx
import pytest

from ppma_code.github import MAX_ISSUE_BODY, GitHub
from ppma_code.manifest import MANIFEST
from ppma_code.tools import Tools
from ppma_contracts.manifest import ToolEffect


def _tools(handler: Any) -> Tools:
    return Tools(GitHub("token", transport=httpx.MockTransport(handler)))


@pytest.mark.anyio
async def test_an_issue_is_read_by_its_work_uri(github: Any) -> None:
    """The description the sensor never reports reaches the delegation that needs it."""
    hit = github.hit(
        7,
        pr=False,
        title="Nightly soak leaves a lock",
        body_text="After the soak the lock file stays; the next run then refuses to start.",
        labels=("type/bug",),
        assignees=("owner",),
    )
    state, issue = await _tools(github.handler).run(
        "issue_status", {"work": "code://github/o/r/issues/7"}
    )
    assert state == "executed"
    assert issue["kind"] == "issue"
    assert issue["number"] == 7
    assert issue["repo"] == "o/r"
    assert issue["title"] == hit["title"]
    assert issue["body"].startswith("After the soak")
    assert issue["truncated"] is False
    assert issue["state"] == "open"
    assert issue["labels"] == ["type/bug"]
    assert issue["assignees"] == ["owner"]
    assert issue["mine"] is True


@pytest.mark.anyio
async def test_a_long_description_is_cut_and_marked(github: Any) -> None:
    github.hit(8, pr=False, body_text="x" * (MAX_ISSUE_BODY + 1))
    state, issue = await _tools(github.handler).run("issue_status", {"repo": "o/r", "number": 8})
    assert state == "executed"
    assert len(issue["body"]) == MAX_ISSUE_BODY
    assert issue["truncated"] is True


@pytest.mark.anyio
async def test_a_pull_request_is_refused(github: Any) -> None:
    """``/issues/{n}`` answers for a pull request too; reading its description is not this tool."""
    github.hit(9, pr=True)
    state, reason = await _tools(github.handler).run("issue_status", {"repo": "o/r", "number": 9})
    assert state == "rejected"
    assert "pull request" in str(reason)
    assert "pr_status" in str(reason)


@pytest.mark.anyio
async def test_work_must_name_an_issue(github: Any) -> None:
    state, reason = await _tools(github.handler).run(
        "issue_status", {"work": "code://github/o/r/pulls/7"}
    )
    assert state == "rejected"
    assert "issues/" in str(reason)


def test_the_read_is_declared_free() -> None:
    """A description read costs nothing to place: no effect, so the runtime never asks."""
    (tool,) = [tool for tool in MANIFEST.tools if tool.name == "code.issue_status"]
    assert tool.effect is ToolEffect.NONE
    assert tool.default_threshold == 0.0
    assert tool.input_schema["anyOf"] == [{"required": ["work"]}, {"required": ["repo", "number"]}]
