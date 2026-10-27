"""Link native apps using public north HTTP routes; keep domain traffic app-to-PPMA."""

import asyncio
import re
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import ppma_contracts
from ppma_bridge.local import (
    DEFAULT_SPACE,
    BridgeError,
    LinkStore,
    discover,
    local_url,
    request,
)
from ppma_bridge.models import (
    AppCandidate,
    AppLink,
    ConfirmationAnswer,
    ConfirmationResult,
    Descriptor,
    Discovery,
    FolderRequest,
    Folders,
    LinkRequest,
    NativeStatus,
    PendingConfirmation,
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
            supported = descriptor.protocol == 1 and supported_contract(descriptor.contract_version)
            return AppCandidate(
                candidate_id=record.app_id,
                kind=descriptor.kind,
                name=descriptor.manifest.display_name,
                description=", ".join(event.type for event in descriptor.manifest.emits),
                contract_version=descriptor.contract_version,
                compatible=supported,
                reason=None
                if supported
                else "This App uses an unsupported pairing/contract version.",
            )

        results = await asyncio.gather(*(candidate(record) for record in discover(self.discovery)))
        return sorted((item for item in results if item is not None), key=lambda item: item.name)

    async def list_links(self) -> list[AppLink]:
        # Metadata only: PPMA projects stream/upstream status from its event ledger.
        return [saved.link.model_copy(deep=True) for saved in self.store.links.values()]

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
                kind=descriptor.kind,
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
                        {"ppma_url": ppma_url, "space": DEFAULT_SPACE, "token": token},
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
            saved = SavedLink(
                link=card, address=record.address, ppma_url=ppma_url, space=DEFAULT_SPACE
            )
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
            same_connection = record is not None and record.address == saved.address
            if record is not None and not same_connection:
                # A hosted connector binds a fresh port after a restart. Only forget
                # the new endpoint when it confirms the same PPMA/space pairing.
                try:
                    state = NativeStatus.model_validate(
                        await request(
                            "GET",
                            record.address + "/_ppma/connection",
                            record.pairing_key,
                            pairing=True,
                        )
                    )
                    same_connection = (
                        state.linked
                        and state.ppma_url == saved.ppma_url
                        and state.space == saved.space
                    )
                except (BridgeError, ValueError):
                    pass
            if record is not None and same_connection:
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

    # ---------------------------------------------------------------- folders (#663)

    def _linked_record(self, app_id: str) -> Discovery:
        if app_id not in self.store.links:
            raise BridgeError("This App is not linked.", 404)
        record = next((item for item in discover(self.discovery) if item.app_id == app_id), None)
        if record is None:
            raise BridgeError("The App is not running.", 503)
        return record

    async def _folders(self, app_id: str, method: str, path: str, body: Any = None) -> Folders:
        record = self._linked_record(app_id)
        answer = await request(
            method, record.address + path, record.pairing_key, body, pairing=True, relay=True
        )
        try:
            return Folders.model_validate(answer)
        except ValueError as exc:
            raise BridgeError("The App returned an invalid folder list.", 502) from exc

    # ---------------------------------------------------------------- confirmations (#1650)

    async def confirmations(self) -> list[PendingConfirmation]:
        """Every linked, running app's pending confirmations, for PPMA's Feed.

        An app that is not running, cannot be reached or predates the route lists nothing; one
        malformed item is left out alone. The link names the app, never the app's own claim.
        """
        running = {record.app_id: record for record in discover(self.discovery)}
        records = [running[app_id] for app_id in list(self.store.links) if app_id in running]

        async def read(record: Discovery) -> list[PendingConfirmation]:
            try:
                answer = await request(
                    "GET",
                    record.address + "/_ppma/confirmations",
                    record.pairing_key,
                    pairing=True,
                )
            except BridgeError:
                return []
            listed = answer.get("confirmations") if isinstance(answer, dict) else None
            found: list[PendingConfirmation] = []
            for raw in listed if isinstance(listed, list) else []:
                with suppress(ValueError, TypeError):
                    found.append(PendingConfirmation.model_validate({**raw, "app": record.app_id}))
            return found

        return [item for found in await asyncio.gather(*map(read, records)) for item in found]

    async def confirm(
        self, app_id: str, command_id: str, answer: ConfirmationAnswer
    ) -> ConfirmationResult:
        """Hand the owner's answer to the app; 404 settled or unknown, 409 changed words."""
        record = self._linked_record(app_id)
        result = await request(
            "POST",
            f"{record.address}/_ppma/confirmations/{command_id}",
            record.pairing_key,
            answer.model_dump(mode="json"),
            pairing=True,
            relay=True,
        )
        try:
            return ConfirmationResult.model_validate(result)
        except ValueError as exc:
            raise BridgeError("The App returned an invalid answer.", 502) from exc

    async def folders(self, app_id: str) -> Folders:
        """The folders a linked app watches; 404 when it watches none it lets PPMA edit."""
        return await self._folders(app_id, "GET", "/_ppma/folders")

    async def add_folder(self, app_id: str, folder: FolderRequest) -> Folders:
        return await self._folders(app_id, "POST", "/_ppma/folders", folder.model_dump(mode="json"))

    async def remove_folder(self, app_id: str, folder: FolderRequest) -> Folders:
        return await self._folders(
            app_id, "POST", "/_ppma/folders/remove", folder.model_dump(mode="json")
        )
