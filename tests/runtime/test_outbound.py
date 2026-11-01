"""Outbound delivery: owner-confirmed, recorded, idempotent (#1826, ADR-0049)."""

import asyncio
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from ppma.common.delivery import (
    DeliveryReceipt,
    DeliveryRequest,
    DeliveryTarget,
    PromotionPolicy,
    PromotionReceipt,
    PromotionRequest,
    Withheld,
)
from ppma.core import records
from ppma.core.artifacts import MissionArtifacts
from ppma.core.commit import MissionCommitted
from ppma.core.delivery import (
    MAX_COMMIT_CHARS,
    MAX_PROMOTION_HEAD_CHARS,
    MAX_URL_CHARS,
    DeliveryRecord,
    DeliveryState,
    PromotionState,
    delivery_id,
    delivery_key,
)
from ppma.core.mission_control.plan import MissionCommit
from ppma.runtime.outbound import OutboundDelivery, delivery_branch
from ppma.storage.adapters.memory import InMemoryFileStore, InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange

_NOW = datetime(2026, 10, 28, 9, 0, tzinfo=UTC)
_SPACE = "me"
_DISPATCH = "01K8Z3Q4R5S6T7V8W9X0Y1Z2A3"
_WORK = "code://github/owner/repo/issues/7"
_TARGET = "github://owner/repo"
_BASE = "a" * 40
_PATCH = b"diff --git a/lock.py b/lock.py\n+fixed\n"


class _Committer:
    """The Core's mission commit seam, writing straight to the in-memory store."""

    def __init__(self, state: InMemoryStateStore) -> None:
        self.state = state
        self.plans: list[tuple[str, MissionCommit]] = []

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
        provenance = CommitProvenance(
            actor=actor, trigger=trigger, decision_id=decision_id, basis=tuple(basis), at=_NOW
        )
        await self.state.commit(
            space,
            [
                StateChange(write.key, dict(write.value) if write.value is not None else None)
                for write in plan.extra
            ],
            provenance,
        )
        self.plans.append((trigger, plan))
        return MissionCommitted(version=1, boundary=None, records=())


class _Target:
    """A repository-bound fake target that records the requests it received."""

    name = "github"

    def __init__(
        self, repository: str | None = "owner/repo", *, withheld: Withheld | None = None
    ) -> None:
        self._repository = repository
        self.requests: list[DeliveryRequest] = []
        self.receipt = DeliveryReceipt(
            ok=True, url="https://github.com/owner/repo/pull/7", commit="b" * 40
        )
        self.withheld = withheld
        self.error: Exception | None = None
        self.promotions: list[PromotionRequest] = []
        self.promotion = PromotionReceipt(ok=True, url="https://github.com/owner/repo/pull/7")
        self.promotion_error: Exception | None = None

    def repository(self, target: str) -> str | None:
        return self._repository

    async def deliver(self, request: DeliveryRequest) -> DeliveryReceipt:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        if self.withheld is None:
            return self.receipt
        return replace(self.receipt, withheld=self.withheld)

    async def promote(self, request: PromotionRequest) -> PromotionReceipt:
        self.promotions.append(request)
        if self.promotion_error is not None:
            raise self.promotion_error
        return self.promotion


class _GatedTarget(_Target):
    """A target whose activation waits, so two entry points can be interleaved."""

    def __init__(
        self, repository: str | None = "owner/repo", *, withheld: Withheld | None = None
    ) -> None:
        super().__init__(repository, withheld=withheld)
        self.gated = False
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def promote(self, request: PromotionRequest) -> PromotionReceipt:
        if not self.gated:
            return await super().promote(request)
        self.entered.set()
        await self.release.wait()
        return await super().promote(request)


class _PlainTarget:
    """A target that publishes only active artifacts and cannot activate anything."""

    name = "github"

    def repository(self, target: str) -> str | None:
        return "owner/repo"

    async def deliver(self, request: DeliveryRequest) -> DeliveryReceipt:
        return DeliveryReceipt(
            ok=True,
            url="https://example.invalid/7",
            withheld=Withheld(kind="draft"),
        )


class _MailTarget(_Target):
    """A target bound to no repository, so one dispatch can reach several of its paths."""

    name = "mail"

    def __init__(self) -> None:
        super().__init__(repository=None)

    def repository(self, target: str) -> str | None:
        return None


