"""PPMA's own GUI is served at ``/app/`` from the package, and ``/`` leads there (#286-#288)."""

import json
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



@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_model_disconnect_is_secondary_and_requires_confirmation() -> None:
    """Disconnect is not the primary action and never clears the model on one click."""
    client_module = (ASSETS / "js" / "client.js").as_uri()
    model_module = (ASSETS / "js" / "model.js").as_uri()
    script = """
      class TestNode {
        constructor(tag, value = null) {
          this.tag = tag;
          this.value = value;
          this.children = [];
          this.attrs = {};
          this.events = {};
        }
        setAttribute(name, value) { this.attrs[name] = value; }
        addEventListener(name, listener) { this.events[name] = listener; }
        append(child) { this.children.push(child); }
        replaceChildren() { this.children = []; }
        get textContent() {
          return this.value ?? this.children.map(child => child.textContent).join("");
        }
      }
      globalThis.Node = TestNode;
      globalThis.document = {
        createElement: tag => new TestNode(tag),
        createTextNode: value => new TestNode("#text", value),
      };
      globalThis.window = { location: { search: "" } };
      const saved = {
        slot: "main", kind: "openai", base_url: "https://example.test/v1",
        model: "test-model", has_api_key: true, status: "works",
      };
      const system1 = { slot: "system1", kind: null, status: "not_configured" };
      const updates = [];
      globalThis.fetch = async (path, options) => {
        if (path === "/_local/engines") {
          return new Response(JSON.stringify([saved, system1]), { status: 200 });
        }
        if (path === "/_local/engines/main" && options.method === "PUT") {
          updates.push(JSON.parse(options.body));
          return new Response(JSON.stringify({ ...saved, kind: null,
            has_api_key: false, status: "not_configured" }), { status: 200 });
        }
        throw new Error("unexpected call: " + options.method + " " + path);
      };
      const { setSetupToken } = await import(__CLIENT_MODULE__);
      setSetupToken("test-owner-token");
      const { renderModel } = await import(__MODEL_MODULE__);
      const root = new TestNode("root");
      renderModel(root);
      await new Promise(resolve => setImmediate(resolve));
      function flatten(node) {
        return [node, ...node.children.flatMap(flatten)];
      }
      function button(name) {
        return flatten(root).find(node =>
          node.tag === "button" && node.textContent === name
        );
      }
      const originalActions = Boolean(button("Save") && button("Test connection"));
      const disconnect = button("Disconnect");
      const quietClass = disconnect?.className === "link-btn model-disconnect";
      disconnect.events.click();
      const firstClickCalls = updates.length;
      const confirm = Boolean(button("Confirm disconnect"));
      const explanation = flatten(root).some(node =>
        node.tag === "p" && node.textContent.includes("saved API key")
      );
      button("Cancel").events.click();
      const cancelledWithoutChange = updates.length === 0
        && Boolean(button("Disconnect"))
        && !button("Confirm disconnect");
      button("Disconnect").events.click();
      button("Confirm disconnect").events.click();
      await new Promise(resolve => setImmediate(resolve));
      console.log(JSON.stringify({
        originalActions, quietClass, firstClickCalls, confirm, explanation,
        cancelledWithoutChange, finalCalls: updates.length,
        cleared: updates[0]?.kind === null,
        hiddenOnceDisconnected: !button("Disconnect"),
      }));
    """
    script = script.replace("__CLIENT_MODULE__", json.dumps(client_module))
    script = script.replace("__MODEL_MODULE__", json.dumps(model_module))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    observed = json.loads(result.stdout)
    assert observed == {
        "originalActions": True,
        "quietClass": True,
        "firstClickCalls": 0,
        "confirm": True,
        "explanation": True,
        "cancelledWithoutChange": True,
        "finalCalls": 1,
        "cleared": True,
        "hiddenOnceDisconnected": True,
    }
