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


def test_model_gui_removes_disconnect_and_keeps_original_controls() -> None:
    model = (ASSETS / "js" / "model.js").read_text(encoding="utf-8")
    assert "Confirm disconnect" not in model
    assert '"Disconnect"' not in model
    assert '"Save"' in model
    assert '"Test connection"' in model
    assert "Include a System-1 model" in model
    assert "window.setInterval(tick, 1000)" in model
    assert "data-engine-status" in model
    assert "label.textContent" in model
    assert "statusPill(view, slot)" in model
    assert "Connected" in model
    assert "Disconnected" in model


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_model_gui_live_status_refresh_does_not_redraw_inputs() -> None:
    """At 1 Hz the GUI changes status labels, not unsaved editor fields."""
    model = (ASSETS / "js" / "model.js").as_uri()
    client = (ASSETS / "js" / "client.js").as_uri()
    script = """
      class TestNode {
        constructor(tag, text = null) {
          this.tag = tag; this.text = text; this.children = [];
          this.events = {}; this.attrs = {}; this.isConnected = true;
        }
        setAttribute(k, v) { this.attrs[k] = v; }
        addEventListener(name, cb) { this.events[name] = cb; }
        append(child) { this.children.push(child); }
        replaceChildren() { this.children = []; }
        closest() { return null; }
        querySelector(query) {
          if (query === ".engine-status-label")
            return this.flatten().find(n => n.className === "engine-status-label") || null;
          const slot = query.match(/main|system1/)?.[0];
          return this.flatten().find(n => n.attrs["data-engine-status"] === slot) || null;
        }
        flatten() { return [this, ...this.children.flatMap(n =>
          typeof n.flatten === "function" ? n.flatten() : [])]; }
        set textContent(value) { this.text = value; this.children = []; }
        get textContent() { return this.text ?? this.children.map(c => c.textContent).join(""); }
      }
      globalThis.Node = TestNode;
      globalThis.document = { createElement: tag => new TestNode(tag),
        createTextNode: text => new TestNode("text", text) };
      globalThis.window = { location: { search: "" },
        setInterval: fn => { globalThis.tick = fn; return 1; },
        clearInterval: () => {} };
      const original = {slot:"main",kind:"openai",base_url:"https://model.test/v1",
        model:"test",has_api_key:true,status:"works"};
      let reads=0;
      globalThis.fetch = async (url) => {
        if (url !== "/_local/engines" && url !== "/_local/engines/health")
          throw new Error("Unexpected URL: " + url);
        reads++;
        const main = reads === 1 ? original : {...original,status:"failing"};
        return new Response(JSON.stringify([main, {slot:"system1",kind:null,
          status:"not_configured"}]), {status:200});
      };
      const {setSetupToken} = await import(__CLIENT__);
      setSetupToken("test-owner-token");
      const {renderModel} = await import(__MODEL__);
      const root = new TestNode("root");
      renderModel(root);
      await new Promise(r => setImmediate(r));
      const input = root.flatten().find(n => n.tag === "input" && n.attrs.name === "model");
      const initial = root.querySelector('[data-engine-status="main"]')?.textContent;
      await globalThis.tick();
      const current = root.querySelector('[data-engine-status="main"]')?.textContent;
      console.log(JSON.stringify({initial, current, sameInput:
        root.flatten().includes(input), noDisconnect: !root.flatten().some(n =>
        n.tag === "button" && n.textContent === "Disconnect"), reads}));
    """.replace("__CLIENT__", json.dumps(client)).replace("__MODEL__", json.dumps(model))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    observed = json.loads(result.stdout)
    assert observed == {
        "initial": "Connected",
        "current": "Disconnected",
        "sameInput": True,
        "noDisconnect": True,
        "reads": 2,
    }


def test_model_clear_is_an_explicit_select_and_save_not_disconnect() -> None:
    model = (ASSETS / "js" / "model.js").read_text(encoding="utf-8")
    assert "Not configured (remove saved model)" in model
    assert "remove this model and its saved API key" in model
    assert "if (kind === null) return { kind: null };" in model
    assert '"Disconnect"' not in model
    assert "isDirty(slot)" in model
    assert "Save changes before testing" in model