class _Wired:
    """A service over fresh stores, one dispatch record, and one fake target."""

    def __init__(
        self,
        *,
        status: str = "completed",
        work: str | None = _WORK,
        patch: bytes | None = _PATCH,
        base: str = _BASE,
        target: _Target | None = None,
        promotions: dict[str, PromotionPolicy] | None = None,
        delivery_target: DeliveryTarget | None = None,
        adapters: dict[str, DeliveryTarget] | None = None,
    ) -> None:
        self.state = InMemoryStateStore()
        self.files = InMemoryFileStore()
        self.committer = _Committer(self.state)
        self.target = target if target is not None else _Target()
        self.service = OutboundDelivery(
            self.state,
            self.files,
            self.committer,
            {
                "github": delivery_target if delivery_target is not None else self.target,
                **(adapters or {}),
            },
            promotions=promotions,
            clock=lambda: _NOW,
        )
        self.status = status
        self.work = work
        self.patch = patch
        self.base = base

    async def add_dispatch(self) -> None:
        artifacts = []
        if self.patch is not None:
            ref = await self.files.put(_SPACE, self.patch, mime_type="text/x-diff")
            artifacts.append({"name": "mission.patch", "file_id": ref.file_id})
        if self.base:
            ref = await self.files.put(_SPACE, f"{self.base}\n".encode(), mime_type="text/plain")
            artifacts.append({"name": "mission-base.txt", "file_id": ref.file_id})
        await self.state.commit(
            _SPACE,
            [
                StateChange(
                    records.dispatch_key(_DISPATCH),
                    {"status": self.status, "work": self.work, "artifacts": artifacts},
                )
            ],
            CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=_NOW),
        )

    async def request(
        self, *, target: str = _TARGET, title: str = "Fix the lock", body: str = "why"
    ) -> DeliveryRecord:
        await self.add_dispatch()
        return await self.service.request(_SPACE, _DISPATCH, target, title=title, body=body)


async def _stored(state: InMemoryStateStore, delivery: str) -> DeliveryRecord:
    record = await state.get(_SPACE, delivery_key(delivery))
    assert record is not None
    return DeliveryRecord.model_validate(record.value)


@pytest.mark.anyio
async def test_a_confirmed_delivery_carries_the_collected_patch_and_records_success() -> None:
    wired = _Wired()
    record = await wired.request()

    assert record.state is DeliveryState.SUCCEEDED
    assert record.url == "https://github.com/owner/repo/pull/7"
    assert record.commit == "b" * 40
    assert record.attempts == 1
    assert record.repository == "owner/repo"
    assert record.base == _BASE
    assert record.branch == delivery_branch(_DISPATCH)
    assert [prefix for prefix, _ in wired.committer.plans] == [
        "delivery.request",
        "delivery.result",
    ]

    sent = wired.target.requests[0]
    assert sent.patch == _PATCH
    assert sent.base == _BASE
    assert sent.title == "Fix the lock"
    assert sent.created_at == _NOW

    assert (await _stored(wired.state, record.delivery_id)).state is DeliveryState.SUCCEEDED
    assert [item.delivery_id for item in await wired.service.list(_SPACE)] == [record.delivery_id]


@pytest.mark.anyio
async def test_repeating_a_confirmed_delivery_returns_its_success() -> None:
    wired = _Wired()
    first = await wired.request()
    second = await wired.request()

    assert second == first
    assert len(wired.target.requests) == 1, "the same dispatch and target deliver once"


@pytest.mark.anyio
async def test_a_retryable_refusal_is_recorded_and_a_retry_can_succeed() -> None:
    wired = _Wired()
    wired.target.receipt = DeliveryReceipt(ok=False, message="GitHub was busy", retryable=True)
    failed = await wired.request()
    assert failed.state is DeliveryState.FAILED
    assert failed.retryable is True
    assert failed.error == "GitHub was busy"

    wired.target.receipt = DeliveryReceipt(
        ok=True, url="https://github.com/owner/repo/pull/7", commit="b" * 40
    )
    retried = await wired.request(title="Fix the lock")
    assert retried.state is DeliveryState.SUCCEEDED
    assert retried.attempts == 2
    assert retried.created_at == failed.created_at, "a retry keeps the first request's time"
    assert len(wired.target.requests) == 2


