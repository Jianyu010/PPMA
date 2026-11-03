"""Tests for code.open_issue: creating GitHub issues with the linked account's token."""

from pathlib import Path
from typing import Any

import httpx
import pytest

from ppma_code.github import GitHub
from ppma_code.manifest import MANIFEST
from ppma_code.tools import Tools
from ppma_contracts.manifest import ToolEffect


def _tools(handler: Any) -> Tools:
    return Tools(GitHub("token", transport=httpx.MockTransport(handler)))


@pytest.mark.anyio
async def test_open_issue_creates_issue_and_returns_number_and_work_uri(github: Any) -> None:
    """A created issue returns its number and work URI, readable by issue_status (#1991)."""
    tools = _tools(github.handler)
    state, result = await tools.run(
        "open_issue",
        {
            "repo": "o/r",
            "title": "Fix memory leak in sensor",
            "body": "The sensor holds onto uncollected snapshots.",
            "labels": ["type/bug", "priority/high"],
        },
    )
    assert state == "executed"
    assert result["number"] == 100
    assert result["work"] == "code://github/o/r/issues/100"
    assert result["url"] == "https://github.com/o/r/issues/100"

    # Verifies the write payload sent to GitHub
    assert (
        "open_issue",
        "100",
        {
            "title": "Fix memory leak in sensor",
            "body": "The sensor holds onto uncollected snapshots.",
            "labels": ["type/bug", "priority/high"],
        },
    ) in github.writes

    # issue_status can immediately read the created issue by its work URI
    read_state, item = await tools.run("issue_status", {"work": result["work"]})
    assert read_state == "executed"
    assert item["number"] == 100
    assert item["repo"] == "o/r"
    assert item["title"] == "Fix memory leak in sensor"
    assert item["body"] == "The sensor holds onto uncollected snapshots."
    assert item["labels"] == ["priority/high", "type/bug"]
    assert item["state"] == "open"


@pytest.mark.anyio
async def test_open_issue_without_labels_defaults_cleanly(github: Any) -> None:
    tools = _tools(github.handler)
    state, result = await tools.run(
        "open_issue",
        {
            "repo": "o/r",
            "title": "Documentation clarification",
            "body": "README section 2 needs an example.",
        },
    )
    assert state == "executed"
    assert result["number"] == 100
    assert result["work"] == "code://github/o/r/issues/100"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "invalid_args",
    [
        {"repo": "not-owner-name", "title": "T", "body": "B"},
        {"repo": "o/r/extra", "title": "T", "body": "B"},
        {"repo": "../bad/path", "title": "T", "body": "B"},
        {"repo": "o/r", "title": "   ", "body": "B"},
        {"repo": "o/r", "title": "", "body": "B"},
        {"repo": "o/r", "title": "T"},  # missing body
        {"title": "T", "body": "B"},  # missing repo
        {"repo": "o/r", "body": "B"},  # missing title
        {"repo": "o/r", "title": "T", "body": "B", "extra": 123},  # extra forbidden
    ],
)
async def test_open_issue_invalid_arguments_return_rejected(
    github: Any, invalid_args: dict[str, Any]
) -> None:
    tools = _tools(github.handler)
    state, reason = await tools.run("open_issue", invalid_args)
    assert state == "rejected"
    assert "Invalid arguments" in str(reason)


@pytest.mark.anyio
async def test_open_issue_github_refusal_returns_bounded_rejected_reason(github: Any) -> None:
    github.fail_open_issue = True
    tools = _tools(github.handler)
    state, reason = await tools.run(
        "open_issue",
        {"repo": "o/r", "title": "T", "body": "B"},
    )
    assert state == "rejected"
    assert "GitHub refused POST /repos/o/r/issues (403)" in str(reason)


@pytest.mark.anyio
async def test_open_issue_github_unreachable_returns_bounded_error() -> None:
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused")

    tools = _tools(unreachable)
    state, reason = await tools.run(
        "open_issue",
        {"repo": "o/r", "title": "T", "body": "B"},
    )
    assert state == "rejected"
    assert "GitHub is unreachable (ConnectError)" in str(reason)


def test_open_issue_manifest_declaration() -> None:
    tool = next(t for t in MANIFEST.tools if t.name == "code.open_issue")
    assert tool.effect is ToolEffect.EXTERNAL
    assert tool.reversible is False
    assert tool.default_threshold == 0.85
    assert tool.input_schema["required"] == ["repo", "title", "body"]
    assert tool.input_schema["additionalProperties"] is False
    assert "labels" in tool.input_schema["properties"]


@pytest.mark.anyio
async def test_open_issue_runs_in_code_app(tmp_path: Path, github: Any) -> None:
    from ppma_bridge.sdk import ToolCall

    from connectors.code.tests.test_app import build

    _north, client, _runtime, app = build(tmp_path, github=github.client())
    try:
        call = ToolCall(
            tool="code.open_issue",
            args={"repo": "o/r", "title": "New issue", "body": "Details"},
            command_id="cmd-123",
        )
        res = await app.open_issue(call)
        assert res["number"] == 100
        assert res["work"] == "code://github/o/r/issues/100"
    finally:
        await client.aclose()
