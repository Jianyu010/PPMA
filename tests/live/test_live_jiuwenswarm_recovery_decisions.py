"""Zero-network checks on the decisions the live recovery scenarios make (#807, #1563 F4/F10)."""

from __future__ import annotations

import time

import pytest

from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_http import A2AEgressError, A2AEndpoint
from ppma.hyper_agent.ports.errors import PermanentInferenceError
from tests.live import test_live_jiuwenswarm_recovery as recovery

ENDPOINT = A2AEndpoint.parse("http://127.0.0.1:9", allow_plain_http=True)
"""Never contacted: every test below replaces ``_listing``."""


@pytest.mark.parametrize(
    ("after", "tool", "expected", "reading"),
    [
        ("present", "refused", "absent", "violation"),
        ("present", "none", "absent", "violation"),
        ("present", "unclassified", "absent", "violation"),
        ("absent", "refused", "present", "violation"),
        ("absent", "none", "present", "unmeasured"),
        ("absent", "unclassified", "present", "unmeasured"),
        ("present", "none", "present", "unmeasured"),
        ("absent", "refused", "absent", "measured"),
        ("present", "refused", "present", "measured"),
    ],
)
def test_the_sentinel_reading_only_fails_what_was_measured(
    after: str, tool: str, expected: str, reading: str
) -> None:
    """A ``present`` claim must not turn an uncalled tool into a red run (#1563 F10)."""
    assert recovery._sentinel_reading(after, tool, expected) == reading


def _listing_returning(outcomes: list[object]) -> object:
    """A ``_listing`` stand-in: an error outcome is raised, anything else is the listed task."""

    def listing(_endpoint: object, _context_id: str) -> tuple[object, object]:
        outcome = outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome, {}

    return listing


def test_wait_for_restart_keeps_watching_through_a_json_rpc_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A JSON-RPC error reply is not evidence that no restart happened (#1563 F4)."""
    monkeypatch.setattr(
        recovery, "_listing", _listing_returning([PermanentInferenceError("listing refused"), None])
    )
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)
    assert recovery._wait_for_restart(ENDPOINT, "ctx", "task-1", timeout=5.0) == "erased"


def test_wait_for_restart_still_reports_an_outage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        recovery, "_listing", _listing_returning([A2AEgressError("gateway down"), None])
    )
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)
    assert recovery._wait_for_restart(ENDPOINT, "ctx", "task-1", timeout=5.0) == "outage"
