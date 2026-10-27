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


def test_the_model_page_lists_the_dispatch_agents() -> None:
    """#855: the engines area lists the dispatch roster beside the Main agent."""
    model = (ASSETS / "js" / "model.js").read_text(encoding="utf-8")
    for text in (
        "Dispatch agents",
        "PPMA chooses the model and reasoning effort for each task.",
        "No dispatch agent checked in: tasks PPMA hands off get a text-only answer from the "
        "main agent.",
    ):
        assert text in model, text
    client = (ASSETS / "js" / "client.js").read_text(encoding="utf-8")
    assert "/_local/engines/dispatch" in client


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


def test_the_model_page_offers_a_jiuwenswarm_gateway_and_demands_attestation() -> None:
    """#807: the A2A backend is a delegated agent, and Save waits for its attestation."""
    model = (ASSETS / "js" / "model.js").read_text(encoding="utf-8")
    for text in (
        'label: "JiuwenSwarm (A2A)"',
        't("A2A endpoint")',
        '"data-engine-a2a-attest"',
        "change.a2a_attested",
        'change.kind === "jiuwenswarm-a2a"',
        "The A2A endpoint and the deployment attestation are both needed.",
    ):
        assert text in model, text
    usage = (ASSETS / "js" / "usage.js").read_text(encoding="utf-8")
    assert '"jiuwenswarm-a2a"' in usage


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
      root.flatten().find(n => n.tag === "button" && n.textContent === "Update").events.click();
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


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_model_gui_reloads_the_dispatch_roster_when_an_engine_changes() -> None:
    """#934: the roster must be re-read after an engine change, so no stale row is offered.

    The settings page loads the dispatch roster once. When the owner changes an engine (Save
    dispatches ``ppma:engines-changed``), a row for the old engine can outlive it; ticking it
    then sends an id the backend has already stopped accepting (``Unknown dispatch agent``).
    The page must refresh the roster, never offer a checkbox for an id the backend would reject.
    """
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
        contains() { return false; }
        querySelector() { return null; }
        flatten() { return [this, ...this.children.flatMap(n =>
          typeof n.flatten === "function" ? n.flatten() : [])]; }
        set textContent(value) { this.text = value; this.children = []; }
        get textContent() { return this.text ?? this.children.map(c => c.textContent).join(""); }
      }
      globalThis.Node = TestNode;
      globalThis.document = { createElement: tag => new TestNode(tag),
        createTextNode: text => new TestNode("text", text), activeElement: null };
      const handlers = {};
      globalThis.window = { location: { search: "" },
        setInterval: () => 1, clearInterval: () => {},
        addEventListener: (name, cb) => { handlers[name] = cb; },
        removeEventListener: name => { delete handlers[name]; } };
      let dispatchReads = 0;
      globalThis.fetch = async (url, options = {}) => {
        if (url === "/_local/engines") return new Response(JSON.stringify([
          {slot:"main",kind:"openai",base_url:"https://model.test/v1",model:"m",
           has_api_key:true,status:"works",detail:null,trust:"cloud",cleared:[],
           trust_source:"default"},
          {slot:"system1",kind:null,status:"not_configured",trust:"cloud",cleared:[],
           trust_source:"default"},
        ]), {status:200});
        if (url === "/_local/engines/dispatch") {
          dispatchReads++;
          return new Response(JSON.stringify(dispatchReads === 1
            ? [{id:"main",kind:"openai",available:true,checked_in:false,detail:null,
                workspace:false}]
            : [{id:"claude-code",kind:"claude-code",available:true,checked_in:false,
                detail:null,workspace:true}]), {status:200});
        }
        if (url === "/_local/engines/health") return new Response("[]", {status:200});
        throw new Error("Unexpected request: " + url);
      };
      const {setSetupToken} = await import(__CLIENT__);
      setSetupToken("test-owner-token");
      const {renderModel} = await import(__MODEL__);
      const root = new TestNode("root");
      renderModel(root);
      await new Promise(r => setImmediate(r));
      const agents = () => root.flatten().filter(n => n.tag === "input" &&
        "data-dispatch-agent" in n.attrs).map(n => n.attrs["data-dispatch-agent"]);
      const before = agents();
      // A Save on the settings page announces the engine change; the roster must be re-read.
      handlers["ppma:engines-changed"]?.();
      await new Promise(r => setImmediate(r));
      await new Promise(r => setImmediate(r));
      console.log(JSON.stringify({before, after: agents(),
        listened: "ppma:engines-changed" in handlers, dispatchReads}));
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
    assert observed["before"] == ["main"]
    assert observed["listened"] is True
    assert observed["after"] == ["claude-code"]
    assert observed["dispatchReads"] == 2


def test_model_clear_is_an_explicit_select_and_save_not_disconnect() -> None:
    model = (ASSETS / "js" / "model.js").read_text(encoding="utf-8")
    # #1344: removing the model keeps its saved settings; erasing them is a confirmed choice.
    assert "Not configured (keep saved settings)" in model
    assert "PPMA keeps its settings and API key" in model
    assert "values.forget ? { kind: null, forget: true } : { kind: null }" in model
    assert "Also forget every saved model and its API key" in model
    assert "if (change.forget && !window.confirm?.(" in model
    assert '"Disconnect"' not in model
    assert "isDirty(slot)" in model
    assert "You can test these settings before saving them." in model


def test_dirty_field_allows_unsaved_probe_without_redrawing_gui() -> None:
    model = (ASSETS / "js" / "model.js").read_text(encoding="utf-8")
    assert '"data-engine-test": slot' in model
    assert "refreshTestAvailability(slot);" in model
    assert "button.disabled = state.busy !== null || !isTestable(slot);" in model
    assert "if (isDirty(slot)) {" in model
    assert "engines.probe(slot, change)" in model


