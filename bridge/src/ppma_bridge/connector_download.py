"""Connectors downloaded from this install's own release, signed and pinned (#543).

A stable release (``ppma-vX.Y.0``) carries each connector's wheel, ``connectors.json`` (one entry
per connector: app, version, wheel, sha256, the PPMA version it is built for) and
``connectors.json.sig``, an Ed25519 signature over the index's exact bytes made on the release
runner. The Bridge ships the public key, so a download is trusted only when:

1. this install is that release: its install record names the tag ``ppma-v<installed version>``
   and that version is stable, ``X.Y.0`` (a rolling ``main`` install has no release and offers
   its shipped wheels only; so does a nightly install, ``ppma-vX.Y.Z`` with ``Z > 0``: a nightly's
   release carries no connectors, and its base stable release's index is signed for that release's
   PPMA version, so its connectors would never verify against the nightly's (ADR-0021 Amendments
   14 and 18));
2. the index verifies against ``PUBLIC_KEY``, names that tag, and its entry's ``ppma`` equals the
   installed version;
3. the wheel's sha256 equals the entry's.

Where to download from is fixed (``REPOSITORY`` and the installed version), never taken from HTTP
or configuration. While the repository is private, the request carries ``gh``'s token when one
is logged in; with no token, or none that can read it, downloads are unavailable.
"""

import base64
import hashlib
import json
import logging
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, ValidationError

from ppma_contracts.base import AppId

logger = logging.getLogger(__name__)

REPOSITORY = "Jianyu010/PPMA"
API = "https://api.github.com"
TAG_PREFIX = "ppma-v"
STABLE = re.compile(r"^\d+\.\d+\.0$")
"""A stable version: ``X.Y.0`` only; ``X.Y.Z`` with ``Z > 0`` is a nightly build (no release)."""
INDEX = "connectors.json"
SIGNATURE = "connectors.json.sig"
PUBLIC_KEY = "chWHnXRMM/rsoq1eQlLi1JFiXbe69XmzbSzoCmLuM6A="
"""Ed25519 public key of the release runner's ``PPMA_CONNECTOR_SIGNING_KEY`` (raw, base64)."""

RECORD = Path(sys.prefix) / "share" / "ppma" / "install.json"
"""What ``install.sh`` installed (channel, ref, version, commit), inside the tool environment."""

MAX_INDEX = 256 * 1024
MAX_WHEEL = 20 * 1024 * 1024
TIMEOUT = httpx.Timeout(15.0, read=30.0)
FETCH_BUDGET_S = 90.0
"""All of one download (index, signature, wheel) ends within this, inside PPMA's 120 s proxy."""
FRESH_S = 600.0
"""How long a verified index (or a failure, a tenth of it) is reused before asking again."""

WHEEL_NAME = re.compile(r"^[A-Za-z0-9_.]+-[A-Za-z0-9_.+!]+-py3-none-any\.whl$")

State = Literal["available", "rolling", "no_release", "no_access", "offline", "unverified"]


class DownloadStatus(BaseModel):
    """Whether this install can download connectors, as a state the GUI words itself."""

    state: State
    release: str | None = None


class Listed(BaseModel):
    """One connector in a release's signed index."""

    app: AppId
    version: str
    wheel: str
    sha256: str
    ppma: str
    distribution: str = ""
    description: str = ""
    requires: list[str] = []


class ReleaseIndex(BaseModel):
    """``connectors.json``: what one release offers, for exactly one PPMA version."""

    format: Literal[1]
    tag: str
    ppma: str
    connectors: list[Listed]


class Unavailable(Exception):
    """A download that cannot happen or cannot be trusted; ``state`` says which."""

    def __init__(self, state: State, detail: str) -> None:
        super().__init__(detail)
        self.state: State = state


def ppma_version() -> str | None:
    try:
        return version("ppma")
    except PackageNotFoundError:
        return None


def release_of(installed: str | None, record: Path = RECORD) -> str | None:
    """The release tag this install is, or None for a rolling, nightly, pinned or development
    install."""
    if installed is None or not STABLE.match(installed):
        return None
    try:
        data = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    tag = TAG_PREFIX + installed
    if not isinstance(data, dict) or data.get("ref") != tag or data.get("version") != installed:
        return None
    return tag


