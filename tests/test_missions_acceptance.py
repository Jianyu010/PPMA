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