def test_engine_preview_cannot_claim_successful_save_or_test() -> None:
    """A missing owner token/backend must never silently persist a fake model."""
    client = (ASSETS / "js" / "client.js").read_text(encoding="utf-8")
    model = (ASSETS / "js" / "model.js").read_text(encoding="utf-8")
    assert 'if (sources.engines.mode === "preview") await engines.list();' in client
    assert 'if (sources.engines.mode !== "live") {' in client
    assert 'return call("PUT", `/_local/engines/${slot}`, change).then(enginesChanged);' in client
    assert 'return call("POST", `/_local/engines/${slot}/test`).then(enginesChanged);' in client
    assert 'return call("POST", `/_local/engines/${slot}/probe`, change);' in client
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
      // Exact labels first: the card also offers "Save as new connection" (#1464).
      const button = text => buttons().find(n => n.textContent === text)
        ?? buttons().find(n => n.textContent.includes(text));
      const field = name => root.flatten().find(n =>
        n.tag === "input" && n.attrs.name === name);
      const noOwnerControls = !root.flatten().some(n =>
        n.textContent?.includes("setup token") || n.textContent?.includes("owner credential"));
      // The backend picker, not the saved-connections dropdown that sits above the summary (#1464).
      root.flatten().find(n => n.tag === "select" && n.attrs.id === "main-kind").events.change({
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
      // A successful save flips the slot to a read-only summary of what was stored.
      const preserved = root.textContent.includes(unsaved.model)
        && root.textContent.includes(unsaved.base_url)
        && !field("model") && !field("base_url") && !field("api_key");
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
def test_model_can_probe_current_form_without_saving_or_swapping_engine() -> None:
    """#476: Test connection is available before Save with a complete draft."""
    model = (ASSETS / "js" / "model.js").as_uri()
    client = (ASSETS / "js" / "client.js").as_uri()
    script = """
      class TestNode {
        constructor(tag, text = null) {
          this.tag = tag; this.text = text; this.children = []; this.attrs = {};
          this.events = {}; this.isConnected = true;
        }
        setAttribute(k, v) {
          this.attrs[k] = v;
          if (k === "hidden") this.hidden = true;
        }
        set disabled(v) { if (v) this.attrs.disabled = ""; else delete this.attrs.disabled; }
        get disabled() { return "disabled" in this.attrs; }
        addEventListener(k, fn) { this.events[k] = fn; }
        append(c) { c.parent = this; this.children.push(c); }
        replaceChildren() { this.children = []; }
        remove() {
          if (this.parent) this.parent.children = this.parent.children.filter(c => c !== this);
        }
        closest() { return null; }
        matches(q) {
          const slot = q.match(/main|system1/)?.[0];
          if (q.startsWith('[data-engine-message'))
            return this.attrs["data-engine-message"] === slot;
          if (q.startsWith('[data-engine-detail')) return this.attrs["data-engine-detail"] === slot;
          return false;
        }
        querySelector(q) {
          if (q === ".engine-status-label")
            return this.flatten().find(n => n.className === "engine-status-label") ?? null;
          const slot = q.match(/main|system1/)?.[0];
          const field = q.startsWith('[data-engine-test') ? "data-engine-test" :
            q.startsWith('[data-engine-message') ? "data-engine-message" :
            q.startsWith('[data-engine-detail') ? "data-engine-detail" :
            "data-engine-status";
          return this.flatten().find(n => n.attrs[field] === slot) ?? null;
        }
        flatten() { return [this, ...this.children.flatMap(n =>
          typeof n.flatten === "function" ? n.flatten() : [])]; }
        set textContent(value) { this.text = value; this.children = []; }
        get textContent() {
          return this.text ?? this.children.map(c => c.textContent).join("");
        }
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
      const initial = [
        {slot:"main",kind:"claude-code",status:"failing",
         detail:"CLI login check unavailable or timed out"},
        {slot:"system1",kind:null,status:"not_configured"},
      ];
      const calls = [];
      const windowsDetail = "Windows CLI isolation is unavailable";
      globalThis.fetch = async (url, options = {}) => {
        const method = options.method ?? "GET";
        const body = options.body ? JSON.parse(options.body) : null;
        calls.push({url, method, body});
        if (url === "/_local/engines" || url === "/_local/engines/health")
          return new Response(JSON.stringify(initial), {status:200});
        if (url === "/_local/engines/main/probe")
          return new Response(JSON.stringify({
            slot:"main",kind:"openai",status:"works",model:body.model,
            base_url:body.base_url,has_api_key:true,
          }), {status:200});
        if (url === "/_local/engines/main/test")
          return new Response(JSON.stringify({
            slot:"main",kind:"claude-code",status:"failing",detail:windowsDetail,
          }), {status:200});
        throw new Error("Unexpected endpoint: " + url);
      };
      const {setSetupToken} = await import(__CLIENT__);
      setSetupToken("test-owner-token");
      const {renderModel} = await import(__MODEL__);
      const root = new TestNode("root");
      renderModel(root);
      await new Promise(r => setImmediate(r));
      const find = (tag, cond = () => true) =>
        root.flatten().find(n => n.tag === tag && cond(n));
      find("button", n => n.textContent === "Update").events.click();
      find("select").events.change({target:{value:"openai"}});
      const button = () => root.querySelector('[data-engine-test="main"]');
      const disabledBefore = "disabled" in button().attrs;
      const values = [
        ["base_url","https://gateway.example/v1"],
        ["api_key","synthetic-test-value"],
        ["model","draft-model"],
      ];
      for (const [name,value] of values) {
        find("input", n => n.attrs.name === name).events.input({target:{value}});
      }
      const enabledAfter = !("disabled" in button().attrs);
      await button().events.click();
      const previewMessage = root.textContent.includes("Connection works. Click Save");
      await tick();
      const retainedMessage = root.textContent.includes("Connection works. Click Save");
      const keyRetained = find("input", n => n.attrs.name === "api_key").attrs.value
        === "synthetic-test-value";
      // Editing after a successful preview must invalidate the previous result.
      find("input", n => n.attrs.name === "model").events.input({
        target:{value:"different-draft-model"}
      });
      const messageAfterEdit = root.textContent.includes("Connection works. Click Save");
      const badgeAfterEdit = root.querySelector('[data-engine-status="main"]').textContent;
      const writes = calls.filter(c => c.method === "PUT").length;
      const probe = calls.find(c => c.url.endsWith("/probe"));
      // F1: editing a *saved*, green API without selecting another kind must
      // immediately mark it Not saved, without redrawing or losing focus.
      initial[0] = {
        slot:"main",kind:"openai",status:"works",base_url:"https://saved.example/v1",
        model:"saved-model",has_api_key:true,detail:"Old saved diagnostic",
      };
      const another = new TestNode("root");
      renderModel(another);
      await new Promise(r => setImmediate(r));
      another.flatten().find(n => n.tag === "button" && n.textContent === "Update").events.click();
      const savedBadge = another.querySelector('[data-engine-status="main"]').textContent;
      const savedInput = another.flatten().find(n => n.tag === "input"
        && n.attrs.name === "model");
      savedInput.events.input({target:{value:"edited-model"}});
      const editedBadge = another.querySelector('[data-engine-status="main"]').textContent;
      const preservedInput = another.flatten().includes(savedInput);
      const hiddenOldDetail = another.querySelector('[data-engine-detail="main"]').hidden;
      // #800: a saved CLI test returns the same diagnostic as its persisted EngineView.
      // It must render once; do not obscure the Disconnected status or the test button.
      initial[0] = {slot:"main",kind:"claude-code",status:"failing",detail:windowsDetail};
      const windows = new TestNode("root");
      renderModel(windows);
      await new Promise(r => setImmediate(r));
      const visibleErrors = () => windows.flatten().filter(n =>
        (n.attrs["data-engine-detail"] === "main" ||
         n.attrs["data-engine-message"] === "main") &&
        !n.hidden && n.textContent.includes(windowsDetail)).length;
      const beforeCount = visibleErrors();
      const windowsTest = windows.querySelector('[data-engine-test="main"]');
      const windowsTestEnabled = !windowsTest.disabled;
      await windowsTest.events.click();
      const afterCount = visibleErrors();
      const detailStillInDom = !!windows.querySelector('[data-engine-detail="main"]');
      // #780: a saved slot is read-only until Update reopens its fields.
      windows.flatten().find(n => n.tag === "button" && n.textContent === "Update").events.click();
      const windowsModel = windows.flatten().find(n => n.tag === "input"
        && n.attrs.name === "model");
      windowsModel.events.input({target:{value:"new-model"}});
      const afterEditCount = visibleErrors();
      windowsModel.events.input({target:{value:""}});
      const afterRevertCount = visibleErrors();
      const windowsBadge = windows.querySelector('[data-engine-status="main"]').textContent;
      // F3: a changed health status clears the operation message. Its updated saved detail
      // must replace the hidden duplicate without needing a full redraw.
      await windows.querySelector('[data-engine-test="main"]').events.click();
      const secondTestCount = visibleErrors();
      initial[0] = {slot:"main",kind:"claude-code",status:"untested",
                    detail:"New health diagnostic"};
      await tick();
      const polledDetail = windows.querySelector('[data-engine-detail="main"]');
      const pollRestoresDetail = polledDetail.hidden === false
        && polledDetail.textContent === "New health diagnostic";
      const pollClearsMessage = !windows.querySelector('[data-engine-message="main"]');
      // F4: status can be unchanged while details change; an edit can overlap the poll.
      initial[0] = {slot:"main",kind:"claude-code",status:"untested",
                    detail:"Same-status updated detail"};
      await tick();
      const sameStatusUpdated = polledDetail.textContent === "Same-status updated detail";
      const latestModel = windows.flatten().find(n => n.tag === "input"
        && n.attrs.name === "model");
      latestModel.events.input({target:{value:"unsaved-model"}});
      initial[0] = {slot:"main",kind:"claude-code",status:"failing",
                    detail:"Changed during edit"};
      await tick();
      const hiddenDuringEdit = polledDetail.hidden === true
        && polledDetail.textContent === "Changed during edit";
      latestModel.events.input({target:{value:""}});
      const freshAfterRevert = polledDetail.hidden === false
        && polledDetail.textContent === "Changed during edit";
      // F7: refreshing saved settings while a same-provider model edit is unsaved must
      // retain a hidden detail node, so poll + revert can restore current diagnostics.
      latestModel.events.input({target:{value:"pending-redraw"}});
      const refreshControl = windows.flatten().find(n => n.tag === "button"
        && n.textContent === "Refresh saved settings");
      await refreshControl.events.click();
      await new Promise(r => setImmediate(r));
      const redrawnDetail = windows.querySelector('[data-engine-detail="main"]');
      const dormantDuringRedraw = redrawnDetail?.hidden === true;
      initial[0] = {slot:"main",kind:"claude-code",status:"failing",
                    detail:"Health changed after refresh"};
      await tick();
      const latestAfterRedraw = redrawnDetail?.textContent === "Health changed after refresh"
        && redrawnDetail.hidden === true;
      const refreshedModel = windows.flatten().find(n => n.tag === "input"
        && n.attrs.name === "model");
      refreshedModel.events.input({target:{value:""}});
      const restoredAfterRedraw = redrawnDetail?.hidden === false
        && redrawnDetail.textContent === "Health changed after refresh";
      // F6: a configured model starts without detail, then gains one through a health poll.
      initial[0] = {slot:"main",kind:"claude-code",status:"works",detail:null};
      const noDetailInitially = new TestNode("root");
      renderModel(noDetailInitially);
      await new Promise(r => setImmediate(r));
      const newDetail = noDetailInitially.querySelector('[data-engine-detail="main"]');
      const preparedForFirstError = newDetail?.hidden === true;
      initial[0] = {slot:"main",kind:"claude-code",status:"failing",
                    detail:"New failure after startup"};
      await tick();
      const firstErrorAppears = newDetail?.hidden === false
        && newDetail.textContent === "New failure after startup";
      const testCalls = calls.filter(c => c.url === "/_local/engines/main/test").length;
      console.log(JSON.stringify({
        disabledBefore, enabledAfter, previewMessage, retainedMessage,
        keyRetained, messageAfterEdit, badgeAfterEdit, writes,
        savedBadge, editedBadge, preservedInput, hiddenOldDetail,
        beforeCount, afterCount, afterEditCount, afterRevertCount, secondTestCount,
        pollRestoresDetail, pollClearsMessage, sameStatusUpdated,
        hiddenDuringEdit, freshAfterRevert, dormantDuringRedraw, latestAfterRedraw,
        restoredAfterRedraw, preparedForFirstError, firstErrorAppears,
        detailStillInDom, windowsTestEnabled, windowsBadge, testCalls,
        probe:probe?.body, requests:calls.length,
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
    found = json.loads(result.stdout)
    assert found["disabledBefore"]
    assert found["enabledAfter"]
    assert found["previewMessage"]
    assert found["retainedMessage"]
    assert found["keyRetained"]
    assert not found["messageAfterEdit"]
    assert found["badgeAfterEdit"] == "Not saved"
    assert found["savedBadge"] == "Connected"
    assert found["editedBadge"] == "Not saved"
    assert found["preservedInput"]
    assert found["hiddenOldDetail"]
    assert found["beforeCount"] == 1
    assert found["afterCount"] == 1
    assert found["afterEditCount"] == 0
    assert found["afterRevertCount"] == 1
    assert found["detailStillInDom"]
    assert found["secondTestCount"] == 1
    assert found["pollRestoresDetail"]
    assert found["pollClearsMessage"]
    assert found["sameStatusUpdated"]
    assert found["hiddenDuringEdit"]
    assert found["freshAfterRevert"]
    assert found["dormantDuringRedraw"]
    assert found["latestAfterRedraw"]
    assert found["restoredAfterRedraw"]
    assert found["preparedForFirstError"]
    assert found["firstErrorAppears"]
    assert found["windowsTestEnabled"]
    assert found["windowsBadge"] == "Disconnected"
    assert found["testCalls"] == 2
    assert found["writes"] == 0
    assert found["probe"] == {
        "kind": "openai",
        "base_url": "https://gateway.example/v1",
        "model": "draft-model",
        "allow_insecure_http": False,
        "api_key": "synthetic-test-value",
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
        set disabled(v) { if (v) this.attrs.disabled = ""; else delete this.attrs.disabled; }
        get disabled() { return "disabled" in this.attrs; }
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
      find("button", n => n.textContent === "Update").events.click();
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
      const httpToggle = find("input", n => n.attrs["data-engine-http-toggle"] === "main");
      console.log(JSON.stringify({
        pill, before, afterPoll, afterSave, httpDisabled: httpToggle.disabled,
        key: keyInput.attrs.value,
        model: modelInput.attrs.value, testEnabled: !("disabled" in testButton.attrs),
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
    assert observed["testEnabled"]
    assert observed["puts"] == 1
    assert observed["allowHttp"] is False
    assert observed["httpDisabled"] is True


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_cli_model_choice_round_trips_from_editor_to_engine_settings() -> None:
    """#677: changing a CLI kind clears its old model; editing persists the new one."""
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
          if (query === '[data-engine-refresh]')
            return this.flatten().find(n => n.attrs["data-engine-refresh"] === "") ?? null;
          const key = query.match(/data-engine-(test|status|detail|message)/)?.[0];
          const slot = query.match(/main|system1/)?.[0];
          return this.flatten().find(n => n.attrs[key] === slot) ?? null;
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
      globalThis.window = {
        location: { search: "" },
        setInterval: () => 1, clearInterval: () => {},
      };
      const initial = {slot:"main",kind:"claude-code",model:"previous-model",status:"works"};
      const blank = {slot:"system1",kind:null,status:"not_configured"};
      let payload = null;
      globalThis.fetch = async (url, options) => {
        if (url === "/_local/engines") return new Response(
          JSON.stringify([initial, blank]), {status:200});
        if (url === "/_local/engines/main" && options.method === "PUT") {
          payload = JSON.parse(options.body);
          return new Response(
            JSON.stringify({...initial,...payload,status:"untested"}), {status:200});
        }
        throw new Error("Unexpected request: " + url);
      };
      const {setSetupToken} = await import(__CLIENT__);
      setSetupToken("owner-token");
      const {renderModel} = await import(__MODEL__);
      const root = new TestNode("root");
      renderModel(root);
      await new Promise(r => setImmediate(r));
      root.flatten().find(n => n.tag === "button" && n.textContent === "Update").events.click();
      const first = root.flatten().find(n => n.tag === "input" && n.attrs.name === "model");
      const originallySaved = first?.attrs.value;
      const provider = root.flatten().find(n => n.tag === "select" && n.attrs.id === "main-kind");
      provider.events.change({target:{value:"codex"}});
      const input = root.flatten().find(n => n.tag === "input" && n.attrs.name === "model");
      const afterSwitch = input?.attrs.value;
      input.value = "cheaper-test-model";
      input.events.input({target:input});
      const save = root.flatten().find(n => n.tag === "button" && n.textContent === "Save");
      await save.events.click();
      console.log(JSON.stringify({originallySaved,afterSwitch,payload}));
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
        "originallySaved": "previous-model",
        "afterSwitch": "",
        "payload": {"kind": "codex", "model": "cheaper-test-model", "session": "same"},
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_usage_session_total_and_retrigger_multiple_are_pure() -> None:
    """#779: session = cumulative minus the session baseline; total = cumulative."""
    usage = (ASSETS / "js" / "usage.js").as_uri()
    client = (ASSETS / "js" / "client.js").as_uri()
    script = """
      const stored = new Map();
      globalThis.window = { location: { search: "" },
        localStorage: {
          getItem: (k) => stored.get(k) ?? null, setItem: (k, v) => stored.set(k, v) },
        dispatchEvent: () => {} };
      const {usageCounters, shouldWarn, acknowledgedMultipleFor, formatTokenCount,
        backendSettingsChanged, beginUsageSession} = await import(__USAGE__);
      const observed = {};
      const counters = usageCounters({tokens: 30000, calls: 12}, {tokens: 25000, calls: 10});
      observed.sessionTokens = counters.session.tokens;
      observed.sessionCalls = counters.session.calls;
      observed.totalTokens = counters.total.tokens;
      observed.totalCalls = counters.total.calls;
      const restart = usageCounters({tokens: 5, calls: 1}, {tokens: 25000, calls: 10});
      observed.restartSessionTokens = restart.session.tokens;
      observed.restartTotalTokens = restart.total.tokens;
      observed.unknown = usageCounters({tokens: null}, null);
      // #838 F8: a session begun with the call count unknown cannot count its calls.
      observed.unknownBaseCalls = usageCounters(
        {tokens: 30000, calls: 12}, {tokens: 25000, calls: null}).session.calls;
      beginUsageSession(25000, null);
      observed.storedUnknownCalls = stored.get("ppma:usage-session:v1");
      // A save before the first poll never takes zero as the baseline: it waits for the counts.
      beginUsageSession(null, null);
      observed.pendingBaseline = stored.get("ppma:usage-session:v1");
      observed.warnAt = shouldWarn(10000, 10000, 0);
      observed.silentAfterDismiss = shouldWarn(10000, 10000, 1);
      observed.warnAt2x = shouldWarn(10000, 20000, 1);
      observed.silentAt2x = shouldWarn(10000, 20000, 2);
      observed.warnAt3x = shouldWarn(10000, 30000, 2);
      observed.offNever = shouldWarn(0, 999999, 0);
      observed.ackAt = acknowledgedMultipleFor(10000, 25000);
      observed.format20k = formatTokenCount(20000);
      observed.format100k = formatTokenCount(100000);
      observed.sameSettings = backendSettingsChanged(
        {kind: "claude-code", model: "a"}, {kind: "claude-code", model: "a"});
      observed.changedModel = backendSettingsChanged(
        {kind: "claude-code", model: "a"}, {kind: "claude-code", model: "b"});
      observed.changedKind = backendSettingsChanged(
        {kind: "claude-code", model: "a"}, {kind: "codex", model: "a"});
      observed.changedUrl = backendSettingsChanged(
        {kind: "openai", base_url: "https://a", model: "m"},
        {kind: "openai", base_url: "https://b", model: "m"});
      observed.blankEqualsNull = backendSettingsChanged(
        {kind: "claude-code", model: ""}, {kind: "claude-code", model: null});
      console.log(JSON.stringify(observed));
    """.replace("__CLIENT__", json.dumps(client)).replace("__USAGE__", json.dumps(usage))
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
        "sessionTokens": 5000,
        "sessionCalls": 2,
        "totalTokens": 30000,
        "totalCalls": 12,
        "restartSessionTokens": 5,
        "restartTotalTokens": 5,
        "unknown": None,
        "unknownBaseCalls": None,
        "storedUnknownCalls": '{"tokens":25000,"calls":null}',
        "pendingBaseline": '{"pending":true}',
        "warnAt": True,
        "silentAfterDismiss": False,
        "warnAt2x": True,
        "silentAt2x": False,
        "warnAt3x": True,
        "offNever": False,
        "ackAt": 2,
        "format20k": "20k",
        "format100k": "100k",
        "sameSettings": False,
        "changedModel": True,
        "changedKind": True,
        "changedUrl": True,
        "blankEqualsNull": False,
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_usage_cache_split_parsing_clamp_and_billable_warning_are_pure() -> None:
    """#677: cached input splits off; the threshold applies to billable-equivalent tokens."""
    usage = (ASSETS / "js" / "usage.js").as_uri()
    client = (ASSETS / "js" / "client.js").as_uri()
    script = """
      const stored = new Map();
      globalThis.window = { location: { search: "" },
        localStorage: {
          getItem: (k) => stored.get(k) ?? null, setItem: (k, v) => stored.set(k, v) },
        dispatchEvent: () => {} };
      const {completedLiveTokenSplit, completedLiveCacheRead, completedLiveCacheUnreportedRead,
        completedLiveTokens, uncachedInput, billableTokens, formatCompact, usageCounters,
        shouldWarn, beginUsageSession} = await import(__USAGE__);
      const observed = {};
      const tally = {live: {calls: 12, input_tokens: 30000, output_tokens: 5000,
        cache_read_tokens: 25000, cache_write_tokens: 400,
        cache_unreported: {read: 2, write: 0}}};
      observed.split = completedLiveTokenSplit(tally);
      observed.cacheRead = completedLiveCacheRead(tally);
      observed.unreported = completedLiveCacheUnreportedRead(tally);
      observed.tokens = completedLiveTokens(tally);
      // An older backend without the cache fields: everything it can report still parses.
      observed.olderBackend = [
        completedLiveCacheRead({live: {calls: 1, input_tokens: 10, output_tokens: 0}}),
        completedLiveCacheUnreportedRead({live: {calls: 1}}),
        completedLiveTokenSplit(null)];
      // The clamp: cache reads above the input (a session baseline's difference) never go
      // negative; an unknown cache count counts the whole input as new (conservative).
      observed.clamped = uncachedInput(5000, 9000);
      observed.unknownCache = uncachedInput(5000, null);
      observed.billable = billableTokens(30000, 5000, 25000);
      observed.compact = [formatCompact(340000), formatCompact(1200000),
        formatCompact(20000), formatCompact(1500), formatCompact(990), formatCompact(0),
        formatCompact(999950), formatCompact(999), formatCompact(999999999),
        formatCompact(950000), formatCompact(950), formatCompact(1950)];
      // A session with per-field counts on both sides splits; the warning sees only the
      // billable-equivalent part.
      const counters = usageCounters(
        {tokens: 35000, calls: 12, input: 30000, output: 5000, cache_read: 25000,
         unreported_read: 2},
        {tokens: 30000, calls: 10, input: 26000, output: 4000, cache_read: 22000});
      observed.session = counters.session;
      observed.totalUncached = counters.total.uncached;
      observed.totalSplit = counters.total.split;
      observed.noWarnOnCachedGrowth = shouldWarn(20000, counters.session.billable, 0);
      // An old tokens-only baseline: the session's split is unknown, so its billable count
      // falls back to the session's tokens (conservative); the total still splits.
      const legacy = usageCounters(
        {tokens: 35000, calls: 12, input: 30000, output: 5000, cache_read: 25000},
        {tokens: 30000, calls: 10});
      observed.legacySession = legacy.session;
      observed.legacyTotalSplit = legacy.total.split;
      // #838 F1 on the new fields: a regressed cache count is a restart; the session counts
      // from the restart and splits again.
      const restart = usageCounters(
        {tokens: 40000, calls: 12, input: 30000, output: 10000, cache_read: 5000},
        {tokens: 30000, calls: 10, input: 25000, output: 5000, cache_read: 20000});
      observed.restartSession = restart.session;
      // beginUsageSession() with the counts object stores the per-field baseline; a bare
      // number keeps a tokens-only baseline (its split stays unknown).
      beginUsageSession({tokens: 35000, calls: 12, input: 30000, output: 5000,
        cache_read: 25000, unreported_read: 2});
      observed.storedFull = stored.get("ppma:usage-session:v1");
      beginUsageSession(35000, 12);
      observed.storedTokensOnly = stored.get("ppma:usage-session:v1");
      console.log(JSON.stringify(observed));
    """.replace("__CLIENT__", json.dumps(client)).replace("__USAGE__", json.dumps(usage))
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
        "split": {"input": 30000, "output": 5000},
        "cacheRead": 25000,
        "unreported": 2,
        "tokens": 35000,
        "olderBackend": [None, None, None],
        "clamped": 0,
        "unknownCache": 5000,
        "billable": 10000,
        "compact": [
            "340k",
            "1.2M",
            "20k",
            "1.5k",
            "990",
            "0",
            "1M",
            "999",
            "1B",
            "950k",
            "950",
            "2k",
        ],
        "session": {
            "tokens": 5000,
            "calls": 2,
            "input": 4000,
            "output": 1000,
            "cache_read": 3000,
            "uncached": 1000,
            "billable": 2000,
            "split": True,
        },
        "totalUncached": 5000,
        "totalSplit": True,
        "noWarnOnCachedGrowth": False,
        "legacySession": {
            "tokens": 5000,
            "calls": 2,
            "input": None,
            "output": None,
            "cache_read": None,
            "uncached": None,
            "billable": 5000,
            "split": False,
        },
        "legacyTotalSplit": True,
        "restartSession": {
            "tokens": 40000,
            "calls": 12,
            "input": 30000,
            "output": 10000,
            "cache_read": 5000,
            "uncached": 25000,
            "billable": 35000,
            "split": True,
        },
        "storedFull": '{"tokens":35000,"calls":12,"input":30000,"output":5000,"cache_read":25000}',
        "storedTokensOnly": '{"tokens":35000,"calls":12}',
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_model_draft_survives_actual_settings_refresh() -> None:
    """#682/#684: a real reload must keep a locally edited CLI model."""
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
        append(child) { this.children.push(child); }
        replaceChildren() { this.children = []; }
        closest() { return null; }
        querySelector(query) {
          if (query === '[data-engine-refresh]')
            return this.flatten().find(n => n.attrs["data-engine-refresh"] === "") ?? null;
          const key = query.match(/data-engine-(test|status|detail|message)/)?.[0];
          const slot = query.match(/main|system1/)?.[0];
          return this.flatten().find(n => n.attrs[key] === slot) ?? null;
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
      globalThis.window = {location: {search:""},
        setInterval: () => 1, clearInterval: () => {}};
      let serverModel = "saved-before";
      let payload = null;
      globalThis.fetch = async (url, options) => {
        if (url === "/_local/engines" && options.method === "GET")
          return new Response(JSON.stringify([
            {slot:"main", kind:"claude-code", model:serverModel, status:"works"},
            {slot:"system1", kind:null, status:"not_configured"},
          ]), {status:200});
        if (url === "/_local/engines/main" && options.method === "PUT") {
          payload = JSON.parse(options.body);
          return new Response(JSON.stringify({slot:"main", status:"untested",
            ...payload}), {status:200});
        }
        throw new Error("Unexpected request: " + url);
      };
      const {setSetupToken} = await import(__CLIENT__);
      setSetupToken("owner");
      const {renderModel} = await import(__MODEL__);
      const root = new TestNode("root");
      renderModel(root);
      const settle = () => new Promise(r => setImmediate(r));
      await settle();
      const find = (tag, predicate = () => true) =>
        root.flatten().find(n => n.tag === tag && predicate(n));
      find("button", n => n.textContent === "Update").events.click();
      const before = find("input", n => n.attrs.name === "model").attrs.value;
      find("input", n => n.attrs.name === "model")
        .events.input({target:{value:"unsaved-draft-model"}});
      serverModel = "new-server-value";
      find("button", n => n.attrs["data-engine-refresh"] === "")
        .events.click();
      await settle();
      const preserved = find("input", n => n.attrs.name === "model").attrs.value;
      await find("button", n => n.textContent === "Save").events.click();
      console.log(JSON.stringify({before, preserved, payload}));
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
        "before": "saved-before",
        "preserved": "unsaved-draft-model",
        "payload": {"kind": "claude-code", "model": "unsaved-draft-model"},
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_usage_display_and_dismissible_warning_track_the_session() -> None:
    """#779: the fixed display always shows; the warning dismisses and returns only at 2x, 3x, …"""
    usage = (ASSETS / "js" / "usage.js").as_uri()
    client = (ASSETS / "js" / "client.js").as_uri()
    script = """
      class TestNode {
        constructor(tag, text = null) {
          this.tag = tag; this.text = text; this.children = [];
          this.events = {}; this.attrs = {};
        }
        setAttribute(key, value) { this.attrs[key] = value; }
        get className() { return this.attrs.class ?? ""; }
        set className(value) { this.attrs.class = value; }
        addEventListener(name, callback) { this.events[name] = callback; }
        append(node) { this.children.push(node); }
        replaceChildren() { this.children = []; }
        flatten() { return [this, ...this.children.flatMap(node =>
          typeof node.flatten === "function" ? node.flatten() : [])]; }
        set textContent(value) { this.text = value; this.children = []; }
        get textContent() { return (this.text ?? "") +
          this.children.map(child => child.textContent).join(""); }
      }
      globalThis.Node = TestNode;
      globalThis.document = { createElement: tag => new TestNode(tag),
        createTextNode: text => new TestNode("text", text) };
      const stored = new Map();
      const listeners = new Map();
      const timers = new Map();
      let nextTimer = 1;
      globalThis.window = {
        location: { search: "" },
        localStorage: {
          getItem: key => stored.get(key) ?? null,
          setItem: (key, value) => stored.set(key, value),
        },
        addEventListener: (name, callback) => listeners.set(name, callback),
        removeEventListener: name => listeners.delete(name),
        dispatchEvent: event => listeners.get(event.type)?.(),
        setTimeout: (fn, ms) => { const id = nextTimer++; timers.set(id, {fn, ms}); return id; },
        clearTimeout: id => timers.delete(id),
      };
      let total = 25000, calls = 4, reads = 0, fail = false;
      globalThis.fetch = async (url, options) => {
        if (url !== "/_local/status?space=me" || options.method !== "GET" ||
            options.headers["X-PPMA-Setup-Token"] !== "owner")
          throw new Error("unexpected request: " + url);
        reads++;
        if (fail) throw new TypeError("network down");
        return new Response(JSON.stringify({inference: {live: {
          calls, input_tokens: total, output_tokens: 0,
        }}}), {status: 200});
      };
      const tick = ms => {
        const found = [...timers].find(([, entry]) => entry.ms === ms);
        if (!found) throw new Error("missing timeout " + ms);
        timers.delete(found[0]);
        return found[1].fn();
      };
      const {setSetupToken} = await import(__CLIENT__);
      setSetupToken("owner");
      const {renderUsage, setUsageThreshold, beginUsageSession} = await import(__USAGE__);
      const display = new TestNode("div");
      const warning = new TestNode("div");
      const settle = async () => {
        for (let i = 0; i < 3; i++) await new Promise(r => setImmediate(r));
      };
      const stop = renderUsage({display, warning});
      await settle();
      const shown = warning.textContent.includes(
        "Usage warning: billable token usage (uncached input + output, cached excluded) " +
        "passed threshold of 20k");
      const showsDisplay = display.textContent.includes("Session") &&
        display.textContent.includes("Total") &&
        display.textContent.includes((25000).toLocaleString());
      warning.flatten().find(n =>
        n.attrs["aria-label"] === "Dismiss usage warning").events.click();
      const dismissed = warning.children.length === 0 && display.children.length > 0;
      await tick(30000);
      await settle();
      const stillDismissed = warning.children.length === 0;
      total = 40000;
      await tick(30000);
      await settle();
      const at2x = warning.textContent.includes("Usage warning");
      warning.flatten().find(n =>
        n.attrs["aria-label"] === "Dismiss usage warning").events.click();
      total = 60000;
      await tick(30000);
      await settle();
      const at3x = warning.textContent.includes("Usage warning");
      setUsageThreshold(0);
      const off = warning.children.length === 0 && display.children.length > 0;
      setUsageThreshold(20000);
      beginUsageSession(total); // a new session resets the count and acknowledgement
      const newSession = warning.children.length === 0;
      total = 80000;
      await tick(30000);
      await settle();
      const warnAgain = warning.textContent.includes(
        "Usage warning: billable token usage (uncached input + output, cached excluded) " +
        "passed threshold of 20k");
      // #838 F1: dismissed, then PPMA restarts (counters below the baseline): the new session's
      // first threshold warns again.
      warning.flatten().find(n =>
        n.attrs["aria-label"] === "Dismiss usage warning").events.click();
      total = 21000; calls = 1;
      await tick(30000);
      await settle();
      const warnsAfterRestart = warning.textContent.includes("Usage warning");
      // #838 F3: a failed read keeps the last counts, marked not current.
      fail = true;
      await tick(30000);
      await settle();
      const keptOnFailure = display.textContent.includes((21000).toLocaleString())
        && display.textContent.includes("Not current") && display.attrs["data-stale"] === "true";
      // #838 F4: an unknown call count is left out, never shown as 0.
      fail = false; calls = undefined;
      await tick(30000);
      await settle();
      const noCalls = !display.textContent.includes("calls")
        && !display.textContent.includes("Not current");
      stop();
      console.log(JSON.stringify({shown, showsDisplay, dismissed, stillDismissed,
        at2x, at3x, off, newSession, warnAgain, warnsAfterRestart, keptOnFailure, noCalls,
        reads}));
    """.replace("__CLIENT__", json.dumps(client)).replace("__USAGE__", json.dumps(usage))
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
        "shown": True,
        "showsDisplay": True,
        "dismissed": True,
        "stillDismissed": True,
        "at2x": True,
        "at3x": True,
        "off": True,
        "newSession": True,
        "warnAgain": True,
        "warnsAfterRestart": True,
        "keptOnFailure": True,
        "noCalls": True,
        "reads": 8,
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_usage_display_splits_cached_input_and_warns_on_billable_only() -> None:
    """#677: rows split new/cached/out; unreported asks get a note; the warning is billable."""
    usage = (ASSETS / "js" / "usage.js").as_uri()
    client = (ASSETS / "js" / "client.js").as_uri()
    script = """
      class TestNode {
        constructor(tag, text = null) {
          this.tag = tag; this.text = text; this.children = [];
          this.events = {}; this.attrs = {};
        }
        setAttribute(key, value) { this.attrs[key] = value; }
        get className() { return this.attrs.class ?? ""; }
        set className(value) { this.attrs.class = value; }
        addEventListener(name, callback) { this.events[name] = callback; }
        append(node) { this.children.push(node); }
        replaceChildren() { this.children = []; }
        flatten() { return [this, ...this.children.flatMap(node =>
          typeof node.flatten === "function" ? node.flatten() : [])]; }
        set textContent(value) { this.text = value; this.children = []; }
        get textContent() { return (this.text ?? "") +
          this.children.map(child => child.textContent).join(""); }
      }
      globalThis.Node = TestNode;
      globalThis.document = { createElement: tag => new TestNode(tag),
        createTextNode: text => new TestNode("text", text) };
      const stored = new Map();
      const listeners = new Map();
      const timers = new Map();
      let nextTimer = 1;
      globalThis.window = {
        location: { search: "" },
        localStorage: {
          getItem: key => stored.get(key) ?? null,
          setItem: (key, value) => stored.set(key, value),
        },
        addEventListener: (name, callback) => listeners.set(name, callback),
        removeEventListener: name => listeners.delete(name),
        dispatchEvent: event => listeners.get(event.type)?.(),
        setTimeout: (fn, ms) => { const id = nextTimer++; timers.set(id, {fn, ms}); return id; },
        clearTimeout: id => timers.delete(id),
      };
      // Cache-heavy tallies: most of the input is cached, so the old single total scared
      // the owner (#677) while the billable part stays small.
      let live = {calls: 4, input_tokens: 350000, output_tokens: 2000,
        cache_read_tokens: 340000, cache_unreported: {read: 3, write: 0}};
      let reads = 0;
      globalThis.fetch = async (url, options) => {
        if (url !== "/_local/status?space=me" || options.method !== "GET" ||
            options.headers["X-PPMA-Setup-Token"] !== "owner")
          throw new Error("unexpected request: " + url);
        reads++;
        return new Response(JSON.stringify({inference: {live}}), {status: 200});
      };
      const tick = ms => {
        const found = [...timers].find(([, entry]) => entry.ms === ms);
        if (!found) throw new Error("missing timeout " + ms);
        timers.delete(found[0]);
        return found[1].fn();
      };
      const {setSetupToken} = await import(__CLIENT__);
      setSetupToken("owner");
      const {renderUsage, beginUsageSession, setUsageThreshold} = await import(__USAGE__);
      const display = new TestNode("div");
      const warning = new TestNode("div");
      const settle = async () => {
        for (let i = 0; i < 3; i++) await new Promise(r => setImmediate(r));
      };
      const loc = (n) => n.toLocaleString();
      const stop = renderUsage({display, warning});
      await settle();
      const splitShown = display.textContent.includes(
        `10k new · 340k cached · 2k out · ${loc(4)} calls`);
      // The owner's compact dock keeps numeric rows; detailed cache accounting stays in status.
      const noteShown = !display.textContent.includes("Cache use not reported");
      const cacheNoteShown = !display.textContent.includes(
        "Cached input is read from the provider's prompt cache")
        && !display.flatten().some(node => node.attrs.title !== undefined);
      // 352,000 tokens but only 12,000 billable: no warning at the 20k threshold.
      const silentWhileCached = warning.children.length === 0;
      // Billable input crosses the threshold: output grows past it.
      live = {...live, output_tokens: 25000};
      await tick(30000);
      await settle();
      const warnedOnBillable = warning.textContent.includes(
        "Usage warning: billable token usage (uncached input + output, cached excluded) " +
        "passed threshold of 20k");
      warning.flatten().find(n =>
        n.attrs["aria-label"] === "Dismiss usage warning").events.click();
      // A saved Backend change begins the session at the current per-field counts, so the
      // session row splits from there (the production path: model.js calls this bare).
      beginUsageSession();
      const storedFull = stored.get("ppma:usage-session:v1");
      live = {calls: 5, input_tokens: 360000, output_tokens: 25000,
        cache_read_tokens: 350000, cache_unreported: {read: 3, write: 0}};
      await tick(30000);
      await settle();
      const sessionFromBaseline =
        display.textContent.includes(`0 new · 10k cached · 0 out · ${loc(1)} calls`)
        && display.textContent.includes(`10k new · 350k cached · 25k out · ${loc(5)} calls`)
        && warning.children.length === 0;
      // An old tokens-only baseline (an older browser): the session keeps the single total
      // until the next session begins; the total still splits. The unknown split counts the
      // whole session as uncached, so the warning fires on the session's tokens.
      beginUsageSession(385000);
      live = {calls: 6, input_tokens: 390000, output_tokens: 25000,
        cache_read_tokens: 380000, cache_unreported: {read: 3, write: 0}};
      await tick(30000);
      await settle();
      const legacySession =
        display.textContent.includes(`${loc(30000)} tokens · ${loc(1)} calls`)
        && display.textContent.includes(`10k new · 380k cached · 25k out · ${loc(6)} calls`)
        && warning.textContent.includes("Usage warning: billable token usage");
      setUsageThreshold(0);
      // An older backend without the cache fields: both rows fall back to today's single
      // total, the note and the tooltip go, and nothing crashes.
      live = {calls: 7, input_tokens: 420000, output_tokens: 30000};
      await tick(30000);
      await settle();
      const fellBack =
        display.textContent.includes(`${loc(65000)} tokens · ${loc(2)} calls`)
        && display.textContent.includes(`${loc(450000)} tokens · ${loc(7)} calls`)
        && !display.textContent.includes("new ·")
        && !display.textContent.includes("Cache use not reported")
        && !display.textContent.includes("Cached input is read")
        && warning.children.length === 0;
      stop();
      console.log(JSON.stringify({splitShown, noteShown, cacheNoteShown, silentWhileCached,
        warnedOnBillable, storedFull, sessionFromBaseline, legacySession, fellBack, reads}));
    """.replace("__CLIENT__", json.dumps(client)).replace("__USAGE__", json.dumps(usage))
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
        "splitShown": True,
        "noteShown": True,
        "cacheNoteShown": True,
        "silentWhileCached": True,
        "warnedOnBillable": True,
        "storedFull": '{"tokens":375000,"calls":4,"input":350000,"output":25000,'
        '"cache_read":340000}',
        "sessionFromBaseline": True,
        "legacySession": True,
        "fellBack": True,
        "reads": 5,
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_untouched_model_refreshes_without_overlapping_backend_reads() -> None:
    """#687 review: reflect external changes, never dispatch parallel settings reloads."""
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
        append(child) { this.children.push(child); }
        replaceChildren() { this.children = []; }
        closest() { return null; }
        querySelector(q) {
          if (q === '[data-engine-refresh]')
            return this.flatten().find(n => n.attrs["data-engine-refresh"] === "") ?? null;
          const key = q.match(/data-engine-(test|status|detail|message)/)?.[0];
          const slot = q.match(/main|system1/)?.[0];
          return key ? this.flatten().find(n => n.attrs[key] === slot) ?? null : null;
        }
        flatten() { return [this, ...this.children.flatMap(n =>
          typeof n.flatten === "function" ? n.flatten() : [])]; }
        set textContent(v) { this.text = v; this.children = []; }
        get textContent() { return this.text ?? this.children.map(c => c.textContent).join(""); }
      }
      globalThis.Node = TestNode;
      globalThis.document = {createElement: tag => new TestNode(tag),
        createTextNode: text => new TestNode("text", text)};
      globalThis.window = {location:{search:""},
        setInterval: () => 1, clearInterval: () => {}};
      let serverModel = "server-old", gets = 0;
      const pending = [];
      globalThis.fetch = (url, options) => {
        if (url !== "/_local/engines" || options.method !== "GET")
          throw new Error("unexpected request " + url);
        gets++;
        const snapshot = serverModel;
        return new Promise(resolve => pending.push(() => resolve(new Response(
          JSON.stringify([
            {slot:"main",kind:"claude-code",model:snapshot,status:"works"},
            {slot:"system1",kind:null,status:"not_configured"},
          ]), {status:200}))));
      };
      const {setSetupToken} = await import(__CLIENT__);
      setSetupToken("owner");
      const {renderModel} = await import(__MODEL__);
      const root = new TestNode("root");
      const settle = () => new Promise(r => setImmediate(r));
      renderModel(root);
      pending.shift()();
      await settle();
      const find = (tag, filter) => root.flatten().find(n => n.tag === tag && filter(n));
      find("button", n => n.textContent === "Update").events.click();
      const before = find("input", n => n.attrs.name === "model").attrs.value;
      serverModel = "server-new";
      const reload = find("button", n => n.attrs["data-engine-refresh"] === "");
      reload.events.click();
      const disabledDuring = reload.disabled === true;
      reload.events.click(); // simulated rapid repeat, handler must refuse
      const coalesced = gets === 2 && pending.length === 1;
      pending.shift()();
      await settle();
      const after = find("input", n => n.attrs.name === "model").attrs.value;
      const status = find("span", n => n.attrs["data-engine-status"] === "main");
      console.log(JSON.stringify({before,after,coalesced,disabledDuring,
        reenabled:find("button", n => n.attrs["data-engine-refresh"] === "").disabled === false,
        clean:status.textContent !== "Not saved",gets}));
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
        "before": "server-old",
        "after": "server-new",
        "coalesced": True,
        "disabledDuring": True,
        "reenabled": True,
        "clean": True,
        "gets": 2,
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_cancelled_inference_status_is_not_classified_as_disconnected() -> None:
    """#687: a caller's explicit cancellation remains AbortError."""
    client = (ASSETS / "js" / "client.js").as_uri()
    script = """
      globalThis.window = {location:{search:""}};
      globalThis.fetch = async (url, options) => {
        if (url !== "/_local/status?space=me" || options.method !== "GET")
          throw new Error("unexpected request");
        const error = new Error("caller cancelled");
        error.name = "AbortError";
        throw error;
      };
      const {inference, setSetupToken} = await import(__CLIENT__);
      setSetupToken("owner");
      let observed;
      try { await inference.tally(new AbortController().signal); }
      catch (error) { observed = {name:error.name, message:error.message}; }
      console.log(JSON.stringify(observed));
    """.replace("__CLIENT__", json.dumps(client))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"name": "AbortError", "message": "caller cancelled"}


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_cli_model_discovery_keeps_manual_choice_and_save_semantics() -> None:
    """#677: list suggestions without inference and save only the selected model."""
    model = (ASSETS / "js" / "model.js").as_uri()
    client = (ASSETS / "js" / "client.js").as_uri()
    script = """
      class TestNode {
        constructor(tag, text = null) {
          this.tag = tag; this.text = text; this.children = []; this.attrs = {};
          this.events = {}; this.isConnected = true;
        }
        setAttribute(key, value) { this.attrs[key] = value; }
        addEventListener(key, callback) { this.events[key] = callback; }
        append(child) { this.children.push(child); }
        replaceChildren() { this.children = []; }
        closest() { return null; }
        querySelector(selector) {
          const key = selector.match(/data-engine-(status|test|message|detail)/)?.[0];
          const slot = selector.match(/main|system1/)?.[0];
          return key ? this.flatten().find(n => n.attrs[key] === slot) ?? null : null;
        }
        flatten() { return [this, ...this.children.flatMap(node =>
          typeof node.flatten === "function" ? node.flatten() : [])]; }
        set textContent(text) { this.text = text; this.children = []; }
        get textContent() { return this.text ?? this.children.map(n => n.textContent).join(""); }
      }
      globalThis.Node = TestNode;
      globalThis.document = {createElement: tag => new TestNode(tag),
        createTextNode: text => new TestNode("text", text)};
      globalThis.window = {location:{search:""},
        setInterval: () => 1, clearInterval: () => {}};
      let requests = [], saved = null, delayed = null, hold = false;
      globalThis.fetch = async (url, options) => {
        requests.push(options.method + " " + url);
        if (url === "/_local/engines") return new Response(JSON.stringify([
          {slot:"main",kind:"opencode",model:"custom-manual",status:"works"},
          {slot:"system1",kind:null,status:"not_configured"},
        ]), {status:200});
        if (url === "/_local/engines/dispatch") {
          return new Response(JSON.stringify([
            {id:"opencode",kind:"opencode",available:true,checked_in:false,
             detail:null,workspace:true},
            {id:"claude-code",kind:"claude-code",available:false,checked_in:true,
             detail:"claude is not logged in",workspace:true},
            {id:"codex",kind:"codex",available:false,checked_in:false,
             detail:"codex is not logged in",workspace:true},
          ]), {status:200});
        }
        if (url === "/_local/engines/models?kind=opencode") {
          if (hold) return await new Promise(resolve => { delayed = resolve; });
          return new Response(JSON.stringify({models:[
            "anthropic/claude-sonnet", "openai/gpt-6"
          ],detail:"CLI models only"}), {status:200});
        }
        if (url === "/_local/engines/main" && options.method === "PUT") {
          saved = JSON.parse(options.body);
          return new Response(JSON.stringify({slot:"main",status:"untested",
            ...saved}), {status:200});
        }
        throw Error("Unexpected request: " + url);
      };
      const {setSetupToken} = await import(__CLIENT__);
      setSetupToken("owner");
      const {renderModel} = await import(__MODEL__);
      const root = new TestNode("root");
      renderModel(root);
      const settle = () => new Promise(r => setImmediate(r));
      await settle();
      const find = (tag, pred) => root.flatten().find(n => n.tag === tag && pred(n));
      // #860 review F6: a checked-in agent stays uncheckable while unavailable.
      const agentDisabled = Object.fromEntries(["opencode", "claude-code", "codex"].map(id =>
        [id, "disabled" in find("input", n => n.attrs["data-dispatch-agent"] === id).attrs]));
      find("button", n => n.textContent === "Update").events.click();
      const before = find("input", n => n.attrs.name === "model").attrs.value;
      await find("button", n => n.attrs["data-model-discovery"] === "").events.click();
      const manualPreserved = find("input", n => n.attrs.name === "model").attrs.value;
      const select = find("select", n => n.attrs["data-detected-models"] === "");
      const listed = select?.children.map(n => n.attrs.value);
      select.events.change({target:{value:"openai/gpt-6"}});
      const chosen = find("input", n => n.attrs.name === "model").attrs.value;
      await find("button", n => n.textContent === "Save").events.click();
      find("button", n => n.textContent === "Update").events.click();
      hold = true;
      const pending = find("button", n => n.attrs["data-model-discovery"] === "").events.click();
      find("select", n => n.attrs.id === "main-kind")
        .events.change({target:{value:"codex"}});
      find("select", n => n.attrs.id === "main-kind")
        .events.change({target:{value:"opencode"}});
      delayed(new Response(JSON.stringify({models:["openai/gpt-6"],
        detail:"CLI models only"}), {status:200}));
      await pending;
      const again = find("button", n => n.attrs["data-model-discovery"] === "");
      const raceRecovered = again.textContent === "Find available models" &&
        !("disabled" in again.attrs);
      console.log(JSON.stringify({before, manualPreserved, listed, chosen,
        saved, requests, raceRecovered, agentDisabled}));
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
    assert observed["before"] == "custom-manual"
    assert observed["manualPreserved"] == "custom-manual"
    assert observed["listed"] == ["", "anthropic/claude-sonnet", "openai/gpt-6"]
    assert observed["chosen"] == "openai/gpt-6"
    assert observed["saved"] == {"kind": "opencode", "model": "openai/gpt-6"}
    assert observed["raceRecovered"] is True
    assert observed["agentDisabled"] == {"opencode": False, "claude-code": False, "codex": True}
    assert observed["requests"] == [
        "GET /_local/engines",
        "GET /_local/engines/dispatch",
        # The model page also shows the local preference card (#773), so it reads what routing is
        # set to, which candidates this machine offers and whether an install is already running.
        # Those three reads fail in this stub and the card renders empty; the page keeps working.
        "GET /_local/routing",
        "GET /_local/routing/local/candidates",
        "GET /_local/routing/local/install",
        # Advanced model routing (#857) reads the purpose routes beside the slots. This stub does
        # not serve them, and the section stays closed, which is exactly the fallback it promises.
        "GET /_local/engines/purposes",
        "GET /_local/engines/models?kind=opencode",
        "PUT /_local/engines/main",
        "GET /_local/engines/models?kind=opencode",
    ]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_saved_model_shows_read_only_summary_until_update() -> None:
    """#780: a saved slot reads back what was stored; Update reopens prefilled fields."""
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
        append(child) { this.children.push(child); if (child) child.parent = this; }
        contains(node) { return this.flatten().includes(node); }
        replaceWith(node) {
          const at = this.parent.children.indexOf(this);
          this.parent.children[at] = node; node.parent = this.parent;
        }
        replaceChildren() { this.children = []; }
        closest() { return null; }
        querySelector(query) {
          if (query === '[data-engine-refresh]')
            return this.flatten().find(n => n.attrs["data-engine-refresh"] === "") ?? null;
          const key = query.match(/data-engine-(test|status|detail|message|update|summary)/)?.[0];
          const slot = query.match(/main|system1/)?.[0];
          return key ? this.flatten().find(n => n.attrs[key] === slot) ?? null : null;
        }
        flatten() { return [this, ...this.children.flatMap(n =>
          typeof n.flatten === "function" ? n.flatten() : [])]; }
        set textContent(value) { this.text = value; this.children = []; }
        get textContent() { return this.text ?? this.children.map(c => c.textContent).join(""); }
      }
      globalThis.Node = TestNode;
      globalThis.document = {createElement: tag => new TestNode(tag),
        createTextNode: text => new TestNode("text", text)};
      let poll = null;
      globalThis.window = {location:{search:""},
        setInterval: (cb) => { poll = cb; return 1; }, clearInterval: () => {}};
      let health = [];
      let payload = null;
      globalThis.fetch = async (url, options) => {
        if (url === "/_local/engines") return new Response(JSON.stringify([
          {slot:"main",kind:"openai",base_url:"https://api.example.test/v1",
           model:"saved-model",has_api_key:true,status:"works"},
          {slot:"system1",kind:null,status:"not_configured"},
        ]), {status:200});
        if (url === "/_local/engines/health") return new Response(JSON.stringify(health),
          {status:200});
        if (url === "/_local/engines/main" && options.method === "PUT") {
          payload = JSON.parse(options.body);
          return new Response(JSON.stringify({slot:"main",kind:"openai",
            base_url:"https://api.example.test/v1",model:"saved-model",
            has_api_key:true,status:"untested"}), {status:200});
        }
        throw new Error("Unexpected request: " + url);
      };
      const {setSetupToken} = await import(__CLIENT__);
      setSetupToken("owner");
      const {renderModel} = await import(__MODEL__);
      const root = new TestNode("root");
      renderModel(root);
      await new Promise(r => setImmediate(r));
      const find = (tag, pred = () => true) =>
        root.flatten().find(n => n.tag === tag && pred(n));
      const editableFieldCount = () => root.flatten().filter(n =>
        (n.tag === "input" && ["model","base_url","api_key"].includes(n.attrs.name)) ||
        (n.tag === "select" && n.attrs.id === "main-kind")).length;
      const summaryBefore = root.textContent.includes("saved-model")
        && root.textContent.includes("https://api.example.test/v1")
        && root.textContent.includes("Saved in keychain");
      const readOnlyBefore = editableFieldCount() === 0
        && Boolean(find("button", n => n.textContent === "Update"))
        && !find("button", n => n.textContent === "Save");
      // #818 F1: Cancel leaves the editor without saving and drops the edit.
      find("button", n => n.textContent === "Update").events.click();
      find("input", n => n.attrs.name === "model").events.input({target:{value:"typo"}});
      find("button", n => n.textContent === "Cancel").events.click();
      const cancelled = editableFieldCount() === 0 && payload === null
        && root.textContent.includes("saved-model") && !root.textContent.includes("typo");
      find("button", n => n.textContent === "Update").events.click();
      const modelInput = find("input", n => n.attrs.name === "model");
      const editableAfter = editableFieldCount() === 4
        && modelInput?.attrs.value === "saved-model"
        && find("input", n => n.attrs.name === "base_url")?.attrs.value
          === "https://api.example.test/v1";
      await find("button", n => n.textContent === "Save").events.click();
      const readOnlyAfter = editableFieldCount() === 0
        && Boolean(find("button", n => n.textContent === "Update"));
      // #818 F2: a poll that reads back other stored settings refreshes the summary in place.
      health = [{slot:"main",kind:"openai",base_url:"https://api.example.test/v1",
                 model:"changed-elsewhere",has_api_key:true,status:"works"},
                {slot:"system1",kind:null,status:"not_configured"}];
      await poll();
      const polled = root.textContent.includes("changed-elsewhere")
        && editableFieldCount() === 0;
      // #818 F6: the saved backend changes while the editor is open; Cancel returns to the
      // read-only summary of what is saved now.
      find("button", n => n.textContent === "Update").events.click();
      health = [{slot:"main",kind:"claude-code",model:"cli-model",status:"works"},
                {slot:"system1",kind:null,status:"not_configured"}];
      await poll();
      find("button", n => n.textContent === "Cancel").events.click();
      const cancelLive = Boolean(find("button", n => n.textContent === "Update"))
        && root.textContent.includes("cli-model");
      // #818 F5: removed elsewhere, the read-only card gives way to the editor; #838 F9: not
      // while the user types in the sheet, only once they leave the field.
      health = [{slot:"main",kind:null,status:"not_configured"},
                {slot:"system1",kind:null,status:"not_configured"}];
      const field = find("input", n => "data-usage-threshold" in n.attrs);
      field.tagName = "INPUT";
      globalThis.document.activeElement = field;
      await poll();
      const waitedForTyping = Boolean(find("button", n => n.textContent === "Update"))
        // #818 F7: meanwhile the card says what is stored now, like its status light.
        && root.textContent.includes("Not configured") && !root.textContent.includes("cli-model");
      globalThis.document.activeElement = null;
      await poll();
      const removed = waitedForTyping && !find("button", n => n.textContent === "Update")
        && Boolean(find("button", n => n.textContent === "Save"));
      // #818 F8: Update opened the editor, then the slot is removed elsewhere and the sheet
      // redraws for another reason: Cancel is still offered.
      root.flatten().find(n => n.attrs["data-engine-refresh"] === "").events.click();
      await new Promise(r => setImmediate(r));
      await new Promise(r => setImmediate(r));
      find("button", n => n.textContent === "Update").events.click();
      await poll();
      find("select", n => n.attrs.id === "main-kind").events.change({target:{value:"codex"}});
      const cancelKept = Boolean(find("button", n => n.textContent === "Cancel"));
      console.log(JSON.stringify({summaryBefore, readOnlyBefore, cancelled, editableAfter,
        readOnlyAfter, polled, cancelLive, removed, cancelKept, payload}));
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
        "summaryBefore": True,
        "readOnlyBefore": True,
        "cancelled": True,
        "editableAfter": True,
        "readOnlyAfter": True,
        "polled": True,
        "cancelLive": True,
        "removed": True,
        "cancelKept": True,
        "payload": {
            "kind": "openai",
            "base_url": "https://api.example.test/v1",
            "model": "saved-model",
            "allow_insecure_http": False,
        },
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_disabling_system1_clears_an_update_editor() -> None:
    """#818 review F9: after Update, turning System-1 off and on again leaves no Cancel."""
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
        append(child) { this.children.push(child); if (child) child.parent = this; }
        contains(node) { return this.flatten().includes(node); }
        replaceWith(node) {
          const at = this.parent.children.indexOf(this);
          this.parent.children[at] = node; node.parent = this.parent;
        }
        replaceChildren() { this.children = []; }
        closest() { return null; }
        querySelector(query) {
          if (query === '[data-engine-refresh]')
            return this.flatten().find(n => n.attrs["data-engine-refresh"] === "") ?? null;
          const key = query.match(/data-engine-(test|status|detail|message|update|summary)/)?.[0];
          const slot = query.match(/main|system1/)?.[0];
          return key ? this.flatten().find(n => n.attrs[key] === slot) ?? null : null;
        }
        flatten() { return [this, ...this.children.flatMap(n =>
          typeof n.flatten === "function" ? n.flatten() : [])]; }
        set textContent(value) { this.text = value; this.children = []; }
        get textContent() { return this.text ?? this.children.map(c => c.textContent).join(""); }
      }
      globalThis.Node = TestNode;
      globalThis.document = {createElement: tag => new TestNode(tag),
        createTextNode: text => new TestNode("text", text)};
      let poll = null;
      globalThis.window = {location:{search:""},
        setInterval: (cb) => { poll = cb; return 1; }, clearInterval: () => {}};
      let health = [];
      let payload = null;
      globalThis.fetch = async (url, options) => {
        if (url === "/_local/engines") return new Response(JSON.stringify([
          {slot:"main",kind:"openai",base_url:"https://api.example.test/v1",
           model:"saved-model",has_api_key:true,status:"works"},
          {slot:"system1",kind:"openai",base_url:"https://s1.example.test/v1",
           model:"s1-model",has_api_key:true,status:"works"},
        ]), {status:200});
        if (url === "/_local/engines/health") return new Response(JSON.stringify(health),
          {status:200});
        if (url === "/_local/engines/system1" && options.method === "PUT") {
          return new Response(JSON.stringify({slot:"system1",kind:null,
            status:"not_configured"}), {status:200});
        }
        if (url === "/_local/engines/main" && options.method === "PUT") {
          payload = JSON.parse(options.body);
          return new Response(JSON.stringify({slot:"main",kind:"openai",
            base_url:"https://api.example.test/v1",model:"saved-model",
            has_api_key:true,status:"untested"}), {status:200});
        }
        throw new Error("Unexpected request: " + url);
      };
      const {setSetupToken} = await import(__CLIENT__);
      setSetupToken("owner");
      const {renderModel} = await import(__MODEL__);
      const root = new TestNode("root");
      renderModel(root);
      await new Promise(r => setImmediate(r));
      const find = (tag, pred = () => true) =>
        root.flatten().find(n => n.tag === tag && pred(n));
      const s1Update = () => root.flatten().find(n => n.tag === "button"
        && n.attrs["data-engine-update"] === "system1");
      s1Update().events.click();
      const box = () => find("input", n => n.attrs.type === "checkbox");
      box().events.change({target:{checked:false}});
      for (let i = 0; i < 4; i++) await new Promise(r => setImmediate(r));
      box().events.change({target:{checked:true}});
      const cancelShown = Boolean(find("button", n => n.textContent === "Cancel"));
      console.log(JSON.stringify({cancelShown}));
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
    assert json.loads(result.stdout) == {"cancelShown": False}


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_usage_threshold_accepts_arbitrary_values_and_rounds() -> None:
    """#780: any non-negative integer persists; floats round; bad input is ignored."""
    usage = (ASSETS / "js" / "usage.js").as_uri()
    client = (ASSETS / "js" / "client.js").as_uri()
    script = """
      globalThis.window = {location:{search:""},
        localStorage: {
          getItem: key => stored.get(key) ?? null,
          setItem: (key, value) => stored.set(key, value),
        },
        dispatchEvent: () => {}};
      const stored = new Map();
      const {setUsageThreshold, usageThreshold, normalizeThreshold} =
        await import(__USAGE__);
      const observed = {};
      setUsageThreshold(12345); observed.large = usageThreshold();
      setUsageThreshold(1234.6); observed.rounded = usageThreshold();
      setUsageThreshold(-5); observed.negativeIgnored = usageThreshold();
      setUsageThreshold("garbage"); observed.garbageIgnored = usageThreshold();
      setUsageThreshold(0); observed.off = usageThreshold();
      observed.normalizeFloat = normalizeThreshold("1234.6");
      observed.normalizeEmpty = normalizeThreshold("  ");
      observed.normalizeNegative = normalizeThreshold(-1);
      // A value stored outside any preset is what the field reloads.
      stored.set("ppma:usage-warning-tokens:v1", "12345");
      observed.reloaded = usageThreshold();
      console.log(JSON.stringify(observed));
    """.replace("__CLIENT__", json.dumps(client)).replace("__USAGE__", json.dumps(usage))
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
        "large": 12345,
        "rounded": 1235,
        "negativeIgnored": 1235,
        "garbageIgnored": 1235,
        "off": 0,
        "normalizeFloat": 1235,
        "normalizeEmpty": None,
        "normalizeNegative": None,
        "reloaded": 12345,
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_usage_threshold_field_is_free_form_with_quick_presets() -> None:
    """#780: the usage field takes any value; preset buttons fill it."""
    model = (ASSETS / "js" / "model.js").as_uri()
    client = (ASSETS / "js" / "client.js").as_uri()
    usage = (ASSETS / "js" / "usage.js").as_uri()
    script = (
        """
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
          if (q === '[data-engine-refresh]')
            return this.flatten().find(n => n.attrs["data-engine-refresh"] === "") ?? null;
          const key = q.match(/data-engine-(test|status|detail|message|update|summary)/)?.[0];
          const slot = q.match(/main|system1/)?.[0];
          return key ? this.flatten().find(n => n.attrs[key] === slot) ?? null : null;
        }
        flatten() { return [this, ...this.children.flatMap(n =>
          typeof n.flatten === "function" ? n.flatten() : [])]; }
        get value() { return this.attrs.value ?? ""; }
        set value(v) { this.attrs.value = String(v); }
        set textContent(value) { this.text = value; this.children = []; }
        get textContent() { return this.text ?? this.children.map(c => c.textContent).join(""); }
      }
      globalThis.Node = TestNode;
      globalThis.document = {createElement: tag => new TestNode(tag),
        createTextNode: text => new TestNode("text", text)};
      const stored = new Map([["ppma:usage-warning-tokens:v1", "12345"]]);
      globalThis.window = {
        location: {search:""},
        localStorage: {getItem: k => stored.get(k) ?? null,
          setItem: (k, v) => stored.set(k, v)},
        dispatchEvent: () => {},
        setInterval: () => 1, clearInterval: () => {},
      };
      globalThis.fetch = async (url) => {
        if (url === "/_local/engines") return new Response(JSON.stringify([
          {slot:"main",kind:null,status:"not_configured"},
          {slot:"system1",kind:null,status:"not_configured"},
        ]), {status:200});
        throw new Error("Unexpected request: " + url);
      };
      const {setSetupToken} = await import(__CLIENT__);
      setSetupToken("owner");
      const {usageThreshold} = await import(__USAGE__);
      const {renderModel} = await import(__MODEL__);
      const root = new TestNode("root");
      renderModel(root);
      await new Promise(r => setImmediate(r));
      const find = (tag, pred = () => true) =>
        root.flatten().find(n => n.tag === tag && pred(n));
      const field = find("input", n => n.attrs["data-usage-threshold"] !== undefined);
      const showsPersisted = field?.value === "12345" && usageThreshold() === 12345;
      find("button", n => n.attrs["data-usage-preset"] === "50000").events.click();
      const presetFilled = field.value === "50000" && usageThreshold() === 50000;
      field.value = "1234.6";
      field.events.change({target: field});
      const rounded = field.value === "1235" && usageThreshold() === 1235;
      field.value = "-5";
      field.events.change({target: field});
      const negativeIgnored = field.value === "1235" && usageThreshold() === 1235;
      find("button", n => n.attrs["data-usage-preset"] === "0").events.click();
      const offFilled = field.value === "0" && usageThreshold() === 0;
      console.log(JSON.stringify({showsPersisted, presetFilled, rounded,
        negativeIgnored, offFilled}));
    """.replace("__CLIENT__", json.dumps(client))
        .replace("__MODEL__", json.dumps(model))
        .replace("__USAGE__", json.dumps(usage))
    )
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
        "showsPersisted": True,
        "presetFilled": True,
        "rounded": True,
        "negativeIgnored": True,
        "offFilled": True,
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_only_a_saved_backend_change_starts_a_new_usage_session() -> None:
    """#779: reset on a saved change; nothing on an unsaved edit or an identical save."""
    model = (ASSETS / "js" / "model.js").as_uri()
    client = (ASSETS / "js" / "client.js").as_uri()
    usage = (ASSETS / "js" / "usage.js").as_uri()
    script = (
        """
      class TestNode {
        constructor(tag, text = null) {
          this.tag = tag; this.text = text; this.children = [];
          this.events = {}; this.attrs = {}; this.isConnected = true;
        }
        setAttribute(k, v) { this.attrs[k] = v; }
        addEventListener(k, fn) { this.events[k] = fn; }
        append(child) { this.children.push(child); }
        replaceChildren() { this.children = []; }
        closest() { return null; }
        querySelector(query) {
          if (query === '[data-engine-refresh]')
            return this.flatten().find(n => n.attrs["data-engine-refresh"] === "") ?? null;
          const key = query.match(/data-engine-(test|status|detail|message|update|summary)/)?.[0];
          const slot = query.match(/main|system1/)?.[0];
          return key ? this.flatten().find(n => n.attrs[key] === slot) ?? null : null;
        }
        flatten() { return [this, ...this.children.flatMap(n =>
          typeof n.flatten === "function" ? n.flatten() : [])]; }
        get value() { return this.attrs.value ?? ""; }
        set value(v) { this.attrs.value = String(v); }
        set textContent(value) { this.text = value; this.children = []; }
        get textContent() { return this.text ?? this.children.map(c => c.textContent).join(""); }
      }
      globalThis.Node = TestNode;
      globalThis.document = {createElement: tag => new TestNode(tag),
        createTextNode: text => new TestNode("text", text)};
      const stored = new Map([
        ["ppma:usage-session:v1", JSON.stringify({tokens: 25000, calls: 9})],
        ["ppma:usage-warning-ack:v1", "3"],
      ]);
      globalThis.window = {location: {search:""},
        localStorage: {getItem: k => stored.get(k) ?? null,
          setItem: (k, v) => stored.set(k, v)},
        dispatchEvent: () => {},
        setInterval: () => 1, clearInterval: () => {}};
      let savedModel = "saved-model", writes = 0;
      globalThis.fetch = async (url, options) => {
        if (url === "/_local/engines" && options.method === "GET")
          return new Response(JSON.stringify([
            {slot:"main", kind:"claude-code", model:savedModel, status:"works"},
            {slot:"system1", kind:null, status:"not_configured"},
          ]), {status:200});
        if (url === "/_local/engines/main" && options.method === "PUT") {
          writes++;
          const body = JSON.parse(options.body);
          savedModel = body.model ?? savedModel;
          return new Response(JSON.stringify({slot:"main", status:"untested",
            ...body}), {status:200});
        }
        throw new Error("Unexpected request: " + url);
      };
      const {setSetupToken} = await import(__CLIENT__);
      setSetupToken("owner");
      const {renderModel} = await import(__MODEL__);
      const root = new TestNode("root");
      renderModel(root);
      const settle = () => new Promise(r => setImmediate(r));
      await settle();
      const find = (tag, predicate = () => true) =>
        root.flatten().find(n => n.tag === tag && predicate(n));
      const session = () => stored.get("ppma:usage-session:v1");
      const ack = () => stored.get("ppma:usage-warning-ack:v1");
      find("button", n => n.textContent === "Update").events.click();
      // An unsaved edit must change nothing.
      find("input", n => n.attrs.name === "model")
        .events.input({target:{value:"draft-model"}});
      const afterEdit = session() === JSON.stringify({tokens: 25000, calls: 9}) &&
        ack() === "3";
      // Saving the same settings must change nothing either.
      find("input", n => n.attrs.name === "model")
        .events.input({target:{value:"saved-model"}});
      find("button", n => n.textContent === "Save").events.click();
      await settle();
      const afterIdentical = session() === JSON.stringify({tokens: 25000, calls: 9}) &&
        ack() === "3";
      // A saved change starts a new session.
      find("button", n => n.textContent === "Update").events.click();
      find("input", n => n.attrs.name === "model")
        .events.input({target:{value:"changed-model"}});
      find("button", n => n.textContent === "Save").events.click();
      await settle();
      const reset = JSON.parse(session());
      // No counts read yet in this page: the next poll's counts become the baseline.
      const afterChange = reset.pending === true && ack() === "0";
      console.log(JSON.stringify({afterEdit, afterIdentical, afterChange, writes}));
    """.replace("__CLIENT__", json.dumps(client))
        .replace("__MODEL__", json.dumps(model))
        .replace("__USAGE__", json.dumps(usage))
    )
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
        "afterEdit": True,
        "afterIdentical": True,
        "afterChange": True,
        "writes": 2,
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_saving_only_a_new_api_key_starts_a_new_usage_session() -> None:
    """#838 review F2: both views only say a key is present, so a saved new key alone counts."""
    model = (ASSETS / "js" / "model.js").as_uri()
    client = (ASSETS / "js" / "client.js").as_uri()
    usage = (ASSETS / "js" / "usage.js").as_uri()
    script = (
        """
      class TestNode {
        constructor(tag, text = null) {
          this.tag = tag; this.text = text; this.children = [];
          this.events = {}; this.attrs = {}; this.isConnected = true;
        }
        setAttribute(k, v) { this.attrs[k] = v; }
        addEventListener(k, fn) { this.events[k] = fn; }
        append(child) { this.children.push(child); }
        replaceChildren() { this.children = []; }
        closest() { return null; }
        querySelector(query) {
          if (query === '[data-engine-refresh]')
            return this.flatten().find(n => n.attrs["data-engine-refresh"] === "") ?? null;
          const key = query.match(/data-engine-(test|status|detail|message|update|summary)/)?.[0];
          const slot = query.match(/main|system1/)?.[0];
          return key ? this.flatten().find(n => n.attrs[key] === slot) ?? null : null;
        }
        flatten() { return [this, ...this.children.flatMap(n =>
          typeof n.flatten === "function" ? n.flatten() : [])]; }
        get value() { return this.attrs.value ?? ""; }
        set value(v) { this.attrs.value = String(v); }
        set textContent(value) { this.text = value; this.children = []; }
        get textContent() { return this.text ?? this.children.map(c => c.textContent).join(""); }
      }
      globalThis.Node = TestNode;
      globalThis.document = {createElement: tag => new TestNode(tag),
        createTextNode: text => new TestNode("text", text)};
      const stored = new Map([
        ["ppma:usage-session:v1", JSON.stringify({tokens: 25000, calls: 9})],
        ["ppma:usage-warning-ack:v1", "3"],
      ]);
      globalThis.window = {location: {search:""},
        localStorage: {getItem: k => stored.get(k) ?? null,
          setItem: (k, v) => stored.set(k, v)},
        dispatchEvent: () => {},
        setInterval: () => 1, clearInterval: () => {}};
      let savedModel = "saved-model", writes = 0;
      globalThis.fetch = async (url, options) => {
        if (url === "/_local/engines" && options.method === "GET")
          return new Response(JSON.stringify([
            {slot:"main", kind:"openai", base_url:"https://api.example.test/v1", model:"m",
             has_api_key:true, status:"works"},
            {slot:"system1", kind:null, status:"not_configured"},
          ]), {status:200});
        if (url === "/_local/engines/main" && options.method === "PUT") {
          writes++;
          const body = JSON.parse(options.body);
          savedModel = body.model ?? savedModel;
          return new Response(JSON.stringify({slot:"main", status:"untested", kind:"openai",
            base_url:"https://api.example.test/v1", model:"m", has_api_key:true}), {status:200});
        }
        throw new Error("Unexpected request: " + url);
      };
      const {setSetupToken} = await import(__CLIENT__);
      setSetupToken("owner");
      const {renderModel} = await import(__MODEL__);
      const root = new TestNode("root");
      renderModel(root);
      const settle = () => new Promise(r => setImmediate(r));
      await settle();
      const find = (tag, predicate = () => true) =>
        root.flatten().find(n => n.tag === tag && predicate(n));
      const session = () => stored.get("ppma:usage-session:v1");
      const ack = () => stored.get("ppma:usage-warning-ack:v1");
      find("button", n => n.textContent === "Update").events.click();
      find("input", n => n.attrs.name === "api_key")
        .events.input({target:{value:"sk-test-rotated"}});
      find("button", n => n.textContent === "Save").events.click();
      await settle();
      const reset = JSON.parse(session());
      const afterKey = reset.pending === true && ack() === "0";
      console.log(JSON.stringify({afterKey, writes}));
    """.replace("__CLIENT__", json.dumps(client))
        .replace("__MODEL__", json.dumps(model))
        .replace("__USAGE__", json.dumps(usage))
    )
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"afterKey": True, "writes": 1}