@pytest.mark.anyio
async def test_a_retry_reuses_the_first_attempts_title_and_body() -> None:
    """The commit message must not change between attempts, or the push stops being a no-op."""
    wired = _Wired()
    wired.target.receipt = DeliveryReceipt(ok=False, message="GitHub was busy", retryable=True)
    first = await wired.request(title="Fix the lock", body="First reason")
    wired.target.receipt = DeliveryReceipt(
        ok=True, url="https://github.com/owner/repo/pull/7", commit="b" * 40
    )
    retried = await wired.request(title="A different title", body="A different reason")

    assert retried.state is DeliveryState.SUCCEEDED
    assert retried.title == first.title == "Fix the lock"
    assert retried.body == first.body == "First reason"
    assert wired.target.requests[1].title == "Fix the lock"
    assert wired.target.requests[1].body == "First reason"


@pytest.mark.anyio
async def test_a_target_that_raises_is_recorded_as_retryable() -> None:
    wired = _Wired()
    wired.target.error = RuntimeError("network down")
    record = await wired.request()
    assert record.state is DeliveryState.FAILED
    assert record.retryable is True
    assert "RuntimeError: network down" in (record.error or "")


@pytest.mark.anyio
async def test_success_without_a_url_is_a_failure() -> None:
    wired = _Wired()
    wired.target.receipt = DeliveryReceipt(ok=True, commit="b" * 40)
    record = await wired.request()
    assert record.state is DeliveryState.FAILED
    assert record.retryable is False
    assert "without a URL" in (record.error or "")


@pytest.mark.anyio
async def test_a_repository_mismatch_is_refused_before_any_external_write() -> None:
    wired = _Wired(target=_Target(repository="other/repo"))
    with pytest.raises(ValueError, match="dispatch worked in"):
        await wired.request()
    assert wired.target.requests == []
    assert await wired.state.get(_SPACE, delivery_key(delivery_id(_DISPATCH, _TARGET))) is None


@pytest.mark.anyio
async def test_a_repo_bound_target_refuses_a_dispatch_that_named_no_repository() -> None:
    wired = _Wired(work="note://local/item")
    with pytest.raises(ValueError, match="did not work in one"):
        await wired.request()
    assert wired.target.requests == []


@pytest.mark.anyio
async def test_a_target_that_is_not_repo_bound_accepts_any_completed_work() -> None:
    wired = _Wired(work="note://local/item", target=_Target(repository=None))
    record = await wired.request()
    assert record.state is DeliveryState.SUCCEEDED
    assert record.repository is None


@pytest.mark.anyio
async def test_an_incomplete_dispatch_is_refused() -> None:
    wired = _Wired(status="running")
    with pytest.raises(ValueError, match="is not completed"):
        await wired.request()
    assert wired.target.requests == []


@pytest.mark.anyio
async def test_a_mission_without_a_patch_is_refused() -> None:
    wired = _Wired(patch=None)
    with pytest.raises(ValueError, match=r"no mission\.patch artifact"):
        await wired.request()
    assert wired.target.requests == []


@pytest.mark.anyio
async def test_an_unusable_base_is_refused() -> None:
    wired = _Wired(base="not-a-commit")
    with pytest.raises(ValueError, match="no usable base revision"):
        await wired.request()
    assert wired.target.requests == []


@pytest.mark.anyio
async def test_an_unknown_target_scheme_is_refused() -> None:
    wired = _Wired()
    with pytest.raises(ValueError, match="unsupported delivery target"):
        await wired.request(target="gitlab://owner/repo")


@pytest.mark.anyio
async def test_a_title_is_required() -> None:
    wired = _Wired()
    with pytest.raises(ValueError, match="needs a title"):
        await wired.request(title="   ")


def test_delivery_branch_is_stable_and_safe() -> None:
    assert delivery_branch(_DISPATCH) == f"ppma/mission/{_DISPATCH}"
    assert delivery_branch("a b/c?") == "ppma/mission/a-b-c"
    assert delivery_branch("") == "ppma/mission/workspace"


def test_the_port_is_structural() -> None:
    """The Runtime depends on the port, not on the GitHub adapter (AGENTS.md invariant 6)."""
    target: DeliveryTarget = _Target()
    assert target.name == "github"


