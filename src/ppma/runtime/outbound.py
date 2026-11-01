"""Deterministic outbound delivery of an accepted mission result (#1826, ADR-0049).

The Runtime already moves committed mission messages out and never decides domain truth; this
module does the same for a result the owner has confirmed: it validates that the dispatch
completed and produced a patch, reads that patch and its base from PPMA's artifact store,
delegates the external write to one :class:`~ppma.common.delivery.DeliveryTarget`, and commits
what happened.

Three properties are deliberate:

* The mission holds no credential. Delivery runs after the mission, in this process, from
  PPMA-held artifacts; the target's token never enters the workspace or the record.
* The owner confirms. A delivery starts only from an owner-authenticated request naming a
  completed dispatch; nothing here runs on a timer or from a model's proposal.
* The record is the idempotency key. The delivery id is derived from the dispatch and target,
  so a repeated request returns the succeeded record instead of opening a second pull request,
  and a crash between the external write and the state commit retries into the same branch.
* Activation is the owner's. A target may publish an artifact without activating it — a draft
  pull request starts no CI — by reporting it as withheld; this service records that and applies
  the owner's policy for the scheme, ``ask`` unless the owner named another. Activation is a
  separate committed fact, so a failed promotion never rewrites a succeeded delivery.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any, Protocol

from ppma.common.delivery import (
    DeliveryRequest,
    DeliveryTarget,
    PromotableDelivery,
    PromotionPolicy,
    PromotionReceipt,
    PromotionRequest,
    PromotionRules,
    Withheld,
    canonical_target,
)
from ppma.core import records
from ppma.core.artifacts import MissionArtifacts
from ppma.core.commit import MissionCommitted
from ppma.core.delivery import (
    DELIVERY_PREFIX,
    MAX_BODY_CHARS,
    MAX_COMMIT_CHARS,
    MAX_ERROR_CHARS,
    MAX_PROMOTION_HEAD_CHARS,
    MAX_PROMOTION_KIND_CHARS,
    MAX_TITLE_CHARS,
    MAX_URL_CHARS,
    DeliveryRecord,
    DeliveryState,
    PromotionState,
    delivery_key,
    parse_delivery_record,
)
from ppma.core.delivery import (
    delivery_id as make_delivery_id,
)
from ppma.core.mission_control.plan import MissionCommit, MissionWrite
from ppma.missions.checkout import MAX_PATCH_BYTES, repository_key, work_repository
from ppma.storage.ports.read import FileReader, StateReader
from ppma_contracts.dispatches import DispatchStatus

logger = logging.getLogger(__name__)

__all__ = ["MAX_PATCH_BYTES", "OutboundDelivery", "delivery_branch"]

BRANCH_PREFIX = "ppma/mission/"
"""The remote branch namespace PPMA owns for delivered missions."""
_BASE = re.compile(r"^[0-9a-f]{7,64}$")
_REVISION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._:-]*$")
_PATCH_NAME = "mission.patch"
_BASE_NAME = "mission-base.txt"


class DeliveryCommitter(Protocol):
    """The Core's one mission commit seam, as this service needs it (invariant 3)."""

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
        """Publish one authorized mutation all-or-nothing."""
        ...


