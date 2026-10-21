"""#158: one real API take records and replays without any provider egress.

A stable clock and ULID source give both fresh SQLite stores the same ingress
and deterministic Core identities. Cassette replay changes only the explicit
model-provenance adapter prefix, not the domain trace.
"""

import itertools
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

import pytest

import ppma.bootstrap as bootstrap
import ppma.bootstrap.wiring as wiring
from ppma.bootstrap import build
from tests.api import system_helpers as v0

AT = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)


def _ids() -> Any:
    serial = itertools.count(100)
    return lambda: f"01K{next(serial):023d}"


def _canonical(value: Any) -> Any:
    """Replayed model provenance is intentionally marked; everything else must match."""
    if isinstance(value, dict):
        return {key: _canonical(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_canonical(item) for item in value]
    if isinstance(value, str):
        return value.replace("record:fake", "cassette:fake").replace("replay:fake", "cassette:fake")
    return value


def _no_engine(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("replay constructed a live provider or launched a CLI")


async def _decisions_after(app: Any, previous: int) -> dict[str, Any] | None:
    decisions = await v0.records(app, "decisions/")
    return decisions if len(decisions) > previous else None


@pytest.mark.anyio
@pytest.mark.parametrize("policy", ["s1", "s2"])
@pytest.mark.parametrize("multi_app", [False, True])
async def test_full_api_take_replays_without_engine_and_with_same_domain_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: str, multi_app: bool
) -> None:
    """Fresh SQLite apps replay real API, Core and multi-app ingress without model calls."""
    fixed_wire = bootstrap._wire

    def wired(*args: Any, **kwargs: Any) -> Any:
        kwargs.setdefault("clock", lambda: AT)
        return fixed_wire(*args, **kwargs)

    monkeypatch.setattr(bootstrap, "_wire", wired)
    monkeypatch.setattr(bootstrap, "_utcnow", lambda: AT)
    cassette = tmp_path / "take.json"
    events = [v0.event("notes.page_saved", payload={"title": "Dentist on Friday"}, occurred_at=AT)]
    if multi_app:
        events.extend(
            [
                v0.event(
                    "diet.meal_logged",
                    app="diet",
                    payload={"meal": "lunch", "kcal": 620},
                    occurred_at=AT,
                ),
                v0.event(
                    "mail.message_sent",
                    app="mail",
                    payload={"subject": "Tennis on Saturday"},
                    occurred_at=AT,
                ),
            ]
        )
    config: dict[str, Any] = {
        "replay_policy": policy,
        "replay_engine_version": "fixture-revision-1" if policy == "s1" else None,
    }

    async def exercise(app: Any) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
        async with app.router.lifespan_context(app):
            for name in ("notes", "diet", "mail") if multi_app else ("notes",):
                await v0.register(app, v0.manifest(name))
            assert await app.state.runtime.settle(10.0), "registration work did not settle"
            decisions = await v0.records(app, "decisions/")
            for event in events:
                before = len(decisions)
                await v0.post(app, event)
                decisions = await v0.wait_for(partial(_decisions_after, app, before))
                assert len(decisions) > before
                assert await app.state.runtime.settle(10.0), "event work did not settle"
            assert await app.state.runtime.settle(10.0), "final work did not settle"
            ledger = [entry.model_dump(mode="json") for entry in await v0.ledger_messages(app)]
            state = await v0.records(app, "surface/entries/")
            tally: dict[str, Any] = app.state.local.inference.__self__.snapshot()
            return ledger, state, tally

    monkeypatch.setattr(bootstrap, "new_ulid", _ids())
    recorded = await exercise(
        build(
            "default",
            data_dir=tmp_path / "record",
            agent="fake",
            inference="record",
            cassette=cassette,
            **config,
        )
    )
    assert recorded[0]
    assert recorded[2]["live"]["asks"] > 0, "the recording must contain a real ask"
    assert cassette.is_file()

    monkeypatch.setattr(bootstrap, "new_ulid", _ids())
    for name in ("FakeAgent", "OpenAIAgent", "ClaudeCodeAgent", "CliAgent", "check_agent_sandbox"):
        monkeypatch.setattr(wiring, name, _no_engine)

    replayed = await exercise(
        build(
            "default",
            data_dir=tmp_path / "replay",
            agent="fake" if policy == "s1" else "openai",
            inference="replay",
            cassette=cassette,
            **config,
        )
    )
    assert replayed[2]["live"]["asks"] == 0, "no replay may use a live agent"
    assert replayed[2]["hits"]["asks"] > 0, "this must exercise actual cassette hits"
    assert not any(m["type"] == "ppma.trigger_failed" for m in replayed[0])
    assert _canonical(replayed[0]) == _canonical(recorded[0])
    assert _canonical(replayed[1]) == _canonical(recorded[1])