@pytest.mark.anyio
async def test_preview_does_not_publish_and_binds_the_actual_patch() -> None:
    wired = _Wired()
    await wired.add_dispatch()
    preview = await wired.service.preview(_SPACE, _DISPATCH, _TARGET, title="Fix lock")
    assert preview["base"] == _BASE
    assert preview["patch_bytes"] == len(_PATCH)
    assert wired.target.requests == []
    assert wired.committer.plans == []
    with pytest.raises(ValueError, match="changed"):
        await wired.service.request(
            _SPACE,
            _DISPATCH,
            _TARGET,
            title="Fix lock",
            expected=("b" * 40, preview["patch_sha256"]),
        )
    assert wired.target.requests == []
    assert wired.committer.plans == []
    candidates = await wired.service.candidates(_SPACE)
    assert candidates[0]["dispatch_id"] == _DISPATCH
    assert candidates[0]["target"] == _TARGET


@pytest.mark.anyio
async def test_a_preview_names_the_record_the_confirmation_creates() -> None:
    """A mixed-case spelling previews the id and target `request` will commit (#2211 F9)."""
    wired = _Wired()
    await wired.add_dispatch()
    preview = await wired.service.preview(_SPACE, _DISPATCH, "GitHub://Owner/Repo", title="Fix")
    record = await wired.service.request(_SPACE, _DISPATCH, "GitHub://Owner/Repo", title="Fix")

    assert preview["delivery_id"] == record.delivery_id
    assert preview["target"] == record.target == "github://owner/repo"
    assert wired.committer.plans[0][0] == "delivery.request"


@pytest.mark.anyio
async def test_a_published_url_does_not_depend_on_retained_patch_bytes() -> None:
    wired = _Wired()
    first = await wired.request()
    wired.service._artifacts = MissionArtifacts(wired.state, None)
    preview = await wired.service.preview(_SPACE, _DISPATCH, _TARGET, title="Another title")
    assert preview["url"] == first.url
    assert preview["title"] == first.title
    assert (await wired.service.candidates(_SPACE))[0]["url"] == first.url
    assert len(wired.target.requests) == 1


@pytest.mark.anyio
async def test_feed_receipts_are_cached_and_publication_invalidates_the_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wired = _Wired()
    reads = 0
    original = wired.service.list

    async def counted(space: str) -> list[DeliveryRecord]:
        nonlocal reads
        reads += 1
        return await original(space)

    monkeypatch.setattr(wired.service, "list", counted)
    assert await wired.service.recent(_SPACE) == []
    assert await wired.service.recent(_SPACE) == []
    assert reads == 1
    first = await wired.request()
    # Publication may read receipts independently to adopt an aliased/base-qualified target.
    # Measure the Feed refresh separately, then verify subsequent reads reuse that refresh.
    before_refresh = reads
    assert (await wired.service.recent(_SPACE))[0].url == first.url
    assert reads == before_refresh + 1
    assert len(await wired.service.recent(_SPACE)) == 1
    assert reads == before_refresh + 1


# --- Promotion of a withheld publication (#2211) -------------------------------------------

_WITHHELD = Withheld(
    kind="draft", url="https://github.com/owner/repo/pull/7", expected_head="b" * 40
)


@pytest.mark.anyio
async def test_an_asked_promotion_is_recorded_pending_and_not_executed() -> None:
    """The default policy asks: the publication is recorded, activation waits for the owner."""
    target = _Target(withheld=_WITHHELD)
    wired = _Wired(target=target)
    record = await wired.request()

    assert record.state is DeliveryState.SUCCEEDED
    assert record.promotion is PromotionState.PENDING
    assert record.promotion_kind == "draft"
    assert record.promotion_head == "b" * 40
    assert target.promotions == []
    assert (await _stored(wired.state, record.delivery_id)).promotion is PromotionState.PENDING


@pytest.mark.anyio
async def test_auto_promotion_activates_the_published_head_once() -> None:
    target = _Target(withheld=_WITHHELD)
    wired = _Wired(target=target, promotions={"github": PromotionPolicy.AUTO})
    record = await wired.request()

    assert record.promotion is PromotionState.PROMOTED
    assert record.promotion_url == record.url
    assert record.promotion_at is not None
    assert len(target.promotions) == 1
    request = target.promotions[0]
    assert (request.delivery_id, request.kind, request.url) == (
        record.delivery_id,
        "draft",
        record.url,
    )
    assert request.expected_head == "b" * 40, "activation never moves past the published head"

    assert (await wired.service.promote(_SPACE, record.delivery_id)) == record
    assert len(target.promotions) == 1, "a promoted delivery is never promoted twice"


