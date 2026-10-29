"""The owner adds a shipped connector at runtime, and an upgrade brings it along (#543)."""

import importlib
import json
import shutil
import sys
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime
from importlib.metadata import entry_points
from pathlib import Path

import httpx
import pytest
from ppma_bridge import connector_download
from ppma_bridge.connector_install import GROUP, Installer
from ppma_bridge.host import create_host
from ppma_bridge.local import BridgeError
from ppma_bridge.models import AppLink, SavedLink
from ppma_bridge.service import BridgeService

KEY = "isolated-bridge-management-credential-" * 2


def wheel(
    offer: Path,
    app: str,
    *,
    version: str = "0.1.0",
    requires: tuple[str, ...] = ("pydantic>=2",),
    body: str = "",
    extra: dict[str, str] | None = None,
) -> Path:
    """A minimal pure-Python connector wheel with one ``ppma.connectors`` entry point."""
    module = f"ppma_test_{app}"
    dist = f"ppma_test_{app}-{version}.dist-info"
    offer.mkdir(parents=True, exist_ok=True)
    path = offer / f"ppma_test_{app}-{version}-py3-none-any.whl"
    metadata = f"Metadata-Version: 2.1\nName: ppma-test-{app}\nVersion: {version}\n"
    metadata += "".join(f"Requires-Dist: {item}\n" for item in requires)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{module}/__init__.py", body or f"VERSION = {version!r}\n")
        archive.writestr(f"{dist}/METADATA", metadata)
        archive.writestr(
            f"{dist}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
        )
        archive.writestr(f"{dist}/entry_points.txt", f"[{GROUP}]\n{app} = {module}:definition\n")
        archive.writestr(f"{dist}/RECORD", "")
        for name, text in (extra or {}).items():
            archive.writestr(name, text)
    return path


