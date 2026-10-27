"""Preview identifiers in the GUI (#344): an address link keeps its whole address."""

import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from ppma.api.gui import ASSETS

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")


def _run_js(tmp_path: Path, source: str) -> None:
    """Load the shipped ES modules without bundling or a browser."""
    shutil.copytree(ASSETS / "js", tmp_path / "js")
    (tmp_path / "package.json").write_text('{"type": "module"}\n', encoding="utf-8")
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=textwrap.dedent(source),
        text=True,
        capture_output=True,
        cwd=tmp_path,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result.stdout + "\n" + result.stderr


def test_a_preview_address_link_keeps_the_whole_address(tmp_path: Path) -> None:
    """`address:https://…` must link as the address, not as the "https" prefix of it."""
    _run_js(
        tmp_path,
        r"""
        import assert from "node:assert/strict";
        globalThis.window = { location: { search: "" } };
        const preview = await import("./js/preview.js");
        const linked = await preview.apps.link({address: "https://local.example:8443/suite"});
        assert.equal(linked.app_id, "https://local.example:8443/suite");
        const named = await preview.apps.link({candidate_id: "bridge:gcal"});
        assert.equal(named.app_id, "gcal");
        """,
    )