def test_usage_layout_docks_warning_above_counters_away_from_greeting() -> None:
    """#870: only the usage dock is fixed; the warning does not move the greeting."""
    styles = (ASSETS / "styles.css").read_text(encoding="utf-8")
    main = (ASSETS / "js" / "main.js").read_text(encoding="utf-8")
    feed = (ASSETS / "js" / "feed.js").read_text(encoding="utf-8")

    dock_rule = styles.split(".usage-dock {", 1)[1].split("}", 1)[0]
    display_rule = styles.split(".usage-display {", 1)[1].split("}", 1)[0]
    warning_rule = styles.split(".usage-warning-slot {", 1)[1].split("}", 1)[0]
    # #870 F2: both desktop and narrow-screen feeds must clear the fixed warning dock.
    assert ".feed { max-width: 660px; margin: 0 auto; padding: 28px 24px 200px; }" in styles
    assert ".feed { padding: 16px 16px 200px; }" in styles
    assert "position: fixed" in dock_rule
    assert "right: 16px" in dock_rule
    assert "bottom: 16px" in dock_rule
    assert "flex-direction: column" in dock_rule
    assert "align-items: flex-end" in dock_rule
    assert "pointer-events: none" in dock_rule
    assert "position: fixed" not in display_rule
    assert "pointer-events: auto" in warning_rule
    assert "max-width:" in warning_rule
    # #838 F6: no counters read yet means the empty display stays hidden.
    assert ".usage-display:empty { display: none; }" in styles
    assert ".usage-warning-slot:empty { display: none; }" in styles
    assert ".usage-warning {" in styles
    assert 'h("div", { class: "usage-dock" }, usageWarning, usageDisplay)' in main
    assert "    usageDock," in main
    assert '"data-usage-display"' in main
    assert '"data-usage-warning-slot"' in main
    feed_call = main.split("renderFeed(feedRoot", 1)[1].split(");", 1)[0]
    assert "warning: usageWarning" not in feed_call
    assert "renderUsage({ display: usageDisplay, warning: usageWarning });" in main
    assert 'h("h1", { class: "greeting" }, greeting)' in feed
    assert "greeting-row" not in feed


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_model_backend_switch_restores_remembered_settings_and_drafts() -> None:
    """#904: switching the Backend and back refills its last saved settings or unsaved edits."""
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
          const key = query.match(/data-engine-key="(\\w+)"/)?.[1];
          return key ? this.flatten().find(n => n.attrs["data-engine-key"] === key) : null;
        }
        flatten() { return [this, ...this.children.flatMap(n =>
          typeof n.flatten === "function" ? n.flatten() : [])]; }
        get textContent() { return this.text ?? this.children.map(c => c.textContent).join(""); }
      }
      globalThis.Node = TestNode;
      globalThis.document = { createElement: tag => new TestNode(tag),
        createTextNode: text => new TestNode("text", text) };
      globalThis.window = { location: { search: "" }, setInterval: () => 1,
        clearInterval: () => {} };
      const main = {slot:"main", kind:"claude-code", model:"opus", status:"works",
        remembered:{"claude-code":{model:"opus"},
          openai:{base_url:"https://api.example/v1", model:"m", has_api_key:true}}};
      globalThis.fetch = async (url) => {
        if (url === "/_local/engines/dispatch") return Response.json([]);
        if (url !== "/_local/engines") throw new Error("Unexpected URL: " + url);
        return Response.json([main, {slot:"system1", kind:null, status:"not_configured"}]);
      };
      const {setSetupToken} = await import(__CLIENT__);
      setSetupToken("test-owner-token");
      const {renderModel} = await import(__MODEL__);
      const root = new TestNode("root");
      renderModel(root);
      await new Promise(r => setImmediate(r));
      const all = () => root.flatten();
      const input = name => all().find(n => n.tag === "input" && n.attrs.name === name);
      const pick = kind => all()
        .find(n => n.tag === "select" && n.attrs.id === "main-kind").events.change(
          {target: {value: kind}});
      all().find(n => n.tag === "button" && n.textContent === "Update").events.click();
      pick("openai");
      const api = {url: input("base_url").attrs.value, model: input("model").attrs.value,
        key: input("api_key").attrs.placeholder};
      // Another URL does not keep the key: the hint says so at once, without a redraw.
      input("base_url").events.input({target: {value: "https://other.example/v1"}});
      const otherUrl = input("api_key").placeholder;
      input("base_url").events.input({target: {value: "https://api.example/v1"}});
      const sameUrl = input("api_key").placeholder;
      input("model").events.input({target: {value: "edited"}});
      pick("codex");
      const codex = input("model").attrs.value;
      pick("openai");
      const draft = input("model").attrs.value;
      pick("claude-code");
      console.log(JSON.stringify({api, otherUrl, sameUrl, codex, draft,
        cli: input("model").attrs.value}));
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
        "api": {
            "url": "https://api.example/v1",
            "model": "m",
            "key": "Saved in keychain (leave blank to keep)",
        },
        "otherUrl": "sk-…",
        "sameUrl": "Saved in keychain (leave blank to keep)",
        "codex": "",
        "draft": "edited",
        "cli": "opus",
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_model_gui_codex_session_mode_is_codex_only_and_saved_with_it() -> None:
    """#1199: the session mode shows for codex, starts from its saved value, and is sent on
    Save; another backend shows no such field and sends none."""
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
        contains() { return false; }
        querySelector() { return null; }
        flatten() { return [this, ...this.children.flatMap(n =>
          typeof n.flatten === "function" ? n.flatten() : [])]; }
        set textContent(value) { this.text = value; this.children = []; }
        get textContent() { return this.text ?? this.children.map(c => c.textContent).join(""); }
      }
      globalThis.Node = TestNode;
      globalThis.document = { createElement: tag => new TestNode(tag),
        createTextNode: text => new TestNode("text", text), activeElement: null };
      globalThis.window = { location: { search: "" }, setInterval: () => 1,
        clearInterval: () => {}, addEventListener: () => {}, removeEventListener: () => {},
        dispatchEvent: () => {} };
      globalThis.CustomEvent = class { constructor(type) { this.type = type; } };
      const main = {slot:"main",kind:"codex",model:"gpt-6-luna",session:"fresh",
        status:"works",detail:null,trust:"cloud",cleared:[],trust_source:"default",
        remembered:{codex:{model:"gpt-6-luna",session:"fresh"}}};
      const puts = [];
      globalThis.fetch = async (url, options = {}) => {
        if (url === "/_local/engines/main" && options.method === "PUT") {
          const body = JSON.parse(options.body);
          puts.push(body);
          return new Response(JSON.stringify({...main, ...body}), {status:200});
        }
        if (url === "/_local/engines") return new Response(JSON.stringify([main,
          {slot:"system1",kind:null,status:"not_configured",trust:"cloud",cleared:[],
           trust_source:"default"}]), {status:200});
        if (url === "/_local/engines/dispatch" || url === "/_local/engines/health")
          return new Response("[]", {status:200});
        throw new Error("Unexpected request: " + url);
      };
      const {setSetupToken} = await import(__CLIENT__);
      setSetupToken("test-owner-token");
      const {renderModel} = await import(__MODEL__);
      const root = new TestNode("root");
      renderModel(root);
      await new Promise(r => setImmediate(r));
      const summary = root.flatten().some(n => n.textContent === "A fresh session for every ask");
      root.flatten().find(n => n.tag === "button" && n.textContent === "Update").events.click();
      const select = () => root.flatten().find(n => n.attrs["data-engine-session"] === "main");
      const selected = select().children.find(n => "selected" in n.attrs).attrs.value;
      select().events.change({ target: { value: "same" } });
      root.flatten().find(n => n.tag === "button" && n.textContent === "Save").events.click();
      await new Promise(r => setTimeout(r, 20));
      root.flatten().find(n => n.tag === "button" && n.textContent === "Update").events.click();
      const kind = root.flatten().find(n => n.attrs.id === "main-kind");
      kind.events.change({ target: { value: "claude-code" } });
      const hidden = select() === undefined;
      root.flatten().find(n => n.tag === "button" && n.textContent === "Save").events.click();
      await new Promise(r => setTimeout(r, 20));
      console.log(JSON.stringify({summary, selected, hidden, puts}));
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
    assert observed["summary"] is True
    assert observed["selected"] == "fresh"
    assert observed["hidden"] is True
    assert observed["puts"][0] == {"kind": "codex", "model": "gpt-6-luna", "session": "same"}
    assert "session" not in observed["puts"][1]
    assert observed["puts"][1]["kind"] == "claude-code"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