def test_dirty_field_immediately_disables_test_without_redrawing_gui() -> None:
    model = (ASSETS / "js" / "model.js").read_text(encoding="utf-8")
    assert '"data-engine-test": slot' in model
    assert "refreshTestAvailability(slot);" in model
    assert "button.disabled = " in model
    assert "if (isDirty(slot)) {" in model  # click handler also fails closed


def test_engine_preview_cannot_claim_successful_save_or_test() -> None:
    """A missing owner token/backend must never silently persist a fake model."""
    client = (ASSETS / "js" / "client.js").read_text(encoding="utf-8")
    model = (ASSETS / "js" / "model.js").read_text(encoding="utf-8")
    assert 'if (sources.engines.mode === "preview") await engines.list();' in client
    assert 'if (sources.engines.mode !== "live") {' in client
    assert 'return call("PUT", `/_local/engines/${slot}`, change);' in client
    assert 'return call("POST", `/_local/engines/${slot}/test`);' in client
    assert "preview.engines.update(slot, change)" not in client
    assert "preview.engines.test(slot)" not in client
    assert "PPMA is not ready to save model settings" in model
    assert 'error.message.includes("Unable to save engine settings or OS keychain")' in model


def test_model_setup_never_asks_for_ppma_owner_credentials() -> None:
    """Owner authentication belongs to the desktop shell, not the model form."""
    model = (ASSETS / "js" / "model.js").read_text(encoding="utf-8")
    for forbidden in (
        "Local PPMA setup token",
        "Connect using a local setup token",
        "Connect to local PPMA",
        "Paste the local setup token",
        "hasSetupToken",
        "setSetupToken",
        "tokenDraft",
        "Valid local setup token required",
    ):
        assert forbidden not in model
    assert "Base URL" in model
    assert "API key" in model
    assert "Model" in model
    assert "Test connection" in model
    assert "PPMA is not ready to save model settings" in model
    assert "if (pollTimer !== null) window.clearInterval(pollTimer);" in model


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_model_setup_recovers_automatically_and_saves_real_engine() -> None:
    """Browser never shows owner auth; desktop supplies it invisibly over IPC."""
    model = (ASSETS / "js" / "model.js").as_uri()
    client = (ASSETS / "js" / "client.js").as_uri()
    script = """
      class TestNode {
        constructor(tag, text = null) {
          this.tag = tag; this.text = text; this.children = [];
          this.events = {}; this.attrs = {}; this.isConnected = true;
        }
        setAttribute(k, v) { this.attrs[k] = v; }
        addEventListener(name, cb) { this.events[name] = cb; }
        append(child) { this.children.push(child); }
        replaceChildren() { this.children = []; }
        closest() { return null; }
        querySelector(q) {
          if (q.startsWith('[data-engine-test=')) {
            const slot = q.match(/main|system1/)?.[0];
            return this.flatten().find(n => n.attrs["data-engine-test"] === slot) ?? null;
          }
          const slot = q.match(/main|system1/)?.[0];
          return this.flatten().find(n => n.attrs["data-engine-status"] === slot) ?? null;
        }
        flatten() { return [this, ...this.children.flatMap(n =>
          typeof n.flatten === "function" ? n.flatten() : [])]; }
        set textContent(value) { this.text = value; this.children = []; }
        get textContent() { return this.text ?? this.children.map(c => c.textContent).join(""); }
      }
      globalThis.Node = TestNode;
      globalThis.document = {
        createElement: tag => new TestNode(tag),
        createTextNode: text => new TestNode("text", text),
      };
      let intervals = 0, clears = 0;
      globalThis.window = {
        location: {search: ""},
        setInterval: () => { intervals++; return intervals; },
        clearInterval: () => { clears++; },
      };
      const unsaved = { base_url: "https://models.test/v1", model: "chosen-model" };
      const saved = { slot: "main", kind: "openai", ...unsaved,
        has_api_key: true, status: "untested" };
      const empty = [{slot: "main",kind:null,status:"not_configured"},
        {slot:"system1",kind:null,status:"not_configured"}];
      const requests = [];
      globalThis.fetch = async (url, options) => {
        const token = options.headers["X-PPMA-Setup-Token"];
        requests.push({url, method:options.method, token});
        if (token !== "desktop-internal-secret") {
          return new Response(JSON.stringify({detail:"Valid local setup token required"}),
            {status:401});
        }
        if (url === "/_local/engines")
          return new Response(JSON.stringify(empty), {status:200});
        if (url === "/_local/engines/main" && options.method === "PUT") {
          const payload = JSON.parse(options.body);
          if (payload.api_key !== "provider-test-key" ||
              payload.model !== "chosen-model") throw new Error("Lost unsaved form input");
          return new Response(JSON.stringify(saved), {status:200});
        }
        if (url === "/_local/engines/main/test")
          return new Response(JSON.stringify({...saved,status:"works"}), {status:200});
        throw new Error("Unexpected path " + url);
      };
      const {setSetupToken} = await import(__CLIENT__);
      const {renderModel} = await import(__MODEL__);
      const root = new TestNode("root");
      const stop = renderModel(root);
      await new Promise(resolve => setImmediate(resolve));
      const buttons = () => root.flatten().filter(n => n.tag === "button");
      const button = text => buttons().find(n => n.textContent.includes(text));
      const field = name => root.flatten().find(n =>
        n.tag === "input" && n.attrs.name === name);
      const noOwnerControls = !root.flatten().some(n =>
        n.textContent?.includes("setup token") || n.textContent?.includes("owner credential"));
      root.flatten().find(n => n.tag === "select").events.change({
        target:{value:"openai"}});
      field("base_url").events.input({target:{value:unsaved.base_url}});
      field("model").events.input({target:{value:unsaved.model}});
      field("api_key").events.input({target:{value:"provider-test-key"}});
      await button("Save").events.click();
      const noFakeSave = !root.flatten().some(n =>
        n.textContent === "Saved. Test the connection to be sure it works.");
      const errorsNotLeaked = !root.flatten().some(n =>
        n.textContent?.includes("setup token"));
      // Simulate the desktop shell automatically supplying its credential.
      setSetupToken("desktop-internal-secret");
      await button("Save").events.click();
      const preserved = field("model")?.attrs.value === unsaved.model
        && field("base_url")?.attrs.value === unsaved.base_url;
      const testEnabled = !("disabled" in button("Test connection").attrs);
      await button("Test connection").events.click();
      const success = root.flatten().some(n =>
        n.textContent === "Connected. PPMA can think with this model.");
      stop();
      console.log(JSON.stringify({
        noOwnerControls, noFakeSave, errorsNotLeaked, preserved, testEnabled,
        success, intervals, clears,
        methods: requests.map(r => r.method).filter(m => m !== "GET")
      }));
    """.replace("__CLIENT__", json.dumps(client)).replace("__MODEL__", json.dumps(model))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "noOwnerControls": True,
        "noFakeSave": True,
        "errorsNotLeaked": True,
        "preserved": True,
        "testEnabled": True,
        "success": True,
        "intervals": 1,
        "clears": 1,
        "methods": ["PUT", "POST"],
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_unsaved_api_selection_hides_previous_cli_health_and_keeps_key_on_failed_save() -> None:
    """#482: a stale CLI login failure is not a selected API health result."""
    model = (ASSETS / "js" / "model.js").as_uri()
    client = (ASSETS / "js" / "client.js").as_uri()
    script = """
      class TestNode {
        constructor(tag, text = null) {
          this.tag = tag; this.text = text; this.children = [];
          this.events = {}; this.attrs = {}; this.isConnected = true;
        }
        setAttribute(k, v) { this.attrs[k] = v; }
        addEventListener(k, fn) { this.events[k] = fn; }
        append(c) { this.children.push(c); }
        replaceChildren() { this.children = []; }
        closest() { return null; }
        querySelector(selector) {
          const slot = selector.match(/main|system1/)?.[0];
          const field = selector.startsWith('[data-engine-http-toggle')
            ? "data-engine-http-toggle" : "data-engine-status";
          return this.flatten().find(n => n.attrs[field] === slot) || null;
        }
        flatten() { return [this, ...this.children.flatMap(n =>
          typeof n.flatten === "function" ? n.flatten() : [])]; }
        set textContent(v) { this.text = v; this.children = []; }
        get textContent() { return this.text ?? this.children.map(c => c.textContent).join(""); }
      }
      globalThis.Node = TestNode;
      globalThis.document = {
        createElement: tag => new TestNode(tag),
        createTextNode: text => new TestNode("text", text),
      };
      let tick;
      globalThis.window = {
        location: {search:""},
        setInterval: fn => { tick = fn; return 1; },
        clearInterval: () => {},
      };
      const saved = {
        slot: "main", kind: "claude-code", status: "failing",
        detail: "CLI login check unavailable or timed out", has_api_key: false,
      };
      let puts = 0;
      let lastRequest;
      globalThis.fetch = async (url, options = {}) => {
        if (url === "/_local/engines" || url === "/_local/engines/health") {
          return new Response(JSON.stringify([
            saved, {slot: "system1", kind: null, status: "not_configured"},
          ]), {status: 200});
        }
        if (url === "/_local/engines/main" && options.method === "PUT") {
          puts++;
          lastRequest = JSON.parse(options.body);
          return new Response(JSON.stringify({
            detail:"Unable to save engine settings or OS keychain credential",
          }), {status:503});
        }
        throw new Error("Unexpected request: " + url);
      };
      const {setSetupToken} = await import(__CLIENT__);
      setSetupToken("synthetic-test-token");
      const {renderModel} = await import(__MODEL__);
      const root = new TestNode("root");
      renderModel(root);
      await new Promise(r => setImmediate(r));
      const find = (tag, predicate = () => true) =>
        root.flatten().find(n => n.tag === tag && predicate(n));
      const select = find("select", n => n.attrs.id === "main-kind");
      select.events.change({target:{value:"openai"}});
      const before = root.textContent;
      const pill = root.querySelector('[data-engine-status="main"]').textContent;
      for (const [name, value] of [
        ["base_url", "https://api.example.test/v1"],
        ["model", "synthetic-test-model"],
        ["api_key", "synthetic-not-a-real-key"],
      ]) {
        find("input", n => n.attrs.name === name).events.input({target:{value}});
      }
      await tick();
      const afterPoll = root.textContent;
      const save = find("button", n => n.textContent === "Save");
      await save.events.click();
      const afterSave = root.textContent;
      const keyInput = find("input", n => n.attrs.name === "api_key");
      const modelInput = find("input", n => n.attrs.name === "model");
      const testButton = find("button", n => n.textContent === "Test connection");
      console.log(JSON.stringify({
        pill, before, afterPoll, afterSave, key: keyInput.attrs.value,
        model: modelInput.attrs.value, testDisabled: "disabled" in testButton.attrs,
        allowHttp: lastRequest?.allow_insecure_http, puts,
      }));
    """.replace("__CLIENT__", json.dumps(client)).replace("__MODEL__", json.dumps(model))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    observed = json.loads(result.stdout)
    assert observed["pill"] == "Not saved"
    for stage in ("before", "afterPoll", "afterSave"):
        assert "CLI login check" not in observed[stage]
        assert "Not saved" in observed[stage]
    assert "PPMA couldn't save your model settings" in observed["afterSave"]
    assert observed["key"] == "synthetic-not-a-real-key"
    assert observed["model"] == "synthetic-test-model"
    assert observed["testDisabled"]
    assert observed["puts"] == 1
    assert observed["allowHttp"] is False
