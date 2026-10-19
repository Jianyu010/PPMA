"""The watched repositories as folders on the pairing port, for PPMA's *Repositories* (#663).

``GET /_ppma/folders`` lists them, ``POST /_ppma/folders`` adds a Git work tree and
``POST /_ppma/folders/remove`` removes one (paths travel in the body, never in a URL). The routes
sit behind the pairing key, so only PPMA's bridge reaches them. Every edit saves
``config.json`` first and then tells the running :class:`~ppma_code.app.CodeApp`, so the change
holds across a restart and needs none. :meth:`RepoList.reload` picks up an edit made with
``ppma-code --add-repo`` / ``--remove-repo`` while the connector runs.
"""

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ppma_code import config
from ppma_code.app import CodeApp

logger = logging.getLogger(__name__)

LABEL = "Repositories"


class FolderRequest(BaseModel):
    """One folder to add or remove."""

    path: str = Field(min_length=1, max_length=4096)


class RepoList:
    """The saved list and the running sensor, edited together under one lock."""

    def __init__(self, data_dir: Path, app: CodeApp) -> None:
        self.data_dir = data_dir
        self.app = app
        self._lock = asyncio.Lock()

    def listed(self) -> list[str]:
        return [str(root) for root in self.app.sensor.repos]

    async def add(self, path: str) -> list[str]:
        async with self._lock:
            repos = await asyncio.to_thread(config.add_repo, self.data_dir, Path(path))
            self.app.set_repos(repos)
            return self.listed()

    async def remove(self, path: str) -> list[str]:
        async with self._lock:
            repos = await asyncio.to_thread(config.remove_repo, self.data_dir, Path(path))
            self.app.set_repos(repos)
            return self.listed()

    async def reload(self) -> None:
        """Adopt the saved list when it differs from the one being watched (an edit by the CLI)."""
        async with self._lock:
            saved = await asyncio.to_thread(config.load_repos, self.data_dir)
            if saved and saved != self.app.sensor.repos:
                self.app.set_repos(saved)

    async def watch(self, seconds: float) -> None:
        """Reload the saved list every ``seconds`` until cancelled."""
        while True:
            await asyncio.sleep(seconds)
            try:
                await self.reload()
            except Exception:
                logger.exception("Could not reload the saved repositories; trying again later.")


def folders_router(repos: RepoList, guard: Callable[..., Any]) -> APIRouter:
    """The folder routes, behind ``guard`` (the pairing key check)."""
    router = APIRouter(dependencies=[Depends(guard)])

    def answer() -> dict[str, Any]:
        return {"label": LABEL, "folders": repos.listed()}

    @router.get("/_ppma/folders")
    async def listed() -> dict[str, Any]:
        return answer()

    @router.post("/_ppma/folders")
    async def add(body: FolderRequest) -> dict[str, Any]:
        try:
            await repos.add(body.path)
        except config.RepoError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        return answer()

    @router.post("/_ppma/folders/remove")
    async def remove(body: FolderRequest) -> dict[str, Any]:
        try:
            await repos.remove(body.path)
        except config.RepoError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        return answer()

    return router
