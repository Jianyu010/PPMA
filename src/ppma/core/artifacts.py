"""Read-only discovery of committed, completed dispatch artifacts (#1388)."""

import re
from typing import Any
from urllib.parse import quote, urlencode

from ppma.core.records import dispatch_key
from ppma.storage.ports.read import FileReader, StateReader

_DIGEST = re.compile(r"^[0-9a-f]{64}$")


def _asked_by(name: object) -> tuple[str, ...]:
    """The names the owner may ask an artifact by: its workspace path and its file name."""
    if not isinstance(name, str) or not name:
        return ()
    leaf = name.replace("\\", "/").rsplit("/", 1)[-1]
    return (name,) if leaf == name else (name, leaf)


class MissionArtifacts:
    """Resolve artifacts through space-scoped state and file read ports only."""

    def __init__(self, state: StateReader, files: FileReader | None) -> None:
        self.state, self.files = state, files

    async def for_dispatch(self, space: str, dispatch_id: str) -> list[dict[str, Any]]:
        """Only completed, committed results are downloadable; staged proposals are excluded."""
        record = await self.state.get(space, dispatch_key(dispatch_id))
        if record is None or record.value.get("status") != "completed":
            return []
        result = []
        for item in record.value.get("artifacts", []):
            if not isinstance(item, dict):
                continue
            file_id = item.get("file_id")
            if not isinstance(file_id, str) or not _DIGEST.fullmatch(file_id):
                continue
            ref = await self.files.stat(space, file_id) if self.files is not None else None
            name = str(item.get("name") or "artifact")[:256]
            result.append(
                {
                    "dispatch_id": dispatch_id,
                    "name": name,
                    "file_id": file_id,
                    "available": ref is not None,
                    "download_url": (
                        f"/_local/artifacts/{quote(dispatch_id, safe='')}/{file_id}"
                        f"?{urlencode({'space': space})}"
                    )
                    if ref is not None
                    else None,
                    "storage": "PPMA persistent artifact store; workspace may be reclaimed",
                }
            )
        return result

    async def recent(self, space: str, query: str = "") -> list[dict[str, Any]]:
        """A bounded context, prioritizing explicitly named files over recency."""
        records = sorted(
            await self.state.list(space, prefix="dispatches/"),
            key=lambda row: row.updated_at,
            reverse=True,
        )
        rows = []
        # Explicit filenames may refer to an older result; do not hide it behind a recent window.
        # A mission artifact is stored under its workspace path, so its file name matches too.
        named = (
            [
                r
                for r in records
                if any(
                    asked.casefold() in query.casefold()
                    for a in r.value.get("artifacts", [])
                    if isinstance(a, dict)
                    for asked in _asked_by(a.get("name"))
                )
            ]
            if query
            else []
        )
        seen: set[str] = set()
        for record in [*named, *records[:50]]:
            dispatch_id = record.key.removeprefix("dispatches/")
            if dispatch_id in seen:
                continue
            seen.add(dispatch_id)
            rows.extend(await self.for_dispatch(space, dispatch_id))
            if len(rows) >= 20:
                break
        return rows[:20]

    async def read(self, space: str, dispatch_id: str, file_id: str) -> tuple[str, bytes]:
        """Read an authorized committed artifact, never an arbitrary file path."""
        rows = await self.for_dispatch(space, dispatch_id)
        item = next((r for r in rows if r["file_id"] == file_id and r["available"]), None)
        if item is None or self.files is None:
            raise KeyError("artifact unavailable")
        return item["name"], await self.files.read(space, file_id)