@pytest.fixture
def isolated(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Each test's sys.path changes and imported test connectors end with the test."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    yield
    for name in [name for name in sys.modules if name.startswith("ppma_test_")]:
        del sys.modules[name]
    importlib.invalidate_caches()


def names() -> set[str]:
    return {entry.name for entry in entry_points(group=GROUP)}


def test_an_installer_knows_a_nightlys_version_from_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a ``Downloads`` the installer read the wheel's metadata, which names the last
    stable release for a nightly; the record is what says which nightly it is (ADR-0021
    Amendment 19), so a connector downloaded for it is not taken for another version's."""
    record = tmp_path / "install.json"
    record.write_text(json.dumps({"channel": "nightly", "ref": "ppma-v1.2.3", "version": "1.2.3"}))
    monkeypatch.setattr(connector_download, "RECORD", record)
    monkeypatch.setattr(connector_download, "ppma_version", lambda: "1.2.0")
    assert Installer(tmp_path / "bridge", tmp_path / "offer").version == "1.2.3"


@pytest.mark.usefixtures("isolated")
def test_added_connector_is_importable_and_discovered_until_removed(tmp_path: Path) -> None:
    offer = tmp_path / "offer"
    wheel(offer, "alpha")
    installer = Installer(tmp_path / "bridge", offer)
    [row] = installer.listing()
    assert (row.app, row.installed, row.compatible) == ("alpha", False, True)
    assert "alpha" not in names()

    row = installer.install("alpha")
    assert row.installed
    assert row.installed_version == "0.1.0"
    assert "alpha" in names()
    assert importlib.import_module("ppma_test_alpha").VERSION == "0.1.0"
    # The tool environment is untouched: the copy lives under the Bridge's data directory.
    assert (tmp_path / "bridge" / "site" / "alpha" / "ppma_test_alpha" / "__init__.py").is_file()

    installer.remove("alpha")
    assert "alpha" not in names()
    assert not (tmp_path / "bridge" / "site" / "alpha").exists()
    assert installer.listing()[0].installed is False


@pytest.mark.usefixtures("isolated")
def test_a_connector_needing_what_ppma_lacks_is_offered_but_not_installed(tmp_path: Path) -> None:
    offer = tmp_path / "offer"
    wheel(offer, "beta", requires=("no-such-distribution-for-ppma>=1",))
    wheel(offer, "gamma", requires=("pydantic>=999",))
    installer = Installer(tmp_path / "bridge", offer)
    rows = {row.app: row for row in installer.listing()}
    assert not rows["beta"].compatible
    assert "no-such-distribution-for-ppma" in (rows["beta"].reason or "")
    assert not rows["gamma"].compatible
    with pytest.raises(BridgeError) as refused:
        installer.install("beta")
    assert refused.value.status == 409
    with pytest.raises(BridgeError) as unknown:
        installer.install("delta")
    assert unknown.value.status == 404


@pytest.mark.usefixtures("isolated")
def test_unsafe_or_ambiguous_wheels_are_not_offered(tmp_path: Path) -> None:
    offer = tmp_path / "offer"
    wheel(offer, "escape", extra={"../outside.py": "x = 1\n"})
    wheel(offer, "scripts", extra={"ppma_test_scripts-0.1.0.data/scripts/run": "#!/bin/sh\n"})
    (offer / "broken-0.1.0-py3-none-any.whl").write_bytes(b"not a zip")
    assert Installer(tmp_path / "bridge", offer).listing() == []


@pytest.mark.usefixtures("isolated")
def test_start_brings_added_connectors_to_the_new_versions_wheels(tmp_path: Path) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    wheel(old, "alpha", version="0.1.0")
    wheel(old, "omega", version="0.1.0")
    Installer(tmp_path / "bridge", old).install("alpha")
    Installer(tmp_path / "bridge", old).install("omega")
    (tmp_path / "bridge" / "site" / "stray").mkdir()

    # The upgrade's environment offers a newer alpha and no omega.
    wheel(new, "alpha", version="0.2.0", body="VERSION = '0.2.0'\n")
    upgraded = Installer(tmp_path / "bridge", new)
    upgraded.reconcile()
    rows = {row.app: row for row in upgraded.listing()}
    assert rows["alpha"].installed_version == "0.2.0"
    # No longer offered: the copy it has stays, so the owner's connector keeps working.
    assert rows["omega"].installed_version == "0.1.0"
    assert not (tmp_path / "bridge" / "site" / "stray").exists()
    assert {"alpha", "omega"} <= names()
    text = (tmp_path / "bridge" / "site" / "alpha" / "ppma_test_alpha" / "__init__.py").read_text()
    assert text == "VERSION = '0.2.0'\n"


@pytest.mark.usefixtures("isolated")
def test_a_copy_gone_missing_is_unpacked_again_on_start(tmp_path: Path) -> None:
    offer = tmp_path / "offer"
    wheel(offer, "alpha")
    installer = Installer(tmp_path / "bridge", offer)
    installer.install("alpha")
    shutil.rmtree(tmp_path / "bridge" / "site" / "alpha")
    installer.reconcile()
    assert (tmp_path / "bridge" / "site" / "alpha").is_dir()


@pytest.mark.anyio
@pytest.mark.usefixtures("isolated")
async def test_routes_add_list_and_refuse_removing_a_linked_connector(tmp_path: Path) -> None:
    offer = tmp_path / "offer"
    wheel(offer, "alpha")
    service = BridgeService(tmp_path / "links.json", tmp_path / "native")
    installer = Installer(tmp_path / "bridge", offer)
    host = create_host(service, KEY, installer=installer)
    headers = {"Authorization": f"Bearer {KEY}"}
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8787", transport=httpx.ASGITransport(app=host)
    ) as client:
        assert (await client.post("/connectors/alpha")).status_code == 401
        listed = await client.get("/connectors", headers=headers)
        assert listed.status_code == 200
        assert listed.headers["cache-control"] == "no-store"
        assert [row["installed"] for row in listed.json()] == [False]
        added = await client.post("/connectors/alpha", headers=headers)
        assert added.status_code == 201
        assert added.json()["installed"] is True
        assert (await client.post("/connectors/nope", headers=headers)).status_code == 404
        assert (await client.post("/connectors/Bad%20Id", headers=headers)).status_code == 422

        service.store.links["alpha"] = SavedLink(
            link=AppLink(
                app_id="alpha",
                name="Alpha",
                kind="connector",
                shares=[],
                contract_version="0.6.0",
                linked_at=datetime.now(UTC),
            ),
            address="http://127.0.0.1:9",
            ppma_url="http://127.0.0.1:8765",
            space="me",
        )
        refused = await client.delete("/connectors/alpha", headers=headers)
        assert refused.status_code == 409
        assert "Unlink" in refused.json()["detail"]
        assert "alpha" in names()

        del service.store.links["alpha"]
        assert (await client.delete("/connectors/alpha", headers=headers)).status_code == 204
        assert "alpha" not in names()
        assert (await client.delete("/connectors/alpha", headers=headers)).status_code == 404


@pytest.mark.anyio
async def test_a_host_without_an_installer_has_no_connector_routes(tmp_path: Path) -> None:
    host = create_host(BridgeService(tmp_path / "links.json", tmp_path / "native"), KEY)
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8787", transport=httpx.ASGITransport(app=host)
    ) as client:
        response = await client.get("/connectors", headers={"Authorization": f"Bearer {KEY}"})
        assert response.status_code == 404
