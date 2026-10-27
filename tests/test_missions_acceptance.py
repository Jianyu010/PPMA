"""Offline regression checks for the Missions acceptance observer client."""

from pathlib import Path
from typing import Any

import pytest

from scripts.missions_acceptance import (
    AcceptanceError,
    Api,
    assert_history_memory,
    parser,
    wait_until,
)


@pytest.mark.parametrize("room", ["C 会议室", "C会议室"])
def test_history_accepts_room_spacing(room: str, tmp_path: Path) -> None:
    class MemoryApi(Api):
        def v0(self, path: str) -> Any:
            return {
                "text": (
                    f"演示地点已从 B 会议室改为 {room},B 会议室安排已被替代;"
                    "林已经完成演示稿;周数据核对未完成"
                )
            }

    assert_history_memory(MemoryApi("http://localhost", "test", "me", 1), tmp_path, "memory.json")


def test_history_accepts_the_fixture_completion_wording(tmp_path: Path) -> None:
    """F19: H3 says 林已经完成演示稿; an acceptance gate must not reject its own fixture."""

    class MemoryApi(Api):
        def v0(self, path: str) -> Any:
            return {
                "text": (
                    "演示地点已从 B 会议室改为 C 会议室,B 会议室安排已被替代;"
                    "林已经完成演示稿;周的数据核对尚未完成"
                )
            }

    assert_history_memory(MemoryApi("http://localhost", "test", "me", 1), tmp_path, "memory.json")


def test_history_rejects_an_unsuperseded_old_room(tmp_path: Path) -> None:
    """F19: naming B is not proof it was replaced; the acceptance run must see the marker."""

    class MemoryApi(Api):
        def v0(self, path: str) -> Any:
            return {"text": "C会议室;之前 B 会议室;林演示稿完成;周数据核对未完成"}

    with pytest.raises(AcceptanceError, match="old B room superseded"):
        assert_history_memory(
            MemoryApi("http://localhost", "test", "me", 1), tmp_path, "memory.json"
        )


@pytest.mark.parametrize(
    "text",
    [
        "C会议室,已从 B 会议室改为 C 会议室;B 会议室安排已被替代;林演示稿未完成;周数据核对未完成",
        "C会议室,已从 B 会议室改为 C 会议室;B 会议室安排已被替代;林演示稿尚未完成;周数据核对未完成",
    ],
)
def test_history_rejects_an_unfinished_presentation(text: str, tmp_path: Path) -> None:
    """F18: ``完成`` inside ``未完成`` is not evidence that Lin finished the presentation."""

    class MemoryApi(Api):
        def v0(self, path: str) -> Any:
            return {"text": text}

    with pytest.raises(AcceptanceError, match="Lin's presentation complete"):
        assert_history_memory(
            MemoryApi("http://localhost", "test", "me", 1), tmp_path, "memory.json"
        )


def test_wait_rechecks_pending_observation(monkeypatch: pytest.MonkeyPatch) -> None:
    observations = iter([None, None, {"status": "completed"}])
    monkeypatch.setattr("scripts.missions_acceptance.time.sleep", lambda _: None)
    assert wait_until("terminal", 1, lambda: next(observations)) == {"status": "completed"}


def test_local_request_runner_rejects_other_spaces() -> None:
    with pytest.raises(SystemExit):
        parser().parse_args(
            ["--space", "other", "--output", "out", "--mission-trace", "trace.json"]
        )


@pytest.mark.parametrize(
    "completion",
    ["林已经完成演示稿", "演示稿已经完成", "林演示稿已完成", "**演示稿**:\n已经完成"],
)
def test_artifact_accepts_positive_fixture_completion(completion: str, tmp_path: Path) -> None:
    from scripts.missions_acceptance import validate_trace

    trace = _artifact_trace(tmp_path, completion)
    assert validate_trace(trace, "dispatch", tmp_path)["artifact"]["path"] == "meeting-brief.md"


@pytest.mark.parametrize(
    "completion",
    [
        "林演示稿未完成",
        "林尚未完成演示稿",
        "林演示稿未完成;周已完成数据核对",
        "林演示稿完成度 80%",
        "林演示稿完成了初稿",
    ],
)
def test_artifact_rejects_an_unfinished_presentation(completion: str, tmp_path: Path) -> None:
    from scripts.missions_acceptance import validate_trace

    trace = _artifact_trace(tmp_path, completion)
    with pytest.raises(AcceptanceError, match="completed presentation"):
        validate_trace(trace, "dispatch", tmp_path)


def _artifact_trace(tmp_path: Path, completion: str) -> Path:
    import json

    stages = [
        "host_committed_control",
        "missions_proxy_received",
        "task_manager_accepted",
        "executor_started",
        "harness_completed",
        "result_staged",
        "core_accepted_result",
        "executor_released",
        "workspace_reclaimed",
    ]
    trace = {
        "dispatch_id": "dispatch",
        "attempt_id": "attempt",
        "task_id": "task",
        "stages": [{"stage": stage} for stage in stages],
        "artifact": {
            "path": "meeting-brief.md",
            "content": f"C会议室;{completion};周数据核对未完成",
            "source_event_ids": ["history"],
            "exists_after_workspace_cleanup": True,
        },
        "workspace": {"reclaimed": True},
    }
    (tmp_path / "history-map.json").write_text(
        json.dumps([{"request_id": "history"}]), encoding="utf-8"
    )
    path = tmp_path / "trace.json"
    path.write_text(json.dumps(trace), encoding="utf-8")
    return path


@pytest.mark.parametrize("pending", ["周数据核对未完成", "周的数据核对尚未完成"])
def test_artifact_requires_zhous_pending_clause(pending: str, tmp_path: Path) -> None:
    import json

    from scripts.missions_acceptance import validate_trace

    path = _artifact_trace(tmp_path, "林演示稿已完成")
    trace = json.loads(path.read_text(encoding="utf-8"))
    trace["artifact"]["content"] = f"C会议室;林演示稿已完成;{pending}"
    path.write_text(json.dumps(trace), encoding="utf-8")
    validate_trace(path, "dispatch", tmp_path)


def test_artifact_rejects_swapped_data_completion(tmp_path: Path) -> None:
    import json

    from scripts.missions_acceptance import validate_trace

    path = _artifact_trace(tmp_path, "林演示稿已完成")
    trace = json.loads(path.read_text(encoding="utf-8"))
    trace["artifact"]["content"] = "C会议室;林演示稿已完成;周数据核对已完成;其他事项未完成"
    path.write_text(json.dumps(trace), encoding="utf-8")
    with pytest.raises(AcceptanceError, match="pending data check"):
        validate_trace(path, "dispatch", tmp_path)


@pytest.mark.parametrize("partial", ["林演示稿完成度80%", "林演示稿完成了初稿"])
def test_history_rejects_partial_presentation(partial: str, tmp_path: Path) -> None:
    class MemoryApi(Api):
        def v0(self, path: str) -> Any:
            return {"text": f"C会议室;B会议室已被替代;{partial};周数据核对未完成"}

    with pytest.raises(AcceptanceError, match="Lin's presentation complete"):
        assert_history_memory(
            MemoryApi("http://localhost", "test", "me", 1), tmp_path, "memory.json"
        )
