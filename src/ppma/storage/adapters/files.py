"""Content-addressed file store on disk (the ``FileStore`` port; #354, ADR-0031 point 5).

Imported files live in the data directory's ``files/``:

```text
files/sha256/<hex>          the bytes (0600), shared by every space that holds them
files/sha256/<hex>.json     {mime_type, size, sha256, created_at}
files/spaces/<space>/<hex>.json   {created_at, origin_uri}: the space holds this file
```

``file_id`` is the sha256 hex digest; ``put`` of the same bytes in the same space returns the
existing ``FileRef``. Each file is addressed by ``files://sha256/<hex>`` (``uri_of``), the URI
scheme of the ``files`` app the PPMA app imports as (an app id is its own URI scheme), and
``resolve`` turns such a URI back into ``(media type, bytes)`` for the agents. Writes go through a
temporary file and a rename, so a crash never leaves half a file under its digest. Blocking file
I/O runs in a worker thread.
"""

import asyncio
import base64
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from ppma.storage.ports.read import FileRef

SCHEME = "files"
"""The URI scheme of a stored file: the app id of the PPMA app's importer."""

_PREFIX = f"{SCHEME}://sha256/"
_HEX = re.compile(r"^[0-9a-f]{64}$")
_SPACE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def uri_of(file_id: str) -> str:
    """``files://sha256/<hex>``: how an event names a stored file."""
    return f"{_PREFIX}{file_id}"


def file_id_of(uri: str) -> str | None:
    """The digest a ``files://sha256/<hex>`` URI names, or ``None`` for any other URI."""
    if not uri.startswith(_PREFIX):
        return None
    digest = uri[len(_PREFIX) :]
    return digest if _HEX.match(digest) else None


def _encoded(space: str) -> str:
    return "b64-" + base64.urlsafe_b64encode(space.encode("utf-8")).decode("ascii").rstrip("=")


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _write(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` atomically and owner-only."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(name, 0o600)
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


class DiskFileStore:
    """``FileStore`` over a directory; see the module docstring."""

    def __init__(self, root: Path, *, clock: Callable[[], datetime] = _utcnow) -> None:
        self._root = root
        self._clock = clock
        self._lock = asyncio.Lock()

    def _blob(self, digest: str) -> Path:
        return self._root / "sha256" / digest

    def _held(self, space: str, digest: str) -> Path:
        # Any space name is valid in the contract; one that is not a safe directory name is kept
        # under its encoded form (``b64-`` and URL-safe base64 of its UTF-8), never rejected.
        name = space if _SPACE.match(space) and not space.startswith("b64-") else _encoded(space)
        return self._root / "spaces" / name / f"{digest}.json"

    async def put(
        self, space: str, data: bytes, *, mime_type: str, origin_uri: str | None = None
    ) -> FileRef:
        digest = hashlib.sha256(data).hexdigest()
        async with self._lock:
            existing = await self.stat(space, digest)
            if existing is not None:
                return existing
            now = self._clock()
            await asyncio.to_thread(self._store, space, digest, data, mime_type, origin_uri, now)
        stored = await self.stat(space, digest)
        assert stored is not None
        return stored

    def _store(
        self,
        space: str,
        digest: str,
        data: bytes,
        mime_type: str,
        origin_uri: str | None,
        now: datetime,
    ) -> None:
        blob = self._blob(digest)
        if not blob.exists():
            _write(blob, data)
        meta_path = blob.with_suffix(".json")
        if not meta_path.exists():
            # Also repairs a blob a crash left without its metadata.
            meta = {"mime_type": mime_type, "size": len(data), "sha256": digest}
            meta["created_at"] = now.isoformat()
            _write(meta_path, json.dumps(meta).encode("utf-8"))
        held = {"created_at": now.isoformat(), "origin_uri": origin_uri, "mime_type": mime_type}
        _write(self._held(space, digest), json.dumps(held).encode("utf-8"))

    async def stat(self, space: str, file_id: str) -> FileRef | None:
        if not _HEX.match(file_id):
            return None
        return await asyncio.to_thread(self._stat, space, file_id)

    def _stat(self, space: str, file_id: str) -> FileRef | None:
        held = self._held(space, file_id)
        blob = self._blob(file_id)
        if not held.is_file() or not blob.is_file():
            return None
        record = json.loads(held.read_text(encoding="utf-8"))
        return FileRef(
            file_id=file_id,
            space=space,
            mime_type=str(record.get("mime_type") or "application/octet-stream"),
            size=blob.stat().st_size,
            sha256=file_id,
            created_at=datetime.fromisoformat(str(record["created_at"])),
            origin_uri=record.get("origin_uri"),
        )

    async def read(self, space: str, file_id: str) -> bytes:
        if await self.stat(space, file_id) is None:
            raise KeyError(f"no file {file_id!r} in space {space!r}")
        return await asyncio.to_thread(self._blob(file_id).read_bytes)

    def resolve(self, uri: str) -> tuple[str, bytes] | None:
        """``(media type, bytes)`` of a ``files://sha256/<hex>`` URI, or ``None`` when it names
        no stored file (any other URI, a malformed digest, a file that is gone). Synchronous: the
        agents call it from a worker thread or for one attachment at a time."""
        digest = file_id_of(uri)
        if digest is None:
            return None
        blob = self._blob(digest)
        try:
            data = blob.read_bytes()
            meta = json.loads(blob.with_suffix(".json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return str(meta.get("mime_type") or "application/octet-stream"), data