def gh_token() -> str | None:
    """``gh``'s token for github.com when one is logged in; never read from configuration."""
    gh = shutil.which("gh")
    if gh is None:
        return None
    try:
        done = subprocess.run(
            [gh, "auth", "token", "--hostname", "github.com"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    token = done.stdout.strip()
    return token if done.returncode == 0 and token else None


class GitHubRelease:
    """The assets of one release of ``REPOSITORY``, read through the REST API."""

    def __init__(
        self,
        tag: str,
        token: str | None,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.tag = tag
        self.token = token
        self.transport = transport
        self._assets: dict[str, int] | None = None
        self.deadline: float | None = None
        """``time.monotonic()`` after which no request starts and no download keeps reading."""

    def _left(self) -> httpx.Timeout:
        if self.deadline is None:
            return TIMEOUT
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise Unavailable("offline", "GitHub took too long")
        return httpx.Timeout(min(15.0, left), read=min(30.0, left))

    def _client(self) -> httpx.Client:
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        # httpx drops Authorization when a redirect leaves api.github.com (the asset store).
        return httpx.Client(
            headers=headers, timeout=self._left(), follow_redirects=True, transport=self.transport
        )

    def assets(self) -> dict[str, int]:
        if self._assets is None:
            try:
                with self._client() as client:
                    response = client.get(f"{API}/repos/{REPOSITORY}/releases/tags/{self.tag}")
                    # GitHub hides a private repository behind a 404 too, with no token or a token
                    # that cannot read it: only a repository that answers has no such release.
                    visible = response.status_code != 404 or (
                        client.get(f"{API}/repos/{REPOSITORY}").status_code == 200
                    )
            except httpx.HTTPError as exc:
                raise Unavailable("offline", f"GitHub is unreachable ({exc})") from exc
            if response.status_code == 404 and visible:
                raise Unavailable("no_release", f"no release {self.tag}")
            if response.status_code in (401, 403, 404):
                raise Unavailable("no_access", f"cannot read release {self.tag}")
            if response.status_code != 200:
                raise Unavailable("offline", f"GitHub answered {response.status_code}")
            try:
                rows = response.json()["assets"]
                self._assets = {str(row["name"]): int(row["id"]) for row in rows}
            except (ValueError, KeyError, TypeError) as exc:
                raise Unavailable("offline", "GitHub returned an unreadable release") from exc
        return self._assets

    def asset(self, name: str, limit: int) -> bytes:
        asset_id = self.assets().get(name)
        if asset_id is None:
            raise Unavailable("no_release", f"release {self.tag} has no {name}")
        url = f"{API}/repos/{REPOSITORY}/releases/assets/{asset_id}"
        data = bytearray()
        try:
            with (
                self._client() as client,
                client.stream("GET", url, headers={"Accept": "application/octet-stream"}) as got,
            ):
                if got.status_code != 200:
                    raise Unavailable("offline", f"{name}: GitHub answered {got.status_code}")
                for chunk in got.iter_bytes():
                    data.extend(chunk)
                    if self.deadline is not None and time.monotonic() > self.deadline:
                        raise Unavailable("offline", f"{name}: GitHub took too long")
                    if len(data) > limit:
                        raise Unavailable("unverified", f"{name} is larger than {limit} bytes")
        except httpx.HTTPError as exc:
            raise Unavailable("offline", f"{name}: {exc}") from exc
        return bytes(data)


def verify_index(
    data: bytes, signature: bytes, *, tag: str, installed: str, key: str
) -> ReleaseIndex:
    """The index, only if it is signed by ``key`` and made for exactly this release."""
    # Imported here: only a download needs it (the host extra has it, #423).
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(key, validate=True)).verify(
            signature, data
        )
    except (InvalidSignature, ValueError) as exc:
        raise Unavailable("unverified", "the connector index's signature does not verify") from exc
    try:
        index = ReleaseIndex.model_validate_json(data)
    except ValidationError as exc:
        raise Unavailable("unverified", "the signed connector index is unreadable") from exc
    if index.tag != tag or index.ppma != installed:
        raise Unavailable(
            "unverified", f"the index is for {index.tag} (PPMA {index.ppma}), not {tag}"
        )
    return index


@dataclass
class _Cached:
    at: float
    index: ReleaseIndex | None
    status: DownloadStatus


class Downloads:
    """Fetch, verify and hand over connector wheels from this install's own release."""

    def __init__(
        self,
        directory: Path,
        *,
        installed: str | None,
        tag: str | None,
        transport: httpx.BaseTransport | None = None,
        token: Callable[[], str | None] = gh_token,
        key: str = PUBLIC_KEY,
    ) -> None:
        self.directory = directory
        self.installed = installed
        self.tag = tag
        self.transport = transport
        self.token = token
        self._release: GitHubRelease | None = None
        self.key = key
        self._lock = threading.Lock()
        self._cached: _Cached | None = None

    @classmethod
    def for_install(cls, directory: Path) -> "Downloads":
        installed = ppma_version()
        return cls(directory, installed=installed, tag=release_of(installed))

    def release(self) -> GitHubRelease:
        if self.tag is None or self.installed is None:
            raise Unavailable("rolling", "this install is not a release")
        if self._release is None:
            self._release = GitHubRelease(self.tag, self.token(), transport=self.transport)
        return self._release

    def status(self) -> DownloadStatus:
        return self._load().status

    def offered(self) -> dict[str, Listed]:
        """The signed index's connectors for this version; empty when downloads are unavailable."""
        index = self._load().index
        if index is None or self.installed is None:
            return {}
        return {row.app: row for row in index.connectors if row.ppma == self.installed}

    def _load(self, *, fresh: bool = False, deadline: float | None = None) -> _Cached:
        with self._lock:
            cached = self._cached
            now = time.monotonic()
            if cached is not None and not fresh:
                ttl = FRESH_S if cached.index is not None else FRESH_S / 10
                if now - cached.at < ttl:
                    return cached
            try:
                index = self._fetch_index(deadline or now + FETCH_BUDGET_S)
                cached = _Cached(now, index, DownloadStatus(state="available", release=self.tag))
            except Unavailable as exc:
                if exc.state != "rolling":
                    logger.warning("Connector downloads are unavailable: %s", exc)
                # A new token or a published release can make the next try work.
                self._release = None
                cached = _Cached(now, None, DownloadStatus(state=exc.state, release=self.tag))
            self._cached = cached
            return cached

    def _fetch_index(self, deadline: float) -> ReleaseIndex:
        release = self.release()
        release.deadline = deadline
        if self.tag is None or self.installed is None:
            raise Unavailable("rolling", "this install is not a release")
        data = release.asset(INDEX, MAX_INDEX)
        signature = release.asset(SIGNATURE, 1024)
        return verify_index(data, signature, tag=self.tag, installed=self.installed, key=self.key)

    def fetch(self, app: str) -> tuple[Listed, Path]:
        """Download ``app``'s wheel into ``<directory>/downloads/``; only a verified one stays."""
        deadline = time.monotonic() + FETCH_BUDGET_S
        cached = self._load(fresh=True, deadline=deadline)
        if cached.index is None:
            raise Unavailable(cached.status.state, "connector downloads are unavailable")
        listed = self.offered().get(app)
        if listed is None:
            raise Unavailable("no_release", f"release {self.tag} offers no {app}")
        if not WHEEL_NAME.fullmatch(listed.wheel):
            raise Unavailable("unverified", f"the index names an unsafe wheel ({listed.wheel})")
        release = self.release()
        release.deadline = deadline
        data = release.asset(listed.wheel, MAX_WHEEL)
        if hashlib.sha256(data).hexdigest() != listed.sha256.lower():
            raise Unavailable("unverified", f"{listed.wheel} does not match its signed sha256")
        target = self.directory / "downloads" / listed.wheel
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        partial = target.with_name(f".{listed.wheel}.part")
        partial.write_bytes(data)
        partial.replace(target)
        return listed, target
