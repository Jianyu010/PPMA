"""The owner-authenticated local delivery routes (#1826, ADR-0049)."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from ppma.api.app import create_app
from ppma.api.auth import DevTokenAuth
from ppma.api.local import LOCAL_SPACE, LocalState
from ppma.common.delivery import (
    DeliveryReceipt,
    DeliveryRequest,
    PromotionPolicy,
    PromotionReceipt,
    PromotionRequest,
    Withheld,
)
from ppma.core import records
from ppma.core.commit import MissionCommitted
from ppma.core.mission_control.plan import MissionCommit
from ppma.runtime.outbound import OutboundDelivery
from ppma.runtime.service import Runtime
from ppma.storage.adapters.memory import InMemoryFileStore, InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from tests.api import helpers
from tests.runtime import helpers as runtime_helpers

_NOW = datetime(2026, 10, 28, 9, 0, tzinfo=UTC)
_DISPATCH = "01K8Z3Q4R5S6T7V8W9X0Y1Z2A3"
_BASE = "a" * 40


class _Committer:
    """A commit seam that writes the plan's extra records to the test store."""

    def __init__(self, state: InMemoryStateStore) -> None:
        self.state = state

    async def commit_mission(
        self,
        space: str,
        plan: MissionCommit,
        *,
        trigger: str,
        actor: str = "epistemic.commit",
        basis: Sequence[str] = (),
        decision_id: str | None = None,
        expected_version: int | None = None,
    ) -> MissionCommitted:
        await self.state.commit(
            space,
            [
                StateChange(write.key, dict(write.value) if write.value is not None else None)
                for write in plan.extra
            ],
            CommitProvenance(
                actor=actor, trigger=trigger, decision_id=decision_id, basis=tuple(basis), at=_NOW
            ),
        )
        return MissionCommitted(version=1, boundary=None, records=())


class _Target:
    """A fake GitHub target; the routes never need a network."""

    name = "github"

    def __init__(self, *, withheld: Withheld | None = None) -> None:
        self.requests: list[DeliveryRequest] = []
        self.withheld = withheld
        self.promotions: list[PromotionRequest] = []

    def repository(self, target: str) -> str | None:
        return "owner/repo"

    async def deliver(self, request: DeliveryRequest) -> DeliveryReceipt:
        self.requests.append(request)
        return DeliveryReceipt(
            ok=True, url="https://github.com/owner/repo/pull/7", withheld=self.withheld
        )

    async def promote(self, request: PromotionRequest) -> PromotionReceipt:
        self.promotions.append(request)
        return PromotionReceipt(ok=True, url=request.url)


@dataclass
class _App:
    app: Any
    runtime: Runtime
    state: InMemoryStateStore


def _app(tmp_path: Path) -> _App:
    """The API with ``/_local`` mounted, as the bootstrap mounts it behind the owner guard."""
    built = runtime_helpers.build_runtime(tmp_path)
    local = LocalState(tap=cast(Any, None), activity=cast(Any, None))
    app = create_app(built.runtime, built.views, built.core, auth=DevTokenAuth(), local=local)
    return _App(app=app, runtime=built.runtime, state=built.state)


async def _completed_dispatch(state: InMemoryStateStore, files: InMemoryFileStore) -> None:
    patch = await files.put(
        LOCAL_SPACE, b"diff --git a/lock.py b/lock.py\n", mime_type="text/x-diff"
    )
    base = await files.put(LOCAL_SPACE, f"{_BASE}\n".encode(), mime_type="text/plain")
    await state.commit(
        LOCAL_SPACE,
        [
            StateChange(
                records.dispatch_key(_DISPATCH),
                {
                    "status": "completed",
                    "work": "code://github/owner/repo/issues/7",
                    "artifacts": [
                        {"name": "mission.patch", "file_id": patch.file_id},
                        {"name": "mission-base.txt", "file_id": base.file_id},
                    ],
                },
            )
        ],
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=_NOW),
    )


async def _post(app: Any, body: dict[str, Any]) -> Any:
    return await helpers.request(
        app,
        "POST",
        "/_local/deliveries",
        headers={**helpers.AUTH, **helpers.JSON_HEADERS},
        body=helpers.json_body(body),
    )


def _wire(
    built: _App,
    *,
    target: _Target | None = None,
    promotions: dict[str, PromotionPolicy] | None = None,
) -> tuple[InMemoryFileStore, _Target]:
    """Attach an outbound service over a fresh file store and a fake target, as bootstrap does."""
    files = InMemoryFileStore()
    target = target if target is not None else _Target()
    built.runtime.outbound = OutboundDelivery(
        built.state,
        files,
        _Committer(built.state),
        {"github": target},
        promotions=promotions,
        clock=lambda: _NOW,
    )
    return files, target


