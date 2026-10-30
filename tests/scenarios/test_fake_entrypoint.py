"""#1291: a distilled draft is executable on the fake profile, and cannot fake a pass."""

from __future__ import annotations

import asyncio
import itertools
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from tests.scenarios import fake_entrypoint, runner
from tests.scenarios.distill import distill
from tests.scenarios.fake_entrypoint import run_case
from tests.scenarios.schema import Case, Scenario

ROOT = Path(__file__).resolve().parents[2]


def _message(**fields: object) -> dict[str, object]:
    base: dict[str, object] = {
        "id": "01HZZZZZZZZZZZZZZZZZZZZZZZ",
        "kind": "event",
        "type": "user.request",
        "space": "me",
        "source": "ppma",
        "payload": {"text": "Summarise the synthetic week"},
        "occurred_at": "2026-10-26T10:00:00Z",
    }
    base.update(fields)
    return base


def _recording(tmp_path: Path) -> Path:
    """A synthetic export: two requests and one app event, as `ppma export` writes them."""
    path = tmp_path / "export.zip"
    messages = [
        _message(),
        _message(kind="event", type="fake.note", source="fakenotes", payload={"text": "synthetic"}),
    ]
    rows = [
        {"seq": number, "recorded_at": "2026-10-26T10:00:00Z", "message": message}
        for number, message in enumerate(messages, start=1)
    ]
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"export_version": 1}))
        archive.writestr(
            "ledger/events.jsonl", "".join(json.dumps(row) + "\n" for row in rows) + "\n"
        )
    return path


def _draft(tmp_path: Path) -> dict[str, Any]:
    return distill(_recording(tmp_path), case_id="long-trace", scenario="core-demo", synthetic=True)


def test_a_distilled_draft_rehearses_on_the_fake_profile(tmp_path: Path) -> None:
    draft = _draft(tmp_path)
    assert Case.model_validate(draft).backends == ["fake"]
    receipt = run_case(draft, {"backend": "fake"})
    assert receipt == {
        "steps": [True, True],
        "predicates": [True],
        "hard_invariants": True,
        "calls_used": 0,
    }


def test_a_predicate_the_recording_never_satisfies_fails_the_rehearsal(tmp_path: Path) -> None:
    draft = _draft(tmp_path)
    draft["predicates"] = [{"ledger": {"kind": "command", "type": "never.sent", "count": ">=1"}}]
    receipt = run_case(draft, {"backend": "fake"})
    assert receipt["steps"] == [True, True]
    assert receipt["predicates"] == [False]
    assert receipt["hard_invariants"] is True


def test_settlement_waits_for_the_ledger_to_stop_growing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Idle alone is not the spec's barrier: the ledger head must stand still too (#1291 F1)."""
    heads = iter([3, 4, 4, 4, 4])
    reads = 0

    async def head(_app: object) -> dict[str, object]:
        nonlocal reads
        reads += 1
        return {"head": next(heads)}

    async def idle(_app: object) -> str:
        return "idle"

    monkeypatch.setattr(fake_entrypoint, "_head", head)
    monkeypatch.setattr(fake_entrypoint, "_state", idle)
    # The app is idle from the first poll, yet the step's own entry lands only on the second:
    # a single idle read would have evaluated predicates against three entries instead of four.
    assert asyncio.run(fake_entrypoint._settled(object())) is True
    assert reads == 5


def test_a_ledger_that_keeps_growing_never_settles(monkeypatch: pytest.MonkeyPatch) -> None:
    counter = itertools.count()

    async def head(_app: object) -> dict[str, object]:
        return {"head": next(counter)}

    monkeypatch.setattr(fake_entrypoint, "_head", head)
    monkeypatch.setattr(fake_entrypoint, "SETTLE_SECONDS", 0.2)
    monkeypatch.setattr(fake_entrypoint, "POLL_SECONDS", 0.01)
    assert asyncio.run(fake_entrypoint._settled(object())) is False


def test_a_live_backend_is_refused_rather_than_pretending_to_run(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="fake profile"):
        run_case(_draft(tmp_path), {"backend": "openai-compat"})


@pytest.mark.parametrize(
    "pin",
    [
        {"id": "not-a-ulid"},
        {"id": 7},
        {"occurred_at": "2026-10-20 09:00"},
        {"occurred_at": "2026-10-20T09:00:00"},
        {"occurred_at": 42},
    ],
)
def test_malformed_pinned_event_fields_block_before_any_build(
    monkeypatch: pytest.MonkeyPatch, pin: dict[str, Any]
) -> None:
    monkeypatch.setattr(
        fake_entrypoint, "build", lambda *a, **k: pytest.fail("built an unsupported case")
    )
    case = {
        "steps": [{"event": {"type": "fake.probe", "payload": {}, **pin}}],
        "predicates": [],
    }
    receipt = run_case(case, {"backend": "fake"})
    assert set(receipt) == {"blocked", "calls_used"}
    assert receipt["calls_used"] == 0
    assert "event" in receipt["blocked"]


def test_the_runner_observes_the_dry_run_as_a_local_pass(tmp_path: Path) -> None:
    """The acceptance path: `distill` -> the runner's own child harness -> OBSERVED_PASS."""
    case = Case.model_validate(_draft(tmp_path))
    result = runner._case_result(
        ROOT,
        cast(Scenario, SimpleNamespace(id="core-demo")),
        case,
        "a" * 64,
        agent="fake",
        model="fake",
        backend="fake",
        platform="linux",
    )
    assert result["state"] == "OBSERVED_PASS", result.get("reason")
    assert result["calls_used"] == 0
    assert result["implementation"] == "automated"
