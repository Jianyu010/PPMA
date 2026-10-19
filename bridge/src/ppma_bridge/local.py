"""Small local-only transport and private connection registry."""

import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from ppma_bridge.models import Discovery, SavedLink

DEFAULT_SPACE = "me"
"""The space a newly paired App is told to talk to; local PPMA exposes only the owner's."""


class BridgeError(Exception):
    """An error safe to show in the GUI (never includes request credentials)."""

    def __init__(self, detail: str, status: int = 502) -> None:
        super().__init__(detail)
        self.status = status


def local_url(value: str) -> str:
    """Only fixed loopback hosts; no redirects, credentials, queries or base paths."""
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise BridgeError("Use a local App address, such as http://127.0.0.1:8002.", 422) from exc
    if (
        parts.scheme != "http"
        or parts.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parts.username is not None
        or parts.password is not None
        or parts.path not in {"", "/"}
        or parts.query
        or parts.fragment
    ):
        raise BridgeError("Use a local App address, such as http://127.0.0.1:8002.", 422)
    try:
        port = parts.port or 80
    except ValueError as exc:
        raise BridgeError("The App port is invalid.", 422) from exc
    host = "[::1]" if parts.hostname == "::1" else "127.0.0.1"
    return f"http://{host}:{port}"


def discovery_root() -> Path:
    """Shared per-user discovery directory; override for isolated development/tests."""
    return Path(os.environ.get("PPMA_NATIVE_DIR", "~/.local/share/ppma-native")).expanduser()


def discover(root: Path) -> list[Discovery]:
    """Ignore incomplete/stale-format records; liveness is checked over HTTP."""
    records = []
    for file in root.glob("*.json"):
        try:
            record = Discovery.model_validate_json(file.read_text(encoding="utf-8"))
            record.address = local_url(record.address)
            records.append(record)
        except (OSError, ValueError, BridgeError):
            continue
    return records


async def request(
    method: str,
    url: str,
    token: str,
    body: Any = None,
    *,
    pairing: bool = False,
    relay: bool = False,
) -> Any:
    """Bounded local HTTP; credentials cannot follow redirects or environment proxies.

    With ``relay`` a refusal keeps its client-error status (404, 409, 422), so PPMA can say which
    one it was; it never carries the peer's text.
    """
    header = {"X-PPMA-Pairing-Key": token} if pairing else {"Authorization": f"Bearer {token}"}
    try:
        async with httpx.AsyncClient(timeout=4, trust_env=False, follow_redirects=False) as client:
            response = await client.request(method, url, headers=header, json=body)
        if not 200 <= response.status_code < 300:
            status = response.status_code if relay and 400 <= response.status_code < 500 else 502
            raise BridgeError(f"Connection step refused (HTTP {response.status_code}).", status)
        return response.json() if response.content else None
    except (httpx.HTTPError, ValueError) as exc:
        raise BridgeError("App or PPMA is unreachable, or returned an invalid response.") from exc


class LinkStore:
    """Atomic small-file persistence; no owner/app bearer tokens are stored here."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.links: dict[str, SavedLink] = {}
        if path is not None and path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    raise ValueError("link store must be a JSON object")
                self.links = {key: SavedLink.model_validate(value) for key, value in raw.items()}
            except (OSError, ValueError):
                self.links = {}

    def save(self, links: Mapping[str, SavedLink] | None = None) -> None:
        """Atomically persist ``links`` without mutating the in-memory registry first."""
        if self.path is None:
            return
        records = self.links if links is None else links
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, temp_name = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(
                    {key: item.model_dump(mode="json") for key, item in records.items()}, stream
                )
            os.replace(temp_name, self.path)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
