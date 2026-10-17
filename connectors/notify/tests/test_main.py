"""Smoke test for ``build``: the pairing routes mount and the lifespan starts and stops cleanly."""

from __future__ import annotations

from pathlib import Path

import pytest
from ppma_notify.main import build

pytestmark = pytest.mark.anyio


async def test_build_mounts_pairing_and_runs_lifespan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PPMA_NATIVE_DIR", str(tmp_path / "native"))
    app = build(tmp_path / "data", "http://127.0.0.1:8790", dialogs=False)
    async with app.router.lifespan_context(app):
        pairing = app.state.pairing
        assert pairing.connection is None
        paths = {route.path for route in pairing.router().routes}
        assert "/_ppma/descriptor" in paths
        assert (tmp_path / "native" / "notify.json").exists()
    assert not (tmp_path / "native" / "notify.json").exists()