@pytest.mark.parametrize(
    ("lang", "idle", "busy"),
    [
        ("en", "Save the main agent", "Saving the main agent…"),
        ("zh", "保存主智能体", "正在保存主智能体…"),
    ],
)
def test_a_busy_scoped_button_announces_that_it_is_busy(lang: str, idle: str, busy: str) -> None:
    """#1507: while Save runs, its scoped aria-label says so instead of the idle name."""
    model = (ASSETS / "js" / "model.js").as_uri()
    script = """
      class TestNode {
        constructor(tag, text = null) {
          this.tag = tag; this.text = text; this.children = [];
          this.events = {}; this.attrs = {}; this.isConnected = true;
        }
        setAttribute(k, v) { this.attrs[k] = v; }
        removeAttribute(k) { delete this.attrs[k]; }
        addEventListener(name, cb) { this.events[name] = cb; }
        append(child) { this.children.push(child); }
        replaceChildren() { this.children = []; }
        closest() { return null; }
        querySelector() { return null; }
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
      globalThis.window = {
        location: {search: ""},
        localStorage: {getItem: () => __LANG__, setItem() {}, removeItem() {}},
        setInterval: () => 1,
        clearInterval: () => {},
      };
      const empty = [{slot: "main", kind: null, status: "not_configured"},
        {slot: "system1", kind: null, status: "not_configured"}];
      let release;
      globalThis.fetch = async (url, options) => {
        if (url === "/_local/engines")
          return new Response(JSON.stringify(empty), {status: 200});
        if (url === "/_local/engines/main" && options.method === "PUT") {
          await new Promise(resolve => { release = resolve; });
          return new Response(JSON.stringify({detail: "no"}), {status: 422});
        }
        throw new Error("Unexpected path " + url);
      };
      const {renderModel} = await import(__MODEL__);
      const root = new TestNode("root");
      const stop = renderModel(root);
      await new Promise(resolve => setImmediate(resolve));
      const save = () => root.flatten().find(n => n.tag === "button"
        && String(n.attrs["aria-label"]).includes(__IDLE_PART__));
      const before = {...save().attrs};
      const pending = save().events.click();
      await new Promise(resolve => setImmediate(resolve));
      const during = {...save().attrs};
      release();
      await pending;
      const after = {...save().attrs};
      stop();
      console.log(JSON.stringify({
        before: [before["aria-label"], before["aria-busy"] ?? null],
        during: [during["aria-label"], during["aria-busy"] ?? null],
        after: [after["aria-label"], after["aria-busy"] ?? null],
      }));
    """
    script = (
        script.replace("__MODEL__", json.dumps(model))
        .replace("__LANG__", json.dumps(lang))
        .replace("__IDLE_PART__", json.dumps("主智能体" if lang == "zh" else "main agent"))
    )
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
        "before": [idle, None],
        "during": [busy, "true"],
        "after": [idle, None],
    }


