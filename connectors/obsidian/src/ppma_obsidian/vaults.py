"""The selected vaults as folders on the pairing port, for PPMA's *Vaults* (#1702).

``GET /_ppma/folders`` lists them, ``POST /_ppma/folders`` adds a vault and
``POST /_ppma/folders/remove`` removes one (paths travel in the body, never in a URL), in the
shape of the Git connector's *Repositories* (#663), so PPMA's app card and the bridge relay work
unchanged. The routes sit behind the pairing key, so only PPMA's bridge reaches them. Every edit
saves ``config.json`` first, then changes the running :class:`~ppma_obsidian.connector.Connector`
(a new vault is scanned from the next poll, a removed one emits nothing more) and, with writes
enabled, re-sends the manifest so the write tools name the vaults now selected (#1691).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from ppma_bridge.sdk.pairing import NativePairing
from pydantic import BaseModel, Field

from ppma_obsidian import config
from ppma_obsidian.connector import Connector
from ppma_obsidian.manifest import manifest

logger = logging.getLogger(__name__)

LABEL = "Vaults"


class FolderRequest(BaseModel):
    """One folder to add or remove."""

    path: str = Field(min_length=1, max_length=4096)


class VaultList:
    """The saved list, the running scanners and the manifest, edited together under one lock."""

    def __init__(
        self,
        data_dir: Path,
        connector: Connector,
        make_scanner: config.ScannerFactory,
        *,
        pairing: NativePairing | None = None,
        allow_writes: bool = False,
    ) -> None:
        self.data_dir = data_dir
        self.connector = connector
        self.make_scanner = make_scanner
        self.pairing = pairing
        self.allow_writes = allow_writes
        saved = config.load_vaults(data_dir)
        known: set[str] = set()
        for root in saved:
            known |= config.ids_for(root)
        # A vault selected on this start's command line is saved already (main._select); one a
        # caller built the connector with directly is listed from the running scanners.
        self.vaults = saved + [
            scanner.root for scanner in connector.scanners.values() if scanner.vault_id not in known
        ]
        self._lock = asyncio.Lock()

    def listed(self) -> list[str]:
        """The saved roots, in selection order; a saved vault that failed to open is listed too,
        so the owner can remove it from PPMA."""
        return [str(root) for root in self.vaults]

    async def add(self, path: str) -> list[str]:
        async with self._lock:
            added = await asyncio.to_thread(
                config.add_vault, self.data_dir, Path(path), self.make_scanner
            )
            try:
                started = await self.connector.add_scanner(added.scanner)
            except Exception:
                # Saved but not scanned would show a vault PPMA cannot use, and a cursor that
                # fails to load would stop the next start too: take the entry back (#1711 F8).
                if added.new:
                    with suppress(config.VaultError):
                        await asyncio.to_thread(config.remove_vault, self.data_dir, Path(path))
                raise
            self.vaults = added.vaults
            if started:
                if self.allow_writes:
                    # Like a start with writes: clear this connector's own leftovers (#1521 F7).
                    removed = await asyncio.to_thread(added.scanner.sweep_temporary_files)
                    if removed:
                        logger.info("removed %d leftover Obsidian write temp file(s)", removed)
                logger.info(
                    "Obsidian vault %s selected from PPMA (%d Markdown files)",
                    added.scanner.vault_id,
                    added.markdown_files,
                )
                await self._refresh_manifest()
            return self.listed()

    async def remove(self, path: str) -> list[str]:
        async with self._lock:
            # A saved vault that does not open is listed but not scanned (main._select): the last
            # vault that is scanned stays too, or the connector would run as a silent sensor
            # (#1711 F5).
            running = set(self.connector.scanners)
            if running and running <= config.ids_for(Path(path)):
                raise config.VaultError(config.LAST_VAULT, 409)
            kept, removed = await asyncio.to_thread(config.remove_vault, self.data_dir, Path(path))
            self.vaults = kept
            stopped = [one for one in removed if await self.connector.remove_scanner(one)]
            if stopped:
                logger.info(
                    "Obsidian vault %s removed from PPMA; no more events from it", stopped[0]
                )
                await self._refresh_manifest()
            return self.listed()

    def current_manifest(self) -> Any:
        """The manifest for the vaults scanned now (with writes, their ids and labels)."""
        return manifest(
            allow_writes=self.allow_writes,
            vaults=[
                (scanner.vault_id, scanner.root.name)
                for scanner in self.connector.scanners.values()
            ],
        )

    async def _refresh_manifest(self) -> None:
        """Re-send the manifest when it names the vaults (writes enabled); never a refusal.

        The vault is selected and scanned whether or not PPMA took the new manifest: the pairing
        logs a failed send and the next link or start registers it.
        """
        if self.pairing is None or not self.allow_writes:
            return
        try:
            await self.pairing.update_manifest(self.current_manifest())
        except Exception:
            logger.exception("Could not re-send the Obsidian manifest; sent at the next link.")


def folders_router(vaults: VaultList, guard: Callable[..., Any]) -> APIRouter:
    """The folder routes, behind ``guard`` (the pairing key check)."""
    router = APIRouter(dependencies=[Depends(guard)])

    def answer() -> dict[str, Any]:
        return {"label": LABEL, "folders": vaults.listed()}

    @router.get("/_ppma/folders")
    async def listed() -> dict[str, Any]:
        return answer()

    @router.post("/_ppma/folders")
    async def add(body: FolderRequest) -> dict[str, Any]:
        try:
            await vaults.add(body.path)
        except config.VaultError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        return answer()

    @router.post("/_ppma/folders/remove")
    async def remove(body: FolderRequest) -> dict[str, Any]:
        try:
            await vaults.remove(body.path)
        except config.VaultError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        return answer()

    return router
