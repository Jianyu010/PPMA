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
async def test_same_named_checks_from_one_app_do_not_hide_failure(github: Any) -> None:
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
    assert await github.client().checks("o/r", "sha") == ("failing", ("check",))
    from ppma_code.checks import gate_evidence

    runs = [dict(run, head_sha="sha") for run in github.checks["sha"]]
    evidence = gate_evidence(runs, ["check"], "sha", complete=True, draft=False, unchanged=True)
    assert evidence["passed"] is False
    assert len(evidence["runs"]) == 2


def test_newest_commit_status_supersedes_previous_context_value() -> None:
    from ppma_code.checks import summarize

    runs = [
        {
            "id": index,
            "name": "merge-gate",
            "app": {"id": "commit-status"},
            "status": "completed",
            "conclusion": conclusion,
        }
        for index, conclusion in enumerate(["failure", "success"], start=1)
    ]
    assert summarize(runs) == ("passing", ())


@pytest.mark.parametrize(
    ("suites", "passed"), [((10, 10), True), ((10, 11), False), ((None, None), False)]
)
def test_reruns_require_the_same_identified_check_suite(
    suites: tuple[int | None, int | None],
    passed: bool,
) -> None:
    from ppma_code.checks import gate_evidence

    runs = [
        {
            "id": index,
            "name": "build",
            "app": {"id": 1},
            "check_suite": {"id": suite},
            "head_sha": "sha",
            "status": "completed",
            "conclusion": conclusion,
        }
        for index, (suite, conclusion) in enumerate(
            zip(suites, ["failure", "success"], strict=True), 1
        )
    ]
    evidence = gate_evidence(runs, ["build"], "sha", complete=True, draft=False, unchanged=True)
    assert evidence["passed"] is passed
    assert len(evidence["runs"]) == (1 if passed else 2)


def test_ready_tool_always_requires_confirmation() -> None:
    from ppma_code.manifest import MANIFEST

    tool = next(t for t in MANIFEST.tools if t.name == "code.ready_for_review")
    assert tool.requires_confirmation


@pytest.mark.anyio
@pytest.mark.parametrize("changed", [False, True])
async def test_status_reads_checks_once_and_brackets_them_with_pr_snapshots(
    github: Any, monkeypatch: pytest.MonkeyPatch, changed: bool
) -> None:
    github.hit(7)
    github.checks["sha7"] = [
        {
            "id": 1,
            "name": "check",
            "head_sha": "sha7",
            "app": {"id": 1},
            "status": "completed",
            "conclusion": "success",
        }
    ]
    client = github.client()
    original = client._call
    paths: list[str] = []

    async def counted(method: str, path: str, **kwargs: Any) -> Any:
        paths.append(path)
        result = await original(method, path, **kwargs)
        if changed and path.endswith("/pulls/7") and paths.count(path) == 2:
            result["head"]["sha"] = "changed-head"
        return result

    monkeypatch.setattr(client, "_call", counted)
    status, result = await Tools(client).run(
        "pr_status", {"repo": "o/r", "number": 7, "required_checks": ["check"]}
    )
    assert status == "executed"
    assert paths.count("/repos/o/r/commits/sha7/check-runs") == 1
    assert paths.count("/repos/o/r/pulls/7") == 2
    assert result["gate"]["passed"] is (not changed)