@pytest.mark.anyio
async def test_the_owner_confirms_a_delivery_and_reads_it_back(tmp_path: Path) -> None:
    built = _app(tmp_path)
    files, target = _wire(built)
    await _completed_dispatch(built.state, files)

    response = await _post(
        built.app,
        {
            "dispatch_id": _DISPATCH,
            "target": "github://owner/repo",
            "title": "Fix the lock",
            "body": "Why it happens",
        },
    )
    assert response.status == 200, response.body
    record = response.json()
    assert record["state"] == "succeeded"
    assert record["dispatch_id"] == _DISPATCH
    assert record["space"] == LOCAL_SPACE
    assert len(target.requests) == 1

    listed = await helpers.request(built.app, "GET", "/_local/deliveries", headers=helpers.AUTH)
    assert listed.status == 200
    assert [item["delivery_id"] for item in listed.json()] == [record["delivery_id"]]


@pytest.mark.anyio
async def test_a_refused_delivery_is_a_conflict_with_its_reason(tmp_path: Path) -> None:
    built = _app(tmp_path)
    _wire(built)
    response = await _post(
        built.app, {"dispatch_id": _DISPATCH, "target": "gitlab://owner/repo", "title": "Fix"}
    )
    assert response.status == 409
    assert "unsupported delivery target" in response.json()["detail"]


@pytest.mark.anyio
async def test_the_routes_do_nothing_when_delivery_is_not_wired(tmp_path: Path) -> None:
    built = _app(tmp_path)
    assert built.runtime.outbound is None
    response = await _post(
        built.app, {"dispatch_id": _DISPATCH, "target": "github://owner/repo", "title": "Fix"}
    )
    assert response.status == 503
    listed = await helpers.request(built.app, "GET", "/_local/deliveries", headers=helpers.AUTH)
    assert listed.status == 200
    assert listed.json() == []


_DRAFT = Withheld(kind="draft", url="https://github.com/owner/repo/pull/7")


async def _promote(app: Any, delivery: str) -> Any:
    return await helpers.request(
        app, "POST", f"/_local/deliveries/{delivery}/promote", headers=helpers.AUTH
    )


@pytest.mark.anyio
async def test_the_owner_promotes_a_pending_delivery_once(tmp_path: Path) -> None:
    built = _app(tmp_path)
    files, target = _wire(built, target=_Target(withheld=_DRAFT))
    await _completed_dispatch(built.state, files)
    response = await _post(
        built.app, {"dispatch_id": _DISPATCH, "target": "github://owner/repo", "title": "Fix"}
    )
    record = response.json()
    assert record["state"] == "succeeded"
    assert record["promotion"] == "pending"
    assert record["promotion_kind"] == "draft"
    assert target.promotions == []

    promoted = await _promote(built.app, record["delivery_id"])
    assert promoted.status == 200, promoted.body
    assert promoted.json()["promotion"] == "promoted"
    assert promoted.json()["promotion_url"] == record["url"]
    assert len(target.promotions) == 1

    again = await _promote(built.app, record["delivery_id"])
    assert again.status == 200
    assert again.json()["promotion"] == "promoted"
    assert len(target.promotions) == 1, "promotion is idempotent per delivery"


@pytest.mark.anyio
async def test_a_never_policy_delivery_is_not_promotable(tmp_path: Path) -> None:
    built = _app(tmp_path)
    files, target = _wire(
        built, target=_Target(withheld=_DRAFT), promotions={"github": PromotionPolicy.NEVER}
    )
    await _completed_dispatch(built.state, files)
    response = await _post(
        built.app, {"dispatch_id": _DISPATCH, "target": "github://owner/repo", "title": "Fix"}
    )
    record = response.json()
    assert record["promotion"] == "skipped"

    refused = await _promote(built.app, record["delivery_id"])
    assert refused.status == 409
    assert "never promote" in refused.json()["detail"]
    assert target.promotions == []


@pytest.mark.anyio
async def test_a_delivery_that_published_active_has_nothing_to_promote(tmp_path: Path) -> None:
    built = _app(tmp_path)
    files, _ = _wire(built)
    await _completed_dispatch(built.state, files)
    response = await _post(
        built.app, {"dispatch_id": _DISPATCH, "target": "github://owner/repo", "title": "Fix"}
    )
    record = response.json()
    assert record["promotion"] == "none"
    refused = await _promote(built.app, record["delivery_id"])
    assert refused.status == 409
    assert "nothing withheld" in refused.json()["detail"]


@pytest.mark.anyio
async def test_promoting_an_unknown_delivery_or_without_wiring_is_refused(tmp_path: Path) -> None:
    built = _app(tmp_path)
    assert built.runtime.outbound is None
    assert (await _promote(built.app, "0" * 26)).status == 503

    _wire(built)
    refused = await _promote(built.app, "0" * 26)
    assert refused.status == 409
    assert "no delivery" in refused.json()["detail"]
