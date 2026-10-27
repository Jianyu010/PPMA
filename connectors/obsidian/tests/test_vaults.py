"""Vaults change while the connector runs (#1702): from PPMA's *Vaults* through the pairing port,
a new one is scanned from the next poll, a removed one emits nothing more, and with writes the
manifest names the vaults selected now."""

from __future__ import annotations

import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from ppma_bridge.client import ContractClient
from ppma_bridge.sdk import AppRuntime
from ppma_bridge.sdk.pairing import NativePairing

from ppma_contracts.manifest import AppManifest
from ppma_obsidian import config
from ppma_obsidian.connector import Connector
from ppma_obsidian.main import build
from ppma_obsidian.manifest import APP, VERSION, manifest
from ppma_obsidian.scanner import Scanner
from ppma_obsidian.vaults import LABEL, VaultList, folders_router


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class FakePairing(NativePairing):
    """Records the manifests the list asks to send; ``linked`` is what it answers."""

    def __init__(self, *, linked: bool = True) -> None:  # no pairing state is needed
        self.manifests: list[AppManifest] = []
        self.linked = linked

    async def update_manifest(self, new: AppManifest) -> bool:
        self.manifests.append(new)
        return self.linked


def _vault(root: Path, *names: str) -> Path:
    root.mkdir(parents=True)
    for name in names:
        (root / f"{name}.md").write_text(f"# {name}\n", encoding="utf-8")
    return root


def _make(root: Path) -> Scanner:
    return Scanner(root, max_files=3)


@asynccontextmanager
async def _connector(
    tmp_path: Path, *roots: Path, allow_writes: bool = False
) -> AsyncIterator[tuple[AppRuntime, Connector]]:
    client = ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space="me",
        app=APP,
        app_version=VERSION,
        trust_env=False,
    )
    scanners = [_make(root) for root in roots]
    active = manifest(
        allow_writes=allow_writes, vaults=[(s.vault_id, s.root.name) for s in scanners]
    )
    runtime = AppRuntime(active, client, tmp_path / "data" / "app.db")
    try:
        yield runtime, Connector(runtime, scanners)
    finally:
        runtime.close()
        await client.aclose()


async def _poll(connector: Connector, times: int = 2) -> None:
    """A note is reported once it is seen unchanged on two polls."""
    for _ in range(times):
        await connector.sync_once()


def _queued(runtime: AppRuntime) -> list[tuple[str, str, str]]:
    """``(type, vault label, path)`` of every event in the outbox, in order."""
    with runtime.transaction() as conn:
        rows = conn.execute("SELECT payload FROM outbox ORDER BY rowid").fetchall()
    out = []
    for (raw,) in rows:
        message = json.loads(raw)
        out.append((message["type"], message["payload"]["vault_label"], message["payload"]["path"]))
    return out


@asynccontextmanager
async def _served(vaults: VaultList, guard: Any = None) -> AsyncIterator[httpx.AsyncClient]:
    server = FastAPI()
    server.include_router(folders_router(vaults, guard or (lambda: None)))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(server), base_url="http://test"
    ) as http:
        yield http


@pytest.mark.anyio
async def test_a_vault_added_from_ppma_is_scanned_and_a_removed_one_goes_quiet(
    tmp_path: Path,
) -> None:
    one, two = _vault(tmp_path / "one", "a"), _vault(tmp_path / "two", "b")
    data = tmp_path / "data"
    config.save_vaults(data, [one])
    async with _connector(tmp_path, one) as (runtime, connector):
        pairing = FakePairing()
        vaults = VaultList(data, connector, _make, pairing=pairing)
        await _poll(connector)
        assert _queued(runtime) == [("obsidian.note_observed", "one", "a.md")]

        assert await vaults.add(str(two)) == [str(one.resolve()), str(two.resolve())]
        assert config.load_vaults(data) == [one.resolve(), two.resolve()]
        assert set(connector.scanners) == {_make(one).vault_id, _make(two).vault_id}
        await _poll(connector)
        assert _queued(runtime)[-1] == ("obsidian.note_observed", "two", "b.md")
        assert pairing.manifests == []  # read-only: the manifest does not name vaults

        assert await vaults.remove(str(one)) == [str(two.resolve())]
        (one / "c.md").write_text("# c\n", encoding="utf-8")
        (two / "d.md").write_text("# d\n", encoding="utf-8")
        await _poll(connector, 3)
        types = _queued(runtime)[2:]
        assert ("obsidian.note_created", "two", "d.md") in types
        assert all(label != "one" for _, label, _ in types)  # nothing more from the removed vault
        assert connector.last_counts.keys() == {_make(two).vault_id}


