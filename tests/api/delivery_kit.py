"""Delivery records and a withholding target for the owner-route tests (#2229).

The client tests and the ``ppma`` command tests both need the same three things: a delivery
record the service would have committed, a target that published a draft and can activate it,
and an app serving the owner routes on a loopback port. None of it touches a network.
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from ppma.api.app import create_app
from ppma.api.auth import Authenticator, DevTokenAuth
from ppma.api.local import LOCAL_SPACE, LocalState
from ppma.common.delivery import (
    DeliveryReceipt,
    DeliveryRequest,
    PromotionReceipt,
    PromotionRequest,
)
from ppma.core.commit import MissionCommitted
from ppma.core.delivery import DeliveryRecord, DeliveryState, PromotionState, delivery_key
from ppma.core.mission_control.plan import MissionCommit
from ppma.runtime.outbound import OutboundDelivery
from ppma.storage.adapters.memory import InMemoryFileStore, InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from tests.api import helpers
from tests.runtime import helpers as runtime_helpers

NOW = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
DISPATCH = "01K8Z3Q4R5S6T7V8W9X0Y1Z2A3"
URL = "https://github.com/owner/repo/pull/7"
HEAD = "b" * 40


class Committer:
    """The Core's commit seam, as the delivery service needs it: it writes what the plan holds."""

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
                actor=actor, trigger=trigger, decision_id=decision_id, basis=tuple(basis), at=NOW
            ),
        )
        return MissionCommitted(version=1, boundary=None, records=())


class DraftTarget:
    """A target that published a draft and can activate it; no network."""

    name = "github"

    def __init__(self, *, refusal: str | None = None) -> None:
        self.refusal = refusal
        self.promotions: list[PromotionRequest] = []

    def repository(self, target: str) -> str | None:
        return "owner/repo"

    async def deliver(self, request: DeliveryRequest) -> DeliveryReceipt:
        raise AssertionError("these tests seed their records; nothing is delivered")

    async def promote(self, request: PromotionRequest) -> PromotionReceipt:
        self.promotions.append(request)
        if self.refusal is not None:
            return PromotionReceipt(ok=False, message=self.refusal, retryable=True)
        return PromotionReceipt(ok=True, url=URL)


def delivered(delivery: str, *, promotion: PromotionState, minute: int = 0) -> DeliveryRecord:
    """One committed delivery record, in the shape the service commits."""
    withheld = promotion is not PromotionState.NONE
    return DeliveryRecord(
        delivery_id=delivery,
        space=LOCAL_SPACE,
        dispatch_id=DISPATCH,
        target="github://owner/repo",
        branch="ppma/mission/01K8Z3Q4R5S6T7V8W9X0Y1Z2A3",
        base="a" * 40,
        title="Fix the lock",
        state=DeliveryState.SUCCEEDED,
        url=URL,
        commit=HEAD,
        created_at=NOW,
        updated_at=NOW.replace(minute=minute),
        promotion=promotion,
        promotion_kind="draft" if withheld else None,
        promotion_head=HEAD if withheld else None,
        promotion_at=NOW if promotion is PromotionState.PROMOTED else None,
        promotion_error="the target said no" if promotion is PromotionState.FAILED else None,
    )


async def seed(state: InMemoryStateStore, *records: DeliveryRecord) -> None:
    """Commit ``records`` into the owner's space, as the delivery service would have."""
    await state.commit(
        LOCAL_SPACE,
        [
            StateChange(delivery_key(record.delivery_id), record.model_dump(mode="json"))
            for record in records
        ],
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW),
    )


@contextmanager
def serving(
    root: Path,
    *,
    auth: Authenticator | None = None,
    target: DraftTarget | None = None,
    wire: bool = True,
) -> Iterator[tuple[str, InMemoryStateStore, DraftTarget]]:
    """The app with ``/_local`` mounted on a loopback port; its base URL and stores."""
    built = runtime_helpers.build_runtime(root)
    target = target if target is not None else DraftTarget()
    if wire:
        built.runtime.outbound = OutboundDelivery(
            built.state,
            InMemoryFileStore(),
            Committer(built.state),
            {"github": target},
            clock=lambda: NOW,
        )
    local = LocalState(tap=cast(Any, None), activity=cast(Any, None))
    app = create_app(
        built.runtime, built.views, built.core, auth=auth or DevTokenAuth(), local=local
    )
    with helpers.served(app) as base:
        yield base, built.state, target