class OutboundDelivery:
    """Owner-confirmed, recorded delivery of one completed dispatch's patch."""

    def __init__(
        self,
        state: StateReader,
        files: FileReader | None,
        committer: DeliveryCommitter,
        targets: Mapping[str, DeliveryTarget],
        *,
        promotions: Mapping[str, PromotionPolicy | str] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._state = state
        self._committer = committer
        self._targets = dict(targets)
        # Every selector the owner did not name asks; activation is outward-facing by default.
        self._promotions = PromotionRules.of(promotions or {})
        self._artifacts = MissionArtifacts(state, files)
        self._clock = clock
        self._locks: dict[str, asyncio.Lock] = {}
        self._receipt_epoch: dict[str, int] = {}
        self._recent: dict[str, tuple[float, int, tuple[DeliveryRecord, ...]]] = {}

    async def request(
        self,
        space: str,
        dispatch_id: str,
        target: str,
        *,
        title: str,
        body: str = "",
        expected: tuple[str, str] | None = None,
        update_of: str | None = None,
        command_id: str | None = None,
        decision_id: str | None = None,
    ) -> DeliveryRecord:
        """Deliver ``dispatch_id``'s patch to ``target``, or return its recorded delivery.

        ``ValueError`` names a refusal before any external write: an unknown target, a dispatch
        that did not complete, a repository mismatch, or a missing patch/base artifact.
        """
        # One spelling per publication: the scheme and a GitHub repository's case are the
        # adapter's business, not the record's (#2211 review F8).
        target = canonical_target(target)
        adapter = self._adapter(target)
        delivery = make_delivery_id(dispatch_id, target)
        async with self._lock(make_delivery_id(dispatch_id, _lock_target(target))):
            existing = await self._existing(space, dispatch_id, target)
            if existing is not None:
                delivery = existing.delivery_id
                target = existing.target  # retries preserve the originally recorded request
            if existing is not None and existing.state is DeliveryState.SUCCEEDED:
                if existing.update_of != update_of:
                    raise ValueError("this dispatch was already delivered to another publication")
                if (
                    existing.promotion is PromotionState.PENDING
                    and self._promotion_policy(existing.target) is PromotionPolicy.AUTO
                    and isinstance(adapter, PromotableDelivery)
                ):
                    # An auto promotion that never committed (a crash between the delivery and
                    # its activation) is finished by the next confirmed request.
                    return await self._promote(existing)
                return existing
            if existing is not None and existing.update_of != update_of:
                raise ValueError("a retry cannot change the publication being updated")
            title = title.strip()
            body = body.strip()
            if existing is None:
                if not title:
                    raise ValueError("a delivery needs a title")
                if len(title) > MAX_TITLE_CHARS:
                    raise ValueError(f"a delivery title is at most {MAX_TITLE_CHARS} characters")
                if len(body) > MAX_BODY_CHARS:
                    raise ValueError(f"a delivery body is at most {MAX_BODY_CHARS} characters")
            else:
                # A retry keeps what the owner first confirmed, because the commit message and
                # tree must stay identical for the push to be a no-op (#1826 review F6).
                if expected is not None and (title, body) != (existing.title, existing.body):
                    raise ValueError("the publication details changed; review a new confirmation")
                title, body = existing.title, existing.body
            repository = await self._dispatch_repository(space, dispatch_id, adapter, target)
            patch, base = await self._patch(space, dispatch_id)
            digest = hashlib.sha256(patch).hexdigest()
            if existing is not None and existing.patch_sha256 not in (None, digest):
                raise ValueError("the retained patch changed after publication was requested")
            prior = await self._update_source(space, update_of, repository, target, base)
            if existing is not None:
                base = existing.base
            if expected is not None and expected != (base, hashlib.sha256(patch).hexdigest()):
                raise ValueError("the mission result changed; review a new confirmation")
            now = self._clock()
            created_at = existing.created_at if existing is not None else now
            record = DeliveryRecord(
                delivery_id=delivery,
                space=space,
                dispatch_id=dispatch_id,
                target=target,
                repository=repository,
                branch=prior.branch if prior else delivery_branch(dispatch_id),
                base=base,
                title=title,
                body=body,
                state=DeliveryState.REQUESTED,
                attempts=(existing.attempts if existing is not None else 0) + 1,
                created_at=created_at,
                updated_at=now,
                update_of=update_of,
                expected_head=prior.commit if prior else None,
                update_url=prior.url if prior else None,
                patch_sha256=digest,
                requested_via=existing.requested_via
                if existing
                else ("feed_confirmation" if command_id and decision_id else "owner_api"),
                command_id=existing.command_id if existing else command_id,
                decision_id=existing.decision_id if existing else decision_id,
            )
            await self._commit(record, trigger="delivery.request")
            request = DeliveryRequest(
                delivery_id=delivery,
                space=space,
                dispatch_id=dispatch_id,
                target=target,
                repository=repository,
                base=base,
                branch=record.branch,
                title=title,
                body=body,
                patch=patch,
                created_at=created_at,
                update_url=record.update_url,
                expected_head=record.expected_head,
            )
            try:
                receipt = await adapter.deliver(request)
            except Exception as exc:  # a target must not leave a delivery unrecorded
                logger.warning("delivery %s raised", delivery, exc_info=exc)
                receipt_error = f"{type(exc).__name__}: {exc}"
                return await self._failed(record, receipt_error, retryable=True)
            if receipt.ok:
                url = _recorded_url(receipt.url)
                if url is None:
                    return await self._failed(record, _unusable_url(receipt.url), retryable=False)
                policy = self._promotion_policy(target)
                withheld = receipt.withheld
                # What the target reported is bounded to what the record can hold, so a target
                # with an unusual revision writes a record that still parses (#2211 review F3).
                kind = _recorded_kind(withheld)
                withheld_url = _recorded_url(withheld.url) if withheld is not None else None
                withheld_url = withheld_url or url
                promotion = _withheld_promotion(withheld if kind else None, policy)
                promotion_error = None
                if promotion is PromotionState.PENDING and not isinstance(
                    adapter, PromotableDelivery
                ):
                    # A target that withholds but cannot activate is a wiring fault, recorded
                    # rather than raised out of a delivery that already succeeded (#2211 F5).
                    promotion = PromotionState.FAILED
                    promotion_error = f"the {adapter.name} target cannot activate what it published"
                updated = record.model_copy(
                    update={
                        "state": DeliveryState.SUCCEEDED,
                        "url": url,
                        "commit": _recorded_commit(receipt.commit),
                        "error": None,
                        "retryable": False,
                        "updated_at": self._clock(),
                        "promotion": promotion,
                        "promotion_kind": kind,
                        "promotion_head": _recorded_head(withheld) if kind else None,
                        "promotion_url": withheld_url if kind else None,
                        "promotion_error": promotion_error,
                        "promotion_at": None,
                    }
                )
                await self._commit(updated, trigger="delivery.result")
                if updated.promotion is PromotionState.PENDING and policy is PromotionPolicy.AUTO:
                    # Activation runs after the delivery commit: a crash in between leaves a
                    # recorded pending promotion the owner route can finish, never an
                    # unrecorded external write.
                    return await self._promote(updated)
                return updated
            return await self._failed(
                record, receipt.message or "the target refused the delivery", receipt.retryable
            )

    async def promote(self, space: str, delivery_id: str) -> DeliveryRecord:
        """Activate one withheld publication the owner's policy left pending (#2211).

        ``ValueError`` names a refusal before any external write: an unknown delivery, one that
        has not succeeded, one that published nothing withheld, one the owner's policy keeps
        withheld, or a target that cannot activate what it published.
        """
        key = delivery_key(delivery_id)
        stored = await self._state.get(space, key)
        if stored is None:
            raise ValueError(f"no delivery {delivery_id!r} in this space")
        record = parse_delivery_record(key, stored.value)
        # The same lock a repeated confirmation takes, derived the same way from the record, so
        # an owner click and an auto-finish never call the target twice (#2211 review F1).
        async with self._lock(make_delivery_id(record.dispatch_id, _lock_target(record.target))):
            # Read again under the lock: a delivery or another promotion may have committed.
            stored = await self._state.get(space, key)
            if stored is None:
                raise ValueError(f"no delivery {delivery_id!r} in this space")
            return await self._promote(parse_delivery_record(key, stored.value))

    async def _promote(self, record: DeliveryRecord) -> DeliveryRecord:
        """Perform one promotion and commit its outcome; the delivery itself never changes."""
        if record.state is not DeliveryState.SUCCEEDED:
            raise ValueError("only a succeeded delivery can be promoted")
        if record.promotion is PromotionState.PROMOTED:
            return record
        if record.promotion is PromotionState.SKIPPED:
            raise ValueError("this delivery's target is set to never promote")
        if record.promotion_kind is None or not record.url:
            raise ValueError("this delivery published nothing withheld to promote")
        adapter = self._adapter(record.target)
        if not isinstance(adapter, PromotableDelivery):
            raise ValueError(f"the {adapter.name} target cannot activate what it published")
        request = PromotionRequest(
            delivery_id=record.delivery_id,
            space=record.space,
            dispatch_id=record.dispatch_id,
            target=record.target,
            kind=record.promotion_kind,
            url=record.promotion_url or record.url,
            expected_head=record.promotion_head or record.commit,
        )
        try:
            receipt = await adapter.promote(request)
        except Exception as exc:  # a target must not leave a promotion unrecorded
            logger.warning("promotion of %s raised", record.delivery_id, exc_info=exc)
            receipt = PromotionReceipt(
                ok=False, message=f"{type(exc).__name__}: {exc}", retryable=True
            )
        now = self._clock()
        if receipt.ok:
            updated = record.model_copy(
                update={
                    "promotion": PromotionState.PROMOTED,
                    "promotion_error": None,
                    "promotion_url": (
                        record.promotion_url or _recorded_url(receipt.url) or record.url
                    ),
                    "promotion_at": now,
                    "updated_at": now,
                }
            )
        else:
            updated = record.model_copy(
                update={
                    "promotion": PromotionState.FAILED,
                    "promotion_error": (receipt.message or "the target refused the promotion")[
                        :MAX_ERROR_CHARS
                    ],
                    "promotion_at": now,
                    "updated_at": now,
                }
            )
        await self._commit(updated, trigger="delivery.promotion")
        return updated

    async def preview(
        self,
        space: str,
        dispatch_id: str,
        target: str,
        *,
        title: str,
        body: str = "",
        update_of: str | None = None,
        receipt_snapshot: Sequence[DeliveryRecord] | None = None,
    ) -> dict[str, Any]:
        """Read the concrete publication without committing or invoking the target."""
        # A preview names the record `request` would create, so it reads the same one spelling
        # (#2211 review F9).
        target = canonical_target(target)
        adapter = self._adapter(target)
        existing = await self._existing(space, dispatch_id, target, receipts=receipt_snapshot)
        if existing is not None and existing.update_of != update_of:
            raise ValueError("this dispatch already names another publication")
        if existing is not None and existing.state is DeliveryState.SUCCEEDED:
            # A durable receipt remains authoritative even if the old patch is unavailable.
            return {
                "dispatch_id": dispatch_id,
                "target": existing.target,
                "repository": existing.repository,
                "title": existing.title,
                "body": existing.body,
                "base": existing.base,
                "url": existing.url,
                "patch_sha256": None,
                "patch_bytes": 0,
                "patch_url": None,
                "update_of": existing.update_of,
                "expected_head": existing.expected_head,
                "update_url": existing.update_url,
                "delivery_id": existing.delivery_id,
                "commit": existing.commit,
            }
        repository = await self._dispatch_repository(space, dispatch_id, adapter, target)
        patch, base = await self._patch(space, dispatch_id)
        prior = await self._update_source(space, update_of, repository, target, base)
        title, body = (existing.title, existing.body) if existing else (title.strip(), body.strip())
        if not title or len(title) > MAX_TITLE_CHARS or len(body) > MAX_BODY_CHARS:
            raise ValueError("a delivery needs a bounded, nonempty title and bounded body")
        if existing:
            base = existing.base
        rows = await self._artifacts.for_dispatch(space, dispatch_id)
        patch_url = next(
            r["download_url"] for r in rows if PurePosixPath(r["name"]).name == _PATCH_NAME
        )
        return {
            "dispatch_id": dispatch_id,
            "target": existing.target if existing else target,
            "repository": repository,
            "title": title,
            "body": body,
            "base": base,
            "patch_sha256": hashlib.sha256(patch).hexdigest(),
            "patch_bytes": len(patch),
            "patch_url": patch_url,
            "url": existing.url if existing and existing.state is DeliveryState.SUCCEEDED else None,
            "update_of": update_of,
            "expected_head": prior.commit if prior else None,
            "update_url": prior.url if prior else None,
            "delivery_id": existing.delivery_id
            if existing
            else make_delivery_id(dispatch_id, target),
            "commit": None,
        }

    async def _update_source(
        self, space: str, update_of: str | None, repository: str | None, target: str, base: str
    ) -> DeliveryRecord | None:
        """Only a recorded PPMA publication in this space/repository can be advanced."""
        if update_of is None:
            return None
        row = await self._state.get(space, delivery_key(update_of))
        if row is None:
            raise ValueError("the previous publication does not exist in this space")
        prior = parse_delivery_record(row.key, row.value)
        if (
            prior.state is not DeliveryState.SUCCEEDED
            or prior.space != space
            or not prior.commit
            or not prior.url
            or prior.repository != repository
            or not _matches_target(prior.target, target)
            or not prior.branch.startswith(BRANCH_PREFIX)
        ):
            raise ValueError("only a succeeded publication in the same repository can be updated")
        if base != prior.commit:
            raise ValueError(
                "repair must be based on the previous PR head; prepare that revision first"
            )
        return prior

    async def candidates(self, space: str) -> list[dict[str, Any]]:
        """Recent completed repository missions with a usable persisted patch and base."""
        rows = sorted(
            await self._state.list(space, prefix="dispatches/"),
            key=lambda row: row.updated_at,
            reverse=True,
        )
        found: list[dict[str, Any]] = []
        by_dispatch: dict[str, list[DeliveryRecord]] = {}
        for receipt in await self.list(space):
            by_dispatch.setdefault(receipt.dispatch_id, []).append(receipt)
        prepared = 0
        for row in rows[:100]:
            work = row.value.get("work")
            repo = work_repository(work if isinstance(work, str) else None)
            if row.value.get("status") != "completed" or not repo:
                continue
            dispatch = row.key.removeprefix("dispatches/")
            try:
                target = f"github://{repo}"
                receipts = by_dispatch.get(dispatch, [])
                existing = await self._existing(space, dispatch, target, receipts=receipts)
                if existing is None or existing.state is not DeliveryState.SUCCEEDED:
                    artifacts = await self._artifacts.for_dispatch(space, dispatch)
                    available = {PurePosixPath(a["name"]).name for a in artifacts if a["available"]}
                    if not {_PATCH_NAME, _BASE_NAME} <= available:
                        continue
                    if prepared >= 20:
                        continue
                    prepared += 1
                preview = await self.preview(
                    space,
                    dispatch,
                    target,
                    title=str(row.value.get("title") or "Mission result"),
                    update_of=existing.update_of if existing else None,
                    receipt_snapshot=receipts,
                )
            except ValueError:
                continue
            # Discovery is metadata, not a transcript of every historic PR body.
            preview.pop("body", None)
            # Discovery supplies query-free native-tool args; the preview/confirmation keeps
            # the adopted receipt's actual target and id, including any recorded base query.
            found.append(preview | {"target": target, "work": row.value.get("work")})
            if len(found) >= 20:
                break
        return found

    async def _existing(
        self,
        space: str,
        dispatch_id: str,
        target: str,
        *,
        receipts: Sequence[DeliveryRecord] | None = None,
    ) -> DeliveryRecord | None:
        key = delivery_key(make_delivery_id(dispatch_id, target))
        if receipts is None:
            stored = await self._state.get(space, key)
            if stored is not None:
                return parse_delivery_record(key, stored.value)
            receipts = await self.list(space)
        else:
            exact = next((r for r in receipts if delivery_key(r.delivery_id) == key), None)
            if exact is not None:
                return exact
        # Older owner API calls stored mixed-case GitHub URIs. Discovery lowercases the repo;
        # adopt its existing receipt instead of opening a duplicate PR under a new hash.
        matches = [
            r
            for r in receipts
            if r.dispatch_id == dispatch_id and _matches_target(r.target, target)
        ]
        if len(matches) > 1:
            raise ValueError("multiple previous publications match; inspect their exact targets")
        if (
            not matches
            and target.startswith("github://")
            and any(
                r.dispatch_id == dispatch_id
                and canonical_target(r.target).partition("?")[0]
                == canonical_target(target).partition("?")[0]
                for r in receipts
            )
        ):
            raise ValueError("this dispatch already has a publication with another base target")
        return matches[0] if matches else None

    async def list(self, space: str) -> list[DeliveryRecord]:
        """Every committed delivery in ``space``, newest first; unreadable rows are skipped."""
        found: list[DeliveryRecord] = []
        for stored in await self._state.list(space, prefix=DELIVERY_PREFIX):
            try:
                found.append(parse_delivery_record(stored.key, stored.value))
            except ValueError as exc:
                logger.warning("delivery record %s is unreadable: %s", stored.key, exc)
        found.sort(key=lambda record: (record.updated_at, record.delivery_id), reverse=True)
        return found

    async def recent(self, space: str) -> Sequence[DeliveryRecord]:
        """A bounded Feed cache, invalidated on publication; TTL covers outside edits."""
        epoch = self._receipt_epoch.get(space, 0)
        cached = self._recent.get(space)
        if cached is not None and cached[0] > time.monotonic() and cached[1] == epoch:
            return list(cached[2])
        records = (await self.list(space))[:20]
        # A publish may have committed while the snapshot was being read. Never cache that
        # older snapshot over the invalidation; the next Feed poll will read it afresh.
        if epoch == self._receipt_epoch.get(space, 0):
            self._recent[space] = (time.monotonic() + 30, epoch, tuple(records))
        return records

    async def committed(self, space: str, delivery_id: str) -> DeliveryRecord | None:
        """The record as stored now, deliberately bypassing the Feed's cache (#2232 review F5).

        A caller that acts on a delivery — offering it to the owner, deciding whether it still
        waits — cannot use ``recent()``, because a snapshot can be read before a promotion
        commits and still be held when the promotion is done and its lock released.
        """
        stored = await self._state.get(space, delivery_key(delivery_id))
        if stored is None:
            return None
        return parse_delivery_record(stored.key, stored.value)

    def activating(self, record: DeliveryRecord) -> bool:
        """Whether this process is activating ``record`` right now (#2232 review F3).

        Under ``auto`` the record is committed ``pending`` *before* the target is called, so for
        the length of that call a publication nobody is waiting on reads exactly like one that
        waits for the owner. The lock ``promote`` and the delivery itself both take is derived
        from the record, so a held lock means an activation is in flight here: the Feed should
        not hand it to the release timer as something that needs a person. A promotion that
        crashed or was refused leaves the record ``failed``, which still asks for the owner.
        """
        lock = self._locks.get(make_delivery_id(record.dispatch_id, _lock_target(record.target)))
        return lock is not None and lock.locked()

    def _adapter(self, target: str) -> DeliveryTarget:
        """The adapter for ``target``'s scheme, or a refusal naming the supported schemes."""
        scheme, separator, location = target.partition("://")
        adapter = self._targets.get(scheme.casefold())
        if not separator or not location or adapter is None:
            supported = ", ".join(sorted(self._targets)) or "none"
            raise ValueError(f"unsupported delivery target {target!r}; supported: {supported}")
        return adapter

    def _promotion_policy(self, target: str) -> PromotionPolicy:
        """The owner's policy for this exact target, else its scheme's; otherwise asks.

        A target is matched the way the committed record spells it, so ``github=auto`` and an
        entry for one repository both address the publication they name (#2211 review F7, #2227).
        """
        return self._promotions.for_target(target)

    async def _dispatch_repository(
        self, space: str, dispatch_id: str, adapter: DeliveryTarget, target: str
    ) -> str | None:
        """The dispatch's repository, checked against the repository the target names.

        A repo-bound target and the dispatch must name the same repository: a patch for one work
        item can never be pushed to another repository, even if the owner typed the wrong target.
        A target that is not repo-bound (a webhook, say) is not limited to repository work.
        """
        stored = await self._state.get(space, records.dispatch_key(dispatch_id))
        if stored is None:
            raise ValueError(f"no dispatch {dispatch_id!r}")
        status = stored.value.get("status")
        if status != DispatchStatus.COMPLETED.value:
            raise ValueError(f"dispatch {dispatch_id!r} is not completed ({status!r})")
        work = stored.value.get("work")
        work_repo = work_repository(work if isinstance(work, str) else None)
        target_repo = adapter.repository(target)
        if target_repo is not None and repository_key(target_repo) != work_repo:
            if work_repo is None:
                raise ValueError(
                    "the target names a repository, but the dispatch did not work in one"
                )
            raise ValueError(
                f"target names {target_repo!r}, but the dispatch worked in {work_repo!r}"
            )
        return work_repo

    async def _patch(self, space: str, dispatch_id: str) -> tuple[bytes, str]:
        """The mission's collected patch and base, from PPMA's artifact store only."""
        rows = await self._artifacts.for_dispatch(space, dispatch_id)
        by_name = {PurePosixPath(str(row["name"])).name: row for row in rows}
        patch_row = by_name.get(_PATCH_NAME)
        base_row = by_name.get(_BASE_NAME)
        if patch_row is None or not patch_row.get("available"):
            raise ValueError("the mission recorded no mission.patch artifact")
        if base_row is None or not base_row.get("available"):
            raise ValueError("the mission recorded no mission-base.txt artifact")
        _, patch = await self._artifacts.read(space, dispatch_id, str(patch_row["file_id"]))
        if not patch.strip():
            raise ValueError("the mission's patch is empty")
        if len(patch) > MAX_PATCH_BYTES:
            raise ValueError(f"the mission's patch exceeds {MAX_PATCH_BYTES} bytes")
        _, raw_base = await self._artifacts.read(space, dispatch_id, str(base_row["file_id"]))
        base = raw_base.decode("ascii", "replace").strip()
        if not _BASE.fullmatch(base):
            raise ValueError("the mission recorded no usable base revision")
        return patch, base

    async def _failed(self, record: DeliveryRecord, error: str, retryable: bool) -> DeliveryRecord:
        """Record a refusal and return it; the owner may request the same delivery again."""
        updated = record.model_copy(
            update={
                "state": DeliveryState.FAILED,
                "retryable": retryable,
                "error": error[:MAX_ERROR_CHARS],
                "url": None,
                "commit": None,
                "updated_at": self._clock(),
            }
        )
        await self._commit(updated, trigger="delivery.result")
        return updated

    async def _commit(self, record: DeliveryRecord, *, trigger: str) -> None:
        """Write one delivery record through the Core's commit seam (invariants 3 and 9).

        The record is validated again here: ``model_copy`` does not check what a target reported,
        and a value the model rejects would leave a record ``list()`` skips while the publication
        exists (#2211 review F3).
        """
        checked = DeliveryRecord.model_validate(record.model_dump(mode="json"))
        stored = checked.model_dump(mode="json")
        plan = MissionCommit(extra=(MissionWrite(delivery_key(checked.delivery_id), stored),))
        await self._committer.commit_mission(
            record.space,
            plan,
            trigger=trigger,
            actor="delivery",
            basis=(record.dispatch_id,),
            decision_id=record.decision_id,
        )
        self._receipt_epoch[record.space] = self._receipt_epoch.get(record.space, 0) + 1
        self._recent.pop(record.space, None)

    def _lock(self, delivery: str) -> asyncio.Lock:
        """One attempt at a time per delivery, so two owner clicks never race the branch."""
        return self._locks.setdefault(delivery, asyncio.Lock())


def delivery_branch(dispatch_id: str) -> str:
    """The remote branch one dispatch owns: stable, valid, and namespaced under PPMA."""
    safe = re.sub(r"[^A-Za-z0-9_-]", "-", dispatch_id).strip("-")[:64]
    return f"{BRANCH_PREFIX}{safe or 'workspace'}"


def _withheld_promotion(withheld: Withheld | None, policy: PromotionPolicy) -> PromotionState:
    """The state recorded for a fresh success: nothing to activate, asked, or skipped."""
    if withheld is None:
        return PromotionState.NONE
    return PromotionState.SKIPPED if policy is PromotionPolicy.NEVER else PromotionState.PENDING


def _unusable_url(value: str | None) -> str:
    """Why a success receipt's URL cannot be recorded, for the failed record's reason."""
    if not (value or "").strip():
        return "the target reported success without a URL"
    return f"the target reported a URL longer than {MAX_URL_CHARS} characters"


def _recorded_url(value: str | None) -> str | None:
    """A target's URL as the record holds it, or nothing the record can name."""
    url = (value or "").strip()
    return url if url and len(url) <= MAX_URL_CHARS else None


def _recorded_commit(value: str | None) -> str | None:
    """The revision a target published, if the record can hold it whole."""
    commit = (value or "").strip()
    return commit if commit and len(commit) <= MAX_COMMIT_CHARS else None


def _recorded_kind(withheld: Withheld | None) -> str | None:
    """The target's word for its withheld state, if the record can hold it whole."""
    if withheld is None:
        return None
    kind = withheld.kind.strip()
    return kind if kind and len(kind) <= MAX_PROMOTION_KIND_CHARS else None


def _recorded_head(withheld: Withheld | None) -> str | None:
    """The revision a promotion binds: one opaque token, or nothing a promotion can verify.

    The whole value is checked before it is bounded, so a revision too long for the record falls
    back to the published commit instead of being truncated into a different head (#2211 F4).
    """
    if withheld is None or not withheld.expected_head:
        return None
    revision = withheld.expected_head.strip()
    if len(revision) > MAX_PROMOTION_HEAD_CHARS or not _REVISION.fullmatch(revision):
        return None
    return revision


def _lock_target(target: str) -> str:
    """The target spelling ``request`` and ``promote`` serialize one delivery on.

    An unqualified GitHub target can adopt a base-qualified receipt, so the base query, the
    scheme's case and the repository's case are dropped before the lock key is derived
    (#2211 review F1, F8).
    """
    canonical = canonical_target(target)
    return canonical.partition("?")[0] if canonical.startswith("github://") else canonical


def _matches_target(recorded: str, requested: str) -> bool:
    """An unqualified inbox target may inherit one recorded base; explicit bases stay exact."""
    if canonical_target(recorded) == canonical_target(requested):
        return True
    return (
        requested.startswith("github://")
        and "?" not in requested
        and canonical_target(recorded).partition("?")[0] == canonical_target(requested)
    )