@pytest.mark.anyio
async def test_a_per_target_rule_decides_which_publication_activates_itself() -> None:
    """One target may activate on its own while the rest of its scheme keeps asking (#2227)."""
    mail = _MailTarget()
    mail.withheld = _WITHHELD
    wired = _Wired(adapters={"mail": mail}, promotions={"mail://owner/inbox": PromotionPolicy.AUTO})
    auto = await wired.request(target="mail://owner/inbox")
    asked = await wired.request(target="mail://owner/archive")

    assert auto.promotion is PromotionState.PROMOTED
    assert asked.promotion is PromotionState.PENDING, "a target its rule does not name asks"
    assert [request.delivery_id for request in mail.promotions] == [auto.delivery_id]


@pytest.mark.anyio
async def test_a_repository_rule_activates_a_delivery_that_names_a_base() -> None:
    """A base refines the revision, so the repository's own rule still decides it (#2227 F5)."""
    target = _Target(withheld=_WITHHELD)
    wired = _Wired(target=target, promotions={"github://owner/repo": PromotionPolicy.AUTO})
    record = await wired.request(target="github://owner/repo?base=release")

    assert record.promotion is PromotionState.PROMOTED
    assert len(target.promotions) == 1


@pytest.mark.anyio
async def test_never_records_skipped_and_refuses_promotion() -> None:
    target = _Target(withheld=_WITHHELD)
    wired = _Wired(target=target, promotions={"github": PromotionPolicy.NEVER})
    record = await wired.request()

    assert record.promotion is PromotionState.SKIPPED
    with pytest.raises(ValueError, match="set to never promote"):
        await wired.service.promote(_SPACE, record.delivery_id)
    assert target.promotions == []


@pytest.mark.anyio
async def test_the_owner_promotes_a_pending_delivery_once() -> None:
    target = _Target(withheld=_WITHHELD)
    wired = _Wired(target=target)
    record = await wired.request()

    promoted = await wired.service.promote(_SPACE, record.delivery_id)
    assert promoted.state is DeliveryState.SUCCEEDED
    assert promoted.promotion is PromotionState.PROMOTED
    assert len(target.promotions) == 1
    assert (await _stored(wired.state, record.delivery_id)).promotion is (PromotionState.PROMOTED)
    assert (await wired.service.promote(_SPACE, record.delivery_id)) == promoted
    assert len(target.promotions) == 1


@pytest.mark.anyio
async def test_a_failed_promotion_keeps_the_delivery_and_can_be_retried() -> None:
    target = _Target(withheld=_WITHHELD)
    target.promotion = PromotionReceipt(ok=False, message="GitHub refused", retryable=True)
    wired = _Wired(target=target)
    record = await wired.request()

    failed = await wired.service.promote(_SPACE, record.delivery_id)
    assert failed.state is DeliveryState.SUCCEEDED, "the artifact is published either way"
    assert failed.promotion is PromotionState.FAILED
    assert failed.promotion_error == "GitHub refused"

    target.promotion = PromotionReceipt(ok=True)
    retried = await wired.service.promote(_SPACE, record.delivery_id)
    assert retried.promotion is PromotionState.PROMOTED
    assert retried.promotion_error is None
    assert len(target.promotions) == 2


@pytest.mark.anyio
async def test_a_raising_target_is_a_recorded_promotion_failure() -> None:
    target = _Target(withheld=_WITHHELD)
    target.promotion_error = OSError("network down")
    wired = _Wired(target=target, promotions={"github": PromotionPolicy.AUTO})
    record = await wired.request()

    assert record.state is DeliveryState.SUCCEEDED
    assert record.promotion is PromotionState.FAILED
    assert "network down" in (record.promotion_error or "")


@pytest.mark.anyio
async def test_a_published_active_delivery_has_nothing_to_promote() -> None:
    wired = _Wired()
    record = await wired.request()
    assert record.promotion is PromotionState.NONE
    with pytest.raises(ValueError, match="nothing withheld"):
        await wired.service.promote(_SPACE, record.delivery_id)


@pytest.mark.anyio
async def test_an_unknown_delivery_cannot_be_promoted() -> None:
    wired = _Wired()
    with pytest.raises(ValueError, match="no delivery"):
        await wired.service.promote(_SPACE, delivery_id(_DISPATCH, _TARGET))


