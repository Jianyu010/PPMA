"""Read-only discovery of committed, completed dispatch artifacts (#1388)."""

import re
from typing import Any
from urllib.parse import quote, urlencode

from ppma.core.records import dispatch_key
from ppma.storage.ports.read import FileReader, StateReader

_DIGEST = re.compile(r"^[0-9a-f]{64}$")


def _cut(word: str) -> str:
    """The word without the punctuation a sentence puts around a name, in any script."""
    start, end = 0, len(word)
    while start < end and not (word[start].isalnum() or word[start] in "._-"):
        start += 1
    while end > start and not (word[end - 1].isalnum() or word[end - 1] in "_-"):
        end -= 1
    return word[start:end]


def _words(text: str) -> tuple[str, ...]:
    """The text as whole talking-points: whitespace- and path-separated, case-folded."""
    words = [_cut(word) for chunk in text.replace("\\", "/").split() for word in chunk.split("/")]
    return tuple(word.casefold() for word in words if word)


def _asked_by(name: object) -> tuple[tuple[str, ...], str | None]:
    """The names an artifact answers to: its workspace path words and its file-name word."""
    if not isinstance(name, str):
        return (), None
    words = _words(name)
    return (words, words[-1]) if words else ((), None)


def _names_path(turn: tuple[str, ...], path: tuple[str, ...]) -> bool:
    """The turn names the whole stored path, as consecutive words."""
    return len(turn) >= len(path) and any(
        turn[start : start + len(path)] == path for start in range(len(turn) - len(path) + 1)
    )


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
        # The whole named path outranks a shared file name, and whole words never match a lookalike
        # such as `date.md` inside `update.md`.
        turn = _words(query)
        by_path: list[Any] = []
        by_leaf: list[Any] = []
        for record in records if turn else []:
            asked = [
                _asked_by(item.get("name"))
                for item in record.value.get("artifacts", [])
                if isinstance(item, dict)
            ]
            if any(_names_path(turn, path) for path, _ in asked if path):
                by_path.append(record)
            elif any(leaf is not None and leaf in turn for _, leaf in asked):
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