def test_gui_files_are_revalidated_so_an_update_never_shows_the_old_gui() -> None:
    # #1079: a cached /app/ asset must be revalidated, not run as is after an update.
    client = _client()
    for path in ("/app/", "/app/js/main.js", "/app/styles.css"):
        response = client.get(path)
        assert response.headers["cache-control"] == "no-cache", path
    etag = client.get("/app/js/main.js").headers["etag"]
    unchanged = client.get("/app/js/main.js", headers={"If-None-Match": etag})
    assert unchanged.status_code == 304
    assert unchanged.headers["cache-control"] == "no-cache"


def test_routes_outside_the_gui_keep_their_own_caching() -> None:
    assert "cache-control" not in _client().get("/", follow_redirects=False).headers


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_model_forget_is_sent_once_and_system1_can_be_forgotten() -> None:
    """#1350: a Forget clears its flag on success, and System-1 has its own confirmed Forget."""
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
        contains() { return false; }
        querySelector() { return null; }
        flatten() { return [this, ...this.children.flatMap(n =>
          typeof n.flatten === "function" ? n.flatten() : [])]; }
        set textContent(value) { this.text = value; this.children = []; }
        get textContent() { return this.text ?? this.children.map(c => c.textContent).join(""); }
      }
      globalThis.Node = TestNode;
      globalThis.document = { createElement: tag => new TestNode(tag),
        createTextNode: text => new TestNode("text", text), activeElement: null };
      let confirms = 0;
      globalThis.window = { location: { search: "" },
        setInterval: () => 1, clearInterval: () => {},
        addEventListener: () => {}, removeEventListener: () => {},
        dispatchEvent: () => {}, confirm: () => { confirms++; return true; } };
      const remembered = {openai: {kind:"openai", base_url:"https://model.test/v1",
        model:"m", allow_insecure_http:false, has_api_key:true}};
      const view = (slot, kept) => ({slot, kind:null, status:"not_configured", detail:null,
        trust:"cloud", cleared:[], trust_source:"default", remembered: kept ? remembered : {}});
      const puts = [];
      globalThis.fetch = async (url, options = {}) => {
        if (url === "/_local/engines") return new Response(JSON.stringify(
          [view("main", true), view("system1", true)]), {status:200});
        if (url === "/_local/engines/dispatch") return new Response("[]", {status:200});
        if (url === "/_local/engines/health") return new Response("[]", {status:200});
        const slot = url.match(/^\\/_local\\/engines\\/(main|system1)$/)?.[1];
        if (slot && options.method === "PUT") {
          puts.push({slot, body: JSON.parse(options.body)});
          return new Response(JSON.stringify(view(slot, false)), {status:200});
        }
        throw new Error("Unexpected request: " + url);
      };
      const {setSetupToken} = await import(__CLIENT__);
      setSetupToken("test-owner-token");
      const {renderModel} = await import(__MODEL__);
      const root = new TestNode("root");
      renderModel(root);
      await new Promise(r => setImmediate(r));
      const nodes = () => root.flatten();
      const saveMain = () => nodes().find(n => n.tag === "button" &&
        n.attrs["aria-label"] === "Save the main agent");
      nodes().find(n => n.tag === "select").events.change({target: {value: ""}});
      nodes().find(n => n.attrs["data-engine-forget"] === "main")
        .events.change({target: {checked: true}});
      await saveMain().events.click();
      await saveMain().events.click();
      const s1Forget = () => nodes().find(n => n.attrs["data-engine-forget"] === "system1");
      const offered = Boolean(s1Forget());
      if (offered) await s1Forget().events.click();
      console.log(JSON.stringify({puts, confirms, offered, gone: !s1Forget()}));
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
    assert observed["puts"] == [
        {"slot": "main", "body": {"kind": None, "forget": True}},
        {"slot": "main", "body": {"kind": None}},
        {"slot": "system1", "body": {"kind": None, "forget": True}},
    ]
    assert observed["confirms"] == 2
    assert observed["offered"] is True
    assert observed["gone"] is True