@pytest.mark.anyio
async def test_an_add_whose_scanner_cannot_start_is_taken_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A vault saved but never scanned would mislead PPMA and could stop the next start (F8)."""
    one, two = _vault(tmp_path / "one", "a"), _vault(tmp_path / "two", "b")
    data = tmp_path / "data"
    config.save_vaults(data, [one])
    async with _connector(tmp_path, one) as (_, connector):
        vaults = VaultList(data, connector, _make)

        async def broken(scanner: Scanner) -> bool:
            raise RuntimeError("corrupt saved cursor")

        monkeypatch.setattr(connector, "add_scanner", broken)
        with pytest.raises(RuntimeError, match="corrupt"):
            await vaults.add(str(two))
        assert vaults.listed() == [str(one)]
        assert config.load_vaults(data) == [one]


@pytest.mark.anyio
async def test_a_vault_selected_again_resumes_its_cursor(tmp_path: Path) -> None:
    one, two = _vault(tmp_path / "one", "a"), _vault(tmp_path / "two", "b")
    data = tmp_path / "data"
    config.save_vaults(data, [one, two])
    async with _connector(tmp_path, one, two) as (runtime, connector):
        vaults = VaultList(data, connector, _make)
        await _poll(connector)
        assert len(_queued(runtime)) == 2
        await vaults.remove(str(one))
        await vaults.add(str(one))
        await _poll(connector)
        assert len(_queued(runtime)) == 2  # a.md is not observed twice


@pytest.mark.anyio
async def test_with_writes_the_manifest_names_the_vaults_selected_now(tmp_path: Path) -> None:
    one, two = _vault(tmp_path / "one", "a"), _vault(tmp_path / "two", "b")
    data = tmp_path / "data"
    config.save_vaults(data, [one])
    async with _connector(tmp_path, one, allow_writes=True) as (_, connector):
        pairing = FakePairing()
        vaults = VaultList(data, connector, _make, pairing=pairing, allow_writes=True)
        await vaults.add(str(two))
        (sent,) = pairing.manifests
        ids = [_make(one).vault_id, _make(two).vault_id]
        for tool in sent.tools:
            assert tool.input_schema["properties"]["vault_id"]["enum"] == ids
            assert "'two' = " + ids[1] in tool.description
        await vaults.remove(str(one))
        assert pairing.manifests[-1].tools[0].input_schema["properties"]["vault_id"]["enum"] == [
            ids[1]
        ]
        assert "vault_id" not in pairing.manifests[-1].tools[0].input_schema["required"]
        assert await vaults.add(str(two)) == [str(two.resolve())]  # already selected
        assert len(pairing.manifests) == 2  # nothing changed, nothing re-sent


@pytest.mark.anyio
async def test_the_last_vault_that_opens_stays_even_when_a_gone_one_is_listed(
    tmp_path: Path,
) -> None:
    """Removing the only scanned vault would leave a silent sensor (F5): 409, like the last."""
    one, gone = _vault(tmp_path / "one", "a"), _vault(tmp_path / "gone", "a")
    data = tmp_path / "data"
    config.save_vaults(data, [one, gone])
    (gone / "a.md").unlink()
    gone.rmdir()
    async with _connector(tmp_path, one) as (_, connector):  # as main._select builds it
        vaults = VaultList(data, connector, _make)
        assert vaults.listed() == [str(one), str(gone)]  # the gone one is listed, so removable
        with pytest.raises(config.VaultError, match="Keep at least one") as last:
            await vaults.remove(str(one))
        assert last.value.status == 409
        assert set(connector.scanners) == {_make(one).vault_id}
        assert await vaults.remove(str(gone)) == [str(one)]
        with pytest.raises(config.VaultError, match="Keep at least one"):
            await vaults.remove(str(one))


@pytest.mark.skipif(sys.platform.startswith("win"), reason="symlinks need privileges on Windows")
@pytest.mark.anyio
async def test_a_vault_saved_through_a_symlink_is_removed_by_that_spelling(
    tmp_path: Path,
) -> None:
    """The saved spelling and the scanner's resolved root carry different ids (F4): removing
    the listed spelling still stops the scanner, and the list shows the vault once."""
    one, target = _vault(tmp_path / "one", "a"), _vault(tmp_path / "target", "b")
    link = tmp_path / "link"
    link.symlink_to(target)
    data = tmp_path / "data"
    config.save_vaults(data, [one, link])
    async with _connector(tmp_path, one, link) as (_, connector):
        assert _make(link).vault_id == _make(target).vault_id  # the scanner resolved the link
        vaults = VaultList(data, connector, _make)
        assert vaults.listed() == [str(one), str(link)]  # not the target a second time
        assert await vaults.remove(str(link)) == [str(one)]
        assert set(connector.scanners) == {_make(one).vault_id}
        assert config.load_vaults(data) == [one]


@pytest.mark.anyio
async def test_the_pairing_port_lists_adds_and_removes_vaults(tmp_path: Path) -> None:
    one, two = _vault(tmp_path / "one", "a"), _vault(tmp_path / "two", "b")
    big = _vault(tmp_path / "big", "a", "b", "c", "d")
    data = tmp_path / "data"
    config.save_vaults(data, [one])
    async with _connector(tmp_path, one) as (_, connector):
        vaults = VaultList(data, connector, _make)
        async with _served(vaults) as http:
            listed = (await http.get("/_ppma/folders")).json()
            assert listed == {"label": LABEL, "folders": [str(one.resolve())]}
            added = await http.post("/_ppma/folders", json={"path": str(two)})
            assert added.status_code == 200
            assert added.json()["folders"] == [str(one.resolve()), str(two.resolve())]
            refused = await http.post("/_ppma/folders", json={"path": str(big)})
            assert refused.status_code == 422
            assert "exceeds the 3 Markdown-file limit" in refused.json()["detail"]
            missing = await http.post("/_ppma/folders", json={"path": str(tmp_path / "no")})
            assert (missing.status_code, "does not exist" in missing.json()["detail"]) == (
                422,
                True,
            )
            removed = await http.post("/_ppma/folders/remove", json={"path": str(one)})
            assert removed.json()["folders"] == [str(two.resolve())]
            unknown = await http.post("/_ppma/folders/remove", json={"path": "/x"})
            assert unknown.status_code == 404
            last = await http.post("/_ppma/folders/remove", json={"path": str(two)})
            assert last.status_code == 409
            assert (await http.post("/_ppma/folders", json={"path": ""})).status_code == 422
        assert [s.root for s in connector.scanners.values()] == [two.resolve()]


@pytest.mark.anyio
async def test_the_folders_routes_sit_behind_the_pairing_guard(tmp_path: Path) -> None:
    def guard() -> None:
        raise HTTPException(403, "Invalid pairing key")

    one = _vault(tmp_path / "one", "a")
    async with _connector(tmp_path, one) as (_, connector):
        vaults = VaultList(tmp_path / "data", connector, _make)
        async with _served(vaults, guard) as http:
            assert (await http.get("/_ppma/folders")).status_code == 403
            assert (await http.post("/_ppma/folders", json={"path": "/x"})).status_code == 403


@pytest.mark.anyio
async def test_build_serves_the_vaults_behind_the_real_pairing_key(tmp_path: Path) -> None:
    """The connector's app has the routes, and lists a vault built in directly (unsaved)."""
    one = _vault(tmp_path / "one", "a")
    app = build([_make(one)], tmp_path / "data", "http://127.0.0.1:8793", make_scanner=_make)
    try:
        assert app.state.vaults.pairing is app.state.pairing
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://127.0.0.1:8793"
        ) as http:
            assert (await http.get("/_ppma/folders")).status_code == 403
            listed = await http.get(
                "/_ppma/folders", headers={"X-PPMA-Pairing-Key": app.state.pairing.key}
            )
            assert listed.json() == {"label": LABEL, "folders": [str(one.resolve())]}
    finally:
        app.state.connector.runtime.close()
