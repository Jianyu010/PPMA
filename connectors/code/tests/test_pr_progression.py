"""A skipped job and a draft are not proof of a current-head gate pass (#2003)."""

from typing import Any

import pytest

from ppma_code.tools import Tools


@pytest.mark.anyio
@pytest.mark.parametrize("conclusion", ["skipped", "neutral", None, "unknown", "startup_failure"])
async def test_non_success_conclusions_never_pass(github: Any, conclusion: str | None) -> None:
    github.checks["sha"] = [{"name": "check", "status": "completed", "conclusion": conclusion}]
    state, _ = await github.client().checks("o/r", "sha")
    assert state != "passing"


@pytest.mark.anyio
async def test_status_requires_each_named_gate_and_the_expected_head(github: Any) -> None:
    github.hit(7)
    github.checks["sha7"] = [{"name": "check", "status": "completed", "conclusion": "success"}]
    status, result = await Tools(github.client()).run(
        "pr_status", {"repo": "o/r", "number": 7, "required_checks": ["check", "merge-gate"]}
    )
    assert status == "executed"
    assert result["gate"]["passed"] is False
    assert result["gate"]["missing"] == ["merge-gate"]


@pytest.mark.anyio
async def test_ready_refuses_a_stale_head_without_mutating(github: Any) -> None:
    github.hit(7)
    github.pulls[7]["draft"] = True
    status, reason = await Tools(github.client()).run(
        "ready_for_review", {"repo": "o/r", "number": 7, "expected_head": "a" * 40}
    )
    assert status == "rejected"
    assert "head" in reason
    assert github.writes == []


@pytest.mark.anyio
async def test_ready_is_read_back_and_idempotent(github: Any) -> None:
    github.hit(7)
    github.pulls[7].update(node_id="PR7", draft=True, head={"sha": "a" * 40})
    tools = Tools(github.client())
    for _ in range(2):
        status, result = await tools.run(
            "ready_for_review", {"repo": "o/r", "number": 7, "expected_head": "a" * 40}
        )
        assert status == "executed"
        assert result["draft"] is False
    assert len(github.writes) == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("gate_state", "passed"), [("success", True), ("pending", False), ("failure", False)]
)
async def test_gate_includes_commit_status_context_and_current_sha(
    github: Any, gate_state: str, passed: bool
) -> None:
    github.hit(7)
    github.checks["sha7"] = [
        {
            "id": 1,
            "name": "check",
            "head_sha": "sha7",
            "status": "completed",
            "conclusion": "success",
        }
    ]
    github.status_contexts = {"sha7": [{"id": 2, "context": "merge-gate", "state": gate_state}]}
    status, result = await Tools(github.client()).run(
        "pr_status", {"repo": "o/r", "number": 7, "required_checks": ["check", "merge-gate"]}
    )
    assert status == "executed"
    assert result["gate"]["passed"] is passed


@pytest.mark.anyio
async def test_a_newer_rerun_supersedes_its_previous_failure(github: Any) -> None:
    github.checks["sha"] = [
        {
            "id": 1,
            "name": "check",
            "app": {"id": 1},
            "status": "completed",
            "conclusion": "failure",
        },
        {
            "id": 2,
            "name": "check",
            "app": {"id": 1},
            "status": "completed",
            "conclusion": "success",
        },
    ]
    assert await github.client().checks("o/r", "sha") == ("passing", ())


def test_ready_tool_always_requires_confirmation() -> None:
    from ppma_code.manifest import MANIFEST

    tool = next(t for t in MANIFEST.tools if t.name == "code.ready_for_review")
    assert tool.requires_confirmation
