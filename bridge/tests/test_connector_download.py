"""Connectors downloaded from this install's own signed release (#543), against a fake release."""

import base64
import hashlib
import importlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from ppma_bridge import connector_download
from ppma_bridge.connector_download import (
    API,
    INDEX,
    PUBLIC_KEY,
    REPOSITORY,
    SIGNATURE,
    Downloads,
    release_of,
)
from ppma_bridge.connector_install import Installer
from ppma_bridge.host import create_host
from ppma_bridge.local import BridgeError
from ppma_bridge.service import BridgeService

from .test_connector_install import KEY, isolated, names, wheel

__all__ = ["isolated"]  # the fixture, used by name

SIGNER = Ed25519PrivateKey.generate()
PUBLIC = base64.b64encode(SIGNER.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()


@dataclass
class FakeRelease:
    """One GitHub release of ``REPOSITORY`` as the REST API serves it, assets by name."""

    tag: str
    assets: dict[str, bytes] = field(default_factory=dict)
    private: bool = False
    readers: tuple[str, ...] = ("t",)
    """Tokens that can read a private repository; any other sees a 404 everywhere."""
    seen: list[httpx.Request] = field(default_factory=list)

    def publish(
        self,
        wheels: list[Path],
        *,
        ppma: str,
        entry_ppma: str | None = None,
        sha256: str | None = None,
        signer: Ed25519PrivateKey = SIGNER,
    ) -> None:
        rows = []
        for path in wheels:
            app = path.name.split("-")[0].removeprefix("ppma_test_")
            data = path.read_bytes()
            self.assets[path.name] = data
            rows.append(
                {
                    "app": app,
                    "version": path.name.split("-")[1],
                    "wheel": path.name,
                    "sha256": sha256 or hashlib.sha256(data).hexdigest(),
                    "ppma": entry_ppma or ppma,
                    "distribution": f"ppma-test-{app}",
                    "description": f"The {app} connector",
                    "requires": ["pydantic>=2"],
                }
            )
        index = json.dumps(
            {"format": 1, "tag": self.tag, "ppma": ppma, "connectors": rows}, indent=2
        ).encode()
        self.assets[INDEX] = index
        self.assets[SIGNATURE] = signer.sign(index)

    def transport(self) -> httpx.MockTransport:
        ids = {name: number for number, name in enumerate(sorted(self.assets), start=1)}

        def handle(request: httpx.Request) -> httpx.Response:
            self.seen.append(request)
            url = str(request.url)
            token = request.headers.get("authorization", "").removeprefix("Bearer ")
            if self.private and token not in self.readers:
                return httpx.Response(404)
            if url == f"{API}/repos/{REPOSITORY}":
                return httpx.Response(200, json={"full_name": REPOSITORY})
            if url == f"{API}/repos/{REPOSITORY}/releases/tags/{self.tag}":
                rows = [{"name": name, "id": ids[name]} for name in self.assets]
                return httpx.Response(200, json={"tag_name": self.tag, "assets": rows})
            prefix = f"{API}/repos/{REPOSITORY}/releases/assets/"
            if url.startswith(prefix):
                number = int(url.removeprefix(prefix))
                name = next(n for n, i in ids.items() if i == number)
                return httpx.Response(200, content=self.assets[name])
            return httpx.Response(404)

        return httpx.MockTransport(handle)


def downloads(
    tmp_path: Path, release: FakeRelease, *, installed: str = "1.2.0", token: str | None = "t"
) -> Downloads:
    return Downloads(
        tmp_path / "bridge",
        installed=installed,
        tag=f"ppma-v{installed}",
        transport=release.transport(),
        token=lambda: token,
        key=PUBLIC,
    )


def installer(tmp_path: Path, release: FakeRelease, *, installed: str = "1.2.0") -> Installer:
    return Installer(
        tmp_path / "bridge",
        tmp_path / "offer",
        downloads=downloads(tmp_path, release, installed=installed),
    )


@pytest.mark.usefixtures("isolated")
def test_a_signed_connector_of_this_release_is_offered_and_installed(tmp_path: Path) -> None:
    release = FakeRelease("ppma-v1.2.0")
    release.publish([wheel(tmp_path / "built", "alpha")], ppma="1.2.0")
    added = installer(tmp_path, release)

    [row] = added.listing()
    assert (row.app, row.source, row.installed, row.compatible) == (
        "alpha",
        "download",
        False,
        True,
    )
    assert row.description == "The alpha connector"

    row = added.install("alpha")
    assert (row.installed, row.installed_version) == (True, "0.1.0")
    assert "alpha" in names()
    assert importlib.import_module("ppma_test_alpha").VERSION == "0.1.0"
    assert added.installed()["alpha"].ppma == "1.2.0"
    # Only the unpacked copy stays; the downloaded wheel is gone.
    assert not list((tmp_path / "bridge" / "downloads").glob("*.whl"))
    # Every request went to the fixed repository and carried the token.
    assert all(str(r.url).startswith(f"{API}/repos/{REPOSITORY}/") for r in release.seen)
    assert all(r.headers["authorization"] == "Bearer t" for r in release.seen)


@pytest.mark.usefixtures("isolated")
def test_a_bad_signature_is_refused(tmp_path: Path) -> None:
    release = FakeRelease("ppma-v1.2.0")
    release.publish(
        [wheel(tmp_path / "built", "alpha")], ppma="1.2.0", signer=Ed25519PrivateKey.generate()
    )
    added = installer(tmp_path, release)
    assert added.listing() == []
    assert added.downloads is not None
    assert added.downloads.status().state == "unverified"
    with pytest.raises(BridgeError) as refused:
        added.install("alpha")
    assert refused.value.status == 404
    assert "alpha" not in names()


@pytest.mark.usefixtures("isolated")
def test_an_index_changed_after_signing_is_refused(tmp_path: Path) -> None:
    release = FakeRelease("ppma-v1.2.0")
    release.publish([wheel(tmp_path / "built", "alpha")], ppma="1.2.0")
    release.assets[INDEX] = release.assets[INDEX].replace(b'"alpha"', b'"alpha" ')
    assert installer(tmp_path, release).listing() == []


@pytest.mark.usefixtures("isolated")
def test_a_wheel_that_does_not_match_its_sha256_is_refused(tmp_path: Path) -> None:
    release = FakeRelease("ppma-v1.2.0")
    release.publish([wheel(tmp_path / "built", "alpha")], ppma="1.2.0", sha256="0" * 64)
    added = installer(tmp_path, release)
    assert [row.app for row in added.listing()] == ["alpha"]
    with pytest.raises(BridgeError) as refused:
        added.install("alpha")
    assert refused.value.status == 424
    assert "sha256" in str(refused.value)
    assert added.installed() == {}
    assert "alpha" not in names()
    assert not list((tmp_path / "bridge" / "downloads").glob("*.whl"))


@pytest.mark.usefixtures("isolated")
def test_an_index_for_another_ppma_version_is_refused(tmp_path: Path) -> None:
    # Signed, but made for another version: the release tag and the index disagree.
    release = FakeRelease("ppma-v1.2.0")
    release.publish([wheel(tmp_path / "built", "alpha")], ppma="1.1.0")
    added = installer(tmp_path, release)
    assert added.listing() == []
    assert added.downloads is not None
    assert added.downloads.status().state == "unverified"


@pytest.mark.usefixtures("isolated")
def test_an_entry_built_for_another_version_is_not_offered(tmp_path: Path) -> None:
    release = FakeRelease("ppma-v1.2.0")
    release.publish([wheel(tmp_path / "built", "alpha")], ppma="1.2.0", entry_ppma="1.1.0")
    added = installer(tmp_path, release)
    assert added.listing() == []
    with pytest.raises(BridgeError):
        added.install("alpha")


@pytest.mark.usefixtures("isolated")
def test_a_wheel_other_than_its_index_entry_is_refused(tmp_path: Path) -> None:
    release = FakeRelease("ppma-v1.2.0")
    built = wheel(tmp_path / "built", "alpha")
    release.publish([built], ppma="1.2.0")
    # A different, validly hashed wheel under the indexed name and hash: still refused.
    other = wheel(tmp_path / "other", "beta").read_bytes()
    release.assets[built.name] = other
    index = json.loads(release.assets[INDEX])
    index["connectors"][0]["sha256"] = hashlib.sha256(other).hexdigest()
    release.assets[INDEX] = json.dumps(index).encode()
    release.assets[SIGNATURE] = SIGNER.sign(release.assets[INDEX])
    with pytest.raises(BridgeError) as refused:
        installer(tmp_path, release).install("alpha")
    assert refused.value.status == 424


@pytest.mark.usefixtures("isolated")
def test_a_shipped_wheel_wins_over_the_download(tmp_path: Path) -> None:
    wheel(tmp_path / "offer", "alpha")
    release = FakeRelease("ppma-v1.2.0")
    release.publish([wheel(tmp_path / "built", "alpha", version="0.2.0")], ppma="1.2.0")
    added = installer(tmp_path, release)
    [row] = added.listing()
    assert (row.source, row.version) == ("shipped", "0.1.0")
    added.install("alpha")
    assert added.installed()["alpha"].ppma is None


def test_without_access_or_release_downloads_say_why(tmp_path: Path) -> None:
    private = FakeRelease("ppma-v1.2.0", private=True)
    private.publish([wheel(tmp_path / "built", "alpha")], ppma="1.2.0")
    assert downloads(tmp_path, private, token=None).status().state == "no_access"
    assert downloads(tmp_path, private).status().state == "available"
    # A token that cannot read the private repository sees a 404 too: that is access, not absence.
    assert downloads(tmp_path, private, token="stale").status().state == "no_access"
    missing = FakeRelease("ppma-v9.9.9")
    assert downloads(tmp_path, missing).status().state == "no_release"
    assert downloads(tmp_path, missing, token=None).status().state == "no_release"
    rolling = Downloads(tmp_path, installed="1.2.0", tag=None)
    assert rolling.status().state == "rolling"
    assert rolling.offered() == {}


def test_only_an_install_of_the_exact_release_tag_downloads(tmp_path: Path) -> None:
    record = tmp_path / "install.json"
    assert release_of(record) is None
    record.write_text(json.dumps({"channel": "stable", "ref": "ppma-v1.2.0", "version": "1.2.0"}))
    assert release_of(record) == ("ppma-v1.2.0", "1.2.0")
    record.write_text(json.dumps({"channel": "main", "ref": "main", "version": "1.2.0"}))
    assert release_of(record) is None
    # A nightly (ADR-0021 Amendment 14) is a tagged release too (Amendment 19).
    record.write_text(json.dumps({"channel": "nightly", "ref": "ppma-v1.2.3", "version": "1.2.3"}))
    assert release_of(record) == ("ppma-v1.2.3", "1.2.3")
    # The nightly channel on a stable release, which is that release.
    record.write_text(json.dumps({"channel": "nightly", "ref": "ppma-v1.3.0", "version": "1.3.0"}))
    assert release_of(record) == ("ppma-v1.3.0", "1.3.0")
    # A dev build after the tag, a branch pin, and a record naming another tag are no release.
    record.write_text(
        json.dumps({"channel": "nightly", "ref": "ppma-v1.2.3", "version": "1.2.4.dev1"})
    )
    assert release_of(record) is None
    record.write_text(json.dumps({"channel": "ref", "ref": "feat/x", "version": "1.2.3"}))
    assert release_of(record) is None
    record.write_text(json.dumps({"channel": "nightly", "ref": "ppma-v1.2.4", "version": "1.2.3"}))
    assert release_of(record) is None
    record.write_text(json.dumps({"channel": "nightly", "ref": "ppma-v1.2.3"}))
    assert release_of(record) is None
    record.write_text("{not json")
    assert release_of(record) is None


def test_the_install_record_not_the_metadata_names_the_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A nightly's wheel keeps ``pyproject.toml``'s floor, so metadata cannot name it."""
    record = tmp_path / "install.json"
    record.write_text(json.dumps({"channel": "nightly", "ref": "ppma-v1.2.3", "version": "1.2.3"}))
    monkeypatch.setattr(connector_download, "RECORD", record)
    monkeypatch.setattr(connector_download, "ppma_version", lambda: "1.2.0")
    nightly = Downloads.for_install(tmp_path)
    assert (nightly.tag, nightly.installed) == ("ppma-v1.2.3", "1.2.3")
    # Without a record (a dev checkout, a CI run) the metadata stands, and there is no release.
    monkeypatch.setattr(connector_download, "RECORD", tmp_path / "missing.json")
    checkout = Downloads.for_install(tmp_path)
    assert (checkout.tag, checkout.installed) == (None, "1.2.0")


def test_the_shipped_public_key_is_an_ed25519_key() -> None:
    assert len(base64.b64decode(PUBLIC_KEY, validate=True)) == 32


@pytest.mark.usefixtures("isolated")
def test_an_upgrade_replaces_a_downloaded_copy_or_keeps_it_inactive(tmp_path: Path) -> None:
    old = FakeRelease("ppma-v1.2.0")
    old.publish([wheel(tmp_path / "old", "alpha")], ppma="1.2.0")
    installer(tmp_path, old).install("alpha")

    # The next version's release has no copy yet: the old one stays, not activated.
    empty = FakeRelease("ppma-v1.3.0")
    empty.publish([], ppma="1.3.0")
    waiting = installer(tmp_path, empty, installed="1.3.0")
    # The start asks GitHub nothing; the background pass after it does.
    waiting.reconcile(remote=False)
    assert empty.seen == []
    assert "alpha" in waiting.installed()
    waiting.reconcile()
    [row] = waiting.listing()
    assert row.installed
    assert not row.compatible
    assert "1.2.0" in (row.reason or "")
    assert str(tmp_path / "bridge" / "site" / "alpha") not in sys.path
    assert "alpha" not in names()

    # Once it has one, the next start installs that copy.
    new = FakeRelease("ppma-v1.3.0")
    body = "VERSION = '0.2.0'\n"
    new.publish([wheel(tmp_path / "new", "alpha", version="0.2.0", body=body)], ppma="1.3.0")
    upgraded = installer(tmp_path, new, installed="1.3.0")
    upgraded.reconcile()
    held = upgraded.installed()["alpha"]
    assert (held.version, held.ppma) == ("0.2.0", "1.3.0")
    assert "alpha" in names()


@pytest.mark.anyio
@pytest.mark.usefixtures("isolated")
async def test_routes_report_download_state_and_add_a_downloaded_connector(
    tmp_path: Path,
) -> None:
    release = FakeRelease("ppma-v1.2.0")
    release.publish([wheel(tmp_path / "built", "alpha")], ppma="1.2.0")
    service = BridgeService(tmp_path / "links.json", tmp_path / "native")
    host = create_host(service, KEY, installer=installer(tmp_path, release))
    headers = {"Authorization": f"Bearer {KEY}"}
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8787", transport=httpx.ASGITransport(app=host)
    ) as client:
        state = await client.get("/connectors/downloads", headers=headers)
        assert state.json() == {"state": "available", "release": "ppma-v1.2.0"}
        assert [r["source"] for r in (await client.get("/connectors", headers=headers)).json()] == [
            "download"
        ]
        added = await client.post("/connectors/alpha", headers=headers)
        assert added.status_code == 201
        assert added.json()["installed"] is True


@pytest.mark.usefixtures("isolated")
def test_an_index_naming_an_invalid_app_id_is_refused(tmp_path: Path) -> None:
    release = FakeRelease("ppma-v1.2.0")
    release.publish([wheel(tmp_path / "built", "alpha")], ppma="1.2.0")
    index = json.loads(release.assets[INDEX])
    index["connectors"][0]["app"] = "google-calendar"
    release.assets[INDEX] = json.dumps(index).encode()
    release.assets[SIGNATURE] = SIGNER.sign(release.assets[INDEX])
    added = installer(tmp_path, release)
    assert added.listing() == []
    assert added.downloads is not None
    assert added.downloads.status().state == "unverified"


def test_a_download_stops_at_its_time_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ppma_bridge import connector_download

    release = FakeRelease("ppma-v1.2.0")
    release.publish([wheel(tmp_path / "built", "alpha")], ppma="1.2.0")
    monkeypatch.setattr(connector_download, "FETCH_BUDGET_S", -1.0)
    got = downloads(tmp_path, release)
    assert got.status().state == "offline"
    assert release.seen == []