@pytest.mark.anyio
async def test_a_target_that_cannot_activate_is_refused() -> None:
    wired = _Wired(delivery_target=_PlainTarget())
    record = await wired.request()
    with pytest.raises(ValueError, match="cannot activate"):
        await wired.service.promote(_SPACE, record.delivery_id)


@pytest.mark.anyio
async def test_a_retried_request_finishes_an_auto_promotion_that_never_committed() -> None:
    target = _Target(withheld=_WITHHELD)
    wired = _Wired(target=target, promotions={"github": PromotionPolicy.AUTO})
    record = await wired.request()
    # A crash between the delivery commit and its activation leaves the record pending.
    pending = record.model_copy(update={"promotion": PromotionState.PENDING})
    await wired.state.commit(
        _SPACE,
        [StateChange(delivery_key(record.delivery_id), pending.model_dump(mode="json"))],
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=_NOW),
    )

    again = await wired.request()
    assert again.promotion is PromotionState.PROMOTED
    assert len(target.promotions) == 2


_BASE_TARGET = "github://owner/repo?base=release"


@pytest.mark.anyio
async def test_the_owner_route_and_a_repeated_confirmation_activate_once() -> None:
    """Both entry points serialize on one lock, however the target was spelled (#2211 F1)."""
    target = _GatedTarget(withheld=_WITHHELD)
    wired = _Wired(target=target, promotions={"github": PromotionPolicy.AUTO})
    record = await wired.request(target=_BASE_TARGET)
    # A crash between the delivery commit and its activation leaves the record pending.
    pending = record.model_copy(update={"promotion": PromotionState.PENDING, "promotion_at": None})
    await wired.state.commit(
        _SPACE,
        [StateChange(delivery_key(record.delivery_id), pending.model_dump(mode="json"))],
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=_NOW),
    )
    target.promotions.clear()
    target.gated = True

    clicked = asyncio.create_task(wired.service.promote(_SPACE, record.delivery_id))
    await target.entered.wait()
    # The owner's confirmation, spelled without the base query, adopts the same record.
    repeated = asyncio.create_task(wired.request())
    await asyncio.sleep(0)
    target.release.set()
    promoted, again = await asyncio.gather(clicked, repeated)

    assert len(target.promotions) == 1, "one withheld publication is activated once"
    assert promoted.promotion is PromotionState.PROMOTED
    assert again.promotion is PromotionState.PROMOTED


@pytest.mark.anyio
async def test_a_promotion_targets_the_withheld_url_not_the_receipt_url() -> None:
    """The withheld URL is carried through, so a target that names another location works."""
    target = _Target(withheld=_WITHHELD)
    target.receipt = DeliveryReceipt(
        ok=True, url="https://example.invalid/canonical/7", commit="b" * 40
    )
    target.withheld = Withheld(
        kind="draft", url="https://example.invalid/edit/7", expected_head="b" * 40
    )
    wired = _Wired(target=target)
    record = await wired.request()

    assert record.url == "https://example.invalid/canonical/7"
    assert record.promotion_url == "https://example.invalid/edit/7"

    promoted = await wired.service.promote(_SPACE, record.delivery_id)
    assert target.promotions[0].url == "https://example.invalid/edit/7"
    assert promoted.promotion_url == "https://example.invalid/edit/7"


@pytest.mark.anyio
async def test_a_revision_the_record_cannot_hold_falls_back_to_the_commit() -> None:
    """A target's own revision still commits a readable record (#2211 F3)."""
    target = _Target(withheld=Withheld(kind="draft", expected_head="release candidate 1"))
    wired = _Wired(target=target)
    record = await wired.request()

    assert record.promotion is PromotionState.PENDING
    assert record.promotion_head is None
    stored = await _stored(wired.state, record.delivery_id)
    assert stored.promotion is PromotionState.PENDING
    assert [item.delivery_id for item in await wired.service.list(_SPACE)] == [record.delivery_id]

    await wired.service.promote(_SPACE, record.delivery_id)
    assert target.promotions[0].expected_head == record.commit


@pytest.mark.anyio
async def test_a_withheld_publication_without_a_kind_is_not_promotable() -> None:
    target = _Target(withheld=Withheld(kind="   "))
    wired = _Wired(target=target)
    record = await wired.request()

    assert record.promotion is PromotionState.NONE
    assert record.promotion_kind is None
    with pytest.raises(ValueError, match="nothing withheld"):
        await wired.service.promote(_SPACE, record.delivery_id)


