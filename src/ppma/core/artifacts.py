"""Read-only discovery of committed, completed dispatch artifacts (#1388)."""

import re
from typing import Any
from urllib.parse import quote, urlencode

from ppma.core.records import dispatch_key
from ppma.storage.ports.read import FileReader, StateReader

_DIGEST = re.compile(r"^[0-9a-f]{64}$")
# Characters that make up a name; anything else around it is the sentence, in any script.
_NAME_LEFT = "A-Za-z0-9._-"
_NAME_RIGHT = "A-Za-z0-9_-"
# A workspace path also owns its separators, so a nested path never answers for a stored one.
_PATH_LEFT = "A-Za-z0-9._/-"
_PATH_RIGHT = "A-Za-z0-9_/-"


def _named_in(turn: str, name: str, *, path: bool = False) -> bool:
    """The turn names this exact name, however the sentence wraps it.

    A name is bounded by characters it cannot contain, so `date.md` is not named by `update.md`
    nor `reports/brief.md` by `archive/reports/brief.md`, while `meeting-brief.md的链接`,
    `brief.md's` and a sentence-final `brief.md.` all name the file.
    """
    if not turn or not name:
        return False
    left, right = (_PATH_LEFT, _PATH_RIGHT) if path else (_NAME_LEFT, _NAME_RIGHT)
    pattern = rf"(?<![{left}]){re.escape(name.casefold())}(?![{right}])(?!\.[{right}])"
    return re.search(pattern, turn) is not None


def _asked_by(name: object) -> tuple[str | None, str | None]:
    """An artifact's stored workspace path, when it has one, and its file name."""
    if not isinstance(name, str):
        return None, None
    parts = [part.strip() for part in name.replace("\\", "/").split("/") if part.strip()]
    if not parts:
        return None, None
    return ("/".join(parts) if len(parts) > 1 else None), parts[-1]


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
        # The whole named path outranks a shared file name, and a name matches only as a whole
        # name, so `date.md` is not named by `update.md`.
        turn = query.casefold().replace("\\", "/") if isinstance(query, str) else ""
        by_path: list[Any] = []
        by_leaf: list[Any] = []
        for record in records if turn else []:
            asked = [
                _asked_by(item.get("name"))
                for item in record.value.get("artifacts", [])
                if isinstance(item, dict)
            ]
            if any(path and _named_in(turn, path, path=True) for path, _ in asked):
                by_path.append(record)
            elif any(leaf and _named_in(turn, leaf) for _, leaf in asked):
                by_leaf.append(record)
        named = [*by_path, *by_leaf]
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
