"""PPMA's own GUI is served at ``/app/`` from the package, and ``/`` leads there (#286-#288)."""

import re
import shutil
import subprocess

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ppma.api.gui import ASSETS, mount_gui


def _client() -> TestClient:
    app = FastAPI()
    mount_gui(app)
    return TestClient(app)


def test_root_redirects_to_the_app() -> None:
    response = _client().get("/", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "/app/"


def test_index_and_every_module_it_loads_are_served() -> None:
    client = _client()
    index = client.get("/app/")
    assert index.status_code == 200
    assert "<title>PPMA</title>" in index.text
    for asset in ("styles.css", "icon.svg", "js/main.js"):
        assert client.get(f"/app/{asset}").status_code == 200, asset


def test_every_relative_import_resolves() -> None:
    # No bundler: a typo in an import path would only show as a blank window.
    for module in (ASSETS / "js").glob("*.js"):
        for target in re.findall(r'from "(\./[^"]+)"', module.read_text(encoding="utf-8")):
            assert (module.parent / target).is_file(), f"{module.name} imports missing {target}"


def test_the_gui_only_talks_to_its_own_origin() -> None:
    # The page is served with connect-src 'self'; keep the source honest about that too.
    for module in (ASSETS / "js").glob("*.js"):
        text = module.read_text(encoding="utf-8")
        assert not re.search(r"fetch\(\s*[\"'`]https?://", text), module.name
        assert not re.search(r"EventSource\(\s*[\"'`]https?://", text), module.name


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to parse the modules")
def test_every_module_parses_as_an_es_module() -> None:
    # No bundler, so nothing else parses these before a user opens the window.
    for module in sorted((ASSETS / "js").glob("*.js")):
        result = subprocess.run(
            ["node", "--check", "--input-type=module"],
            input=module.read_text(encoding="utf-8"),
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, f"{module.name}: {result.stderr}"