@pytest.mark.anyio
async def test_an_unusable_kind_records_no_part_of_a_promotion() -> None:
    """State, kind, head and URL agree: `none` names nothing (#2211 F10)."""
    target = _Target(withheld=Withheld(kind="   ", expected_head="c" * 40))
    wired = _Wired(target=target)
    record = await wired.request()

    assert record.state is DeliveryState.SUCCEEDED
    assert record.promotion is PromotionState.NONE
    assert record.promotion_head is None
    assert record.promotion_url is None


@pytest.mark.anyio
async def test_a_revision_longer_than_the_record_can_hold_falls_back_to_the_commit() -> None:
    """The whole revision is checked before it is bounded, never truncated (#2211 F4)."""
    target = _Target(
        withheld=Withheld(kind="draft", expected_head="v" + "1" * MAX_PROMOTION_HEAD_CHARS)
    )
    wired = _Wired(target=target)
    record = await wired.request()

    assert record.promotion_head is None
    await wired.service.promote(_SPACE, record.delivery_id)
    assert target.promotions[0].expected_head == record.commit


@pytest.mark.anyio
async def test_a_withholding_target_that_cannot_activate_is_recorded_not_raised() -> None:
    """A confirmed delivery that published answers with its record, never a refusal (#2211 F5)."""
    wired = _Wired(delivery_target=_PlainTarget(), promotions={"github": PromotionPolicy.AUTO})
    record = await wired.request()

    assert record.state is DeliveryState.SUCCEEDED
    assert record.promotion is PromotionState.FAILED
    assert "cannot activate" in (record.promotion_error or "")
    assert (await wired.request()).promotion is PromotionState.FAILED


@pytest.mark.anyio
async def test_a_url_the_record_cannot_hold_is_recorded_instead_of_raised() -> None:
    """An over-long URL never escapes as a refusal after the target published (#2211 F6)."""
    wired = _Wired()
    wired.target.receipt = DeliveryReceipt(
        ok=True, url="https://example.invalid/" + "x" * MAX_URL_CHARS, commit="b" * 40
    )
    record = await wired.request()

    assert record.state is DeliveryState.FAILED
    assert record.retryable is False
    assert str(MAX_URL_CHARS) in (record.error or "")


@pytest.mark.anyio
async def test_a_commit_the_record_cannot_hold_is_left_off_the_record() -> None:
    wired = _Wired()
    wired.target.receipt = DeliveryReceipt(
        ok=True, url="https://github.com/owner/repo/pull/7", commit="c" * (MAX_COMMIT_CHARS + 1)
    )
    record = await wired.request()

    assert record.state is DeliveryState.SUCCEEDED
    assert record.commit is None


@pytest.mark.anyio
async def test_a_policy_matches_the_target_scheme_whatever_its_case() -> None:
    """The owner's `github=auto` is not ignored for a target written `GitHub://` (#2211 F7)."""
    target = _Target(withheld=_WITHHELD)
    wired = _Wired(target=target, promotions={"github": PromotionPolicy.AUTO})
    record = await wired.request(target="GitHub://owner/repo")

    assert record.promotion is PromotionState.PROMOTED
    assert len(target.promotions) == 1


@pytest.mark.anyio
async def test_two_spellings_of_one_scheme_are_one_publication() -> None:
    """A mixed-case target and its lowercase spelling share one record and one lock (#2211 F8)."""
    wired = _Wired()
    first = await wired.request(target="GitHub://owner/repo")
    second = await wired.request(target="github://owner/repo")

    assert second.delivery_id == first.delivery_id
    assert second.target == first.target
    assert len(wired.target.requests) == 1, "one publication, however the scheme was written"


@pytest.mark.anyio
async def test_a_scheme_never_names_a_publication_but_a_path_keeps_its_case() -> None:
    """Every scheme folds; below it only GitHub folds, so a mail path stays two publications."""
    mail = _MailTarget()
    wired = _Wired(adapters={"mail": mail})
    first = await wired.request(target="Mail://Owner/Inbox")
    second = await wired.request(target="mail://Owner/Inbox")
    other = await wired.request(target="mail://owner/inbox")

    assert second.delivery_id == first.delivery_id
    assert second.target == "mail://Owner/Inbox", "a path keeps the case the owner wrote"
    assert len(mail.requests) == 2, "one call per publication, and two paths are two"
    assert other.delivery_id != first.delivery_id
