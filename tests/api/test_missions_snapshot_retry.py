"""Owner control tests retry transient snapshot reads without repeating the mutation."""

import json
from typing import Any

import pytest

from tests.api import helpers
from tests.api.test_missions_integration_loop import _control


@pytest.mark.anyio
async def test_not_ready_control_snapshot_is_read_again_without_resubmitting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    snapshot = {"task_id": "task", "binding": {"attempt_id": "new-attempt"}}

    async def request(app: Any, method: str, path: str, **kwargs: Any) -> helpers.Response:
        calls.append(method)
        if method == "POST":
            assert path.endswith("/control/resume?space=s1")
            result: Any = {"status": "not_ready", "snapshot": None}
        else:
            assert path == "/_local/missions?space=s1"
            result = [] if calls.count("GET") == 1 else [snapshot]
        return helpers.Response(200, [], json.dumps(result).encode())

    monkeypatch.setattr(helpers, "request", request)
    result = await _control(
        object(), {"task_id": "task", "task_revision": 2, "owner_epoch": 1}, "resume"
    )
    assert result == snapshot
    assert calls == ["POST", "GET", "GET"]
