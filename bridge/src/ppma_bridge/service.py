"""Link native apps using public north HTTP routes; keep domain traffic app-to-PPMA."""

import asyncio
import re
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path

import ppma_contracts
from ppma_bridge.local import BridgeError, LinkStore, discover, local_url, request
from ppma_bridge.models import (
    AppCandidate,
    AppLink,
    Descriptor,
    Discovery,
    LinkRequest,
    NativeStatus,
    SavedLink,
)

OLDEST_CONTRACT = (0, 3, 0)
"""The oldest north contract a linked app may speak: the one that reserved ``import``."""


def _version(text: str) -> tuple[int, int, int] | None:
    """``X[.Y[.Z]]`` and any suffix (``rc1``, ``.dev1``, ``+local``) as ``(X, Y, Z)``."""
    found = re.match(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?", text)
    if found is None:
        return None
    major, minor, patch = (int(part) if part else 0 for part in found.groups())
    return (major, minor, patch)


def supported_contract(version: str) -> bool:
    """An app's contract is supported from ``OLDEST_CONTRACT`` up to the one this install ships:
    PPMA reads older apps tolerantly, but cannot promise what a newer contract means."""
    parsed = _version(version)
    current = _version(ppma_contracts.__version__)
    return parsed is not None and current is not None and OLDEST_CONTRACT <= parsed <= current


class BridgeService:
    """One local manager per PPMA install. Serializes link/unlink mutations."""

    def __init__(self, path: Path | None, discovery: Path) -> None:
        self.store = LinkStore(path)
        self.discovery = discovery
        self._lock = asyncio.Lock()

    async def _descriptor(self, record: Discovery) -> Descriptor:
        try:
            descriptor = Descriptor.model_validate(
                await request(
                    "GET", record.address + "/_ppma/descriptor", record.pairing_key, pairing=True
                )
            )
        except ValueError as exc:
            raise BridgeError("The App returned an invalid pairing descriptor.", 422) from exc
        if descriptor.manifest.app != record.app_id:
            raise BridgeError("The App identity does not match its discovery record.", 422)
        return descriptor

    async def _rollback_remote_link(
        self,
        record: Discovery,
        ppma_url: str,
        owner: str,
        *,
        disconnect_app: bool,
    ) -> bool:
        """Best-effort remote rollback; return whether the PPMA token was revoked."""
        token_revoked = True
        try:
            await request("DELETE", f"{ppma_url}/v0/apps/{record.app_id}/token", owner)
        except BridgeError:
            token_revoked = False
        if disconnect_app:
            with suppress(BridgeError):
                await request(
                    "DELETE",
                    record.address + "/_ppma/connection",
                    record.pairing_key,
                    pairing=True,
                )
        return token_revoked

    async def available(self) -> list[AppCandidate]:
        async def candidate(record: Discovery) -> AppCandidate | None:
            if record.app_id in self.store.links:
                return None
            try:
                descriptor = await self._descriptor(record)
            except BridgeError:
                return None
            # Linking can complete while the descriptor request is in flight. Re-check
            # after the await so an already-linked App is never offered as available.
            if record.app_id in self.store.links:
                return None
            compatible = descriptor.protocol == 1 and supported_contract(
                descriptor.contract_version
            )
            return AppCandidate(
                candidate_id=record.app_id,
                name=descriptor.manifest.display_name,
                description=", ".join(event.type for event in descriptor.manifest.emits),
                contract_version=descriptor.contract_version,
                compatible=compatible,
                reason=None
                if compatible
                else "This App uses an unsupported pairing/contract version.",
            )

        results = await asyncio.gather(*(candidate(record) for record in discover(self.discovery)))
        return sorted((item for item in results if item is not None), key=lambda item: item.name)

    async def list_links(self) -> list[AppLink]:
        records = {record.app_id: record for record in discover(self.discovery)}

        async def status(saved: SavedLink) -> AppLink:
            card = saved.link.model_copy(deep=True)
            if card.status == "not_supported":
                return card
            card.status = "disconnected"
            card.status_detail = "App is not running or has not connected to PPMA."
            record = records.get(card.app_id)
            if record is None or record.address != saved.address:
                return card
            try:
                state = NativeStatus.model_validate(
                    await request(
                        "GET",
                        record.address + "/_ppma/connection",
                        record.pairing_key,
                        pairing=True,
                    )
                )
                card.last_seen_at = state.last_seen_at
                fresh = state.last_seen_at is not None and (
                    datetime.now(UTC) - state.last_seen_at < timedelta(seconds=65)
                )
                if (
                    state.connected
                    and state.linked
                    and fresh
                    and state.ppma_url == saved.ppma_url
                    and state.space == saved.space
                ):
                    card.status = "connected"
                    card.status_detail = "App command stream is connected to PPMA."
            except (BridgeError, ValueError, TypeError):
                pass
            return card

        return list(
            await asyncio.gather(*(status(item) for item in list(self.store.links.values())))
        )

    async def link(self, selection: LinkRequest, ppma_url: str, owner: str) -> AppLink:
        async with self._lock:
            records = discover(self.discovery)
            address = local_url(selection.address) if selection.address is not None else None
            record = next(
                (
                    item
                    for item in records
                    if (
                        item.app_id == selection.candidate_id
                        if address is None
                        else item.address == address
                    )
                ),
                None,
            )
            if record is None:
                raise BridgeError("Start this App with PPMA_LINK_MODE=bridge, then try again.", 404)
            ppma_url = local_url(ppma_url)
            descriptor = await self._descriptor(record)
            previous = self.store.links.get(record.app_id)
            if previous is not None:
                return next(
                    item for item in await self.list_links() if item.app_id == record.app_id
                )
            card = AppLink(
                app_id=record.app_id,
                name=descriptor.manifest.display_name,
                shares=[event.type for event in descriptor.manifest.emits],
                contract_version=descriptor.contract_version,
                linked_at=datetime.now(UTC),
            )
            paired = False
            if descriptor.protocol != 1 or not supported_contract(descriptor.contract_version):
                card.status = "not_supported"
                card.status_detail = "Unsupported pairing/contract version."
            else:
                await request(
                    "PUT",
                    f"{ppma_url}/v0/apps/{record.app_id}/manifest",
                    owner,
                    descriptor.manifest.model_dump(mode="json"),
                )
                connection_attempted = False
                try:
                    credential = await request(
                        "POST",
                        f"{ppma_url}/v0/apps/{record.app_id}/token",
                        owner,
                        {"revoke_previous": True},
                    )
                    token = credential.get("token") if isinstance(credential, dict) else None
                    if not isinstance(token, str) or not token:
                        raise BridgeError("PPMA returned an invalid app credential.")
                    connection_attempted = True
                    await request(
                        "PUT",
                        record.address + "/_ppma/connection",
                        record.pairing_key,
                        {"ppma_url": ppma_url, "space": "me", "token": token},
                        pairing=True,
                    )
                    paired = True
                except BridgeError:
                    # The token or app-side PUT may have succeeded remotely even when its
                    # response failed. Revoke the token, and only disconnect the App when its
                    # connection endpoint was actually attempted.
                    await self._rollback_remote_link(
                        record,
                        ppma_url,
                        owner,
                        disconnect_app=connection_attempted,
                    )
                    raise
                card.status_detail = "Linked; waiting for the App command stream."
            saved = SavedLink(link=card, address=record.address, ppma_url=ppma_url, space="me")
            next_links = dict(self.store.links)
            next_links[record.app_id] = saved
            try:
                self.store.save(next_links)
            except OSError as exc:
                if not paired:
                    raise BridgeError(
                        "PPMA could not save the link. Check PPMA's data directory and try again.",
                        500,
                    ) from exc
                token_revoked = await self._rollback_remote_link(
                    record,
                    ppma_url,
                    owner,
                    disconnect_app=True,
                )
                if token_revoked:
                    detail = (
                        "PPMA could not save the link; the new connection was rolled back. "
                        "Check PPMA's data directory and try again."
                    )
                else:
                    detail = (
                        "PPMA could not save the link, and automatic token revocation also failed. "
                        "Fix the data directory and revoke the app token before retrying."
                    )
                raise BridgeError(detail, 500) from exc
            self.store.links = next_links
            return card

    async def unlink(self, app_id: str, ppma_url: str, owner: str) -> None:
        async with self._lock:
            saved = self.store.links.get(app_id)
            if saved is None:
                raise BridgeError("This App is not linked.", 404)
            # Revoke first: even an offline App cannot reconnect with its old credential.
            await request("DELETE", f"{local_url(ppma_url)}/v0/apps/{app_id}/token", owner)
            record = next(
                (item for item in discover(self.discovery) if item.app_id == app_id), None
            )
            if record is not None and record.address == saved.address:
                with suppress(BridgeError):
                    await request(
                        "DELETE",
                        record.address + "/_ppma/connection",
                        record.pairing_key,
                        pairing=True,
                    )
            next_links = dict(self.store.links)
            del next_links[app_id]
            try:
                self.store.save(next_links)
            except OSError as exc:
                # The credential is already revoked. Keep the in-memory entry aligned with the
                # unchanged on-disk store so a retry can finish the local cleanup safely.
                raise BridgeError(
                    "The App credential was revoked, but PPMA could not persist the unlink. "
                    "Check PPMA's data directory and retry.",
                    500,
                ) from exc
            self.store.links = next_links
