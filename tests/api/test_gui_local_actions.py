"""Local model buttons must send their own requests through the real GUI client (#773)."""

from __future__ import annotations

import json
import shutil

import pytest

from tests.api.test_gui_preference import ASSET, STUB, TWO_CANDIDATES, _job, _run_node


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
@pytest.mark.parametrize("action", ["install", "restart"])
def test_download_and_restart_do_not_replace_each_others_client_method(action: str) -> None:
    """A rendered button uses the real client; route strings alone miss duplicate keys."""
    model = (ASSET / "model.js").as_uri()
    client = (ASSET / "client.js").as_uri()
    attribute = "data-install-start" if action == "install" else "data-local-start"
    local = {
        "deployment_mode": "managed" if action == "restart" else "none",
        "status": "stopped" if action == "restart" else "not_installed",
        "model": "qwen3:8b" if action == "restart" else None,
    }
    script = f"""
      {STUB}
      const timers = new Map();
      let nextTimer = 0;
      Object.assign(window, {{
        location: {{search: ""}},
        setInterval: (fn, ms) => {{ timers.set(++nextTimer, fn); return nextTimer; }},
        clearInterval: id => timers.delete(id),
        setTimeout: () => ++nextTimer, clearTimeout: () => {{}},
        addEventListener: () => {{}}, removeEventListener: () => {{}},
      }});
      const posts = [];
      const local = {json.dumps(local)};
      globalThis.fetch = async (path, options = {{}}) => {{
        const method = options.method ?? "GET";
        if (method === "POST") posts.push({{
          path, body: options.body ? JSON.parse(options.body) : null,
          authenticated: options.headers["X-PPMA-Setup-Token"] === "owner",
        }});
        const replies = {{
          "/_local/engines": [{{slot: "main", kind: "openai", model: "api", status: "works"}}],
          "/_local/engines/dispatch": [],
          "/_local/routing": {{
            settings: {{enabled: true, strictness: 100}}, local, api_ready: true,
          }},
          "/_local/routing/diagnostics": {{}},
          "/_local/routing/local/candidates": {json.dumps(TWO_CANDIDATES)},
          "/_local/routing/local/install":
            method === "POST" ? {json.dumps(_job())} : [],
          "/_local/routing/local/start": {{...local, status: "works"}},
          "/_local/routing/local/probe": {{...local, status: "works"}},
        }};
        if (!(path in replies)) throw new Error("Unexpected request " + path);
        return new Response(JSON.stringify(replies[path]), {{status: 200}});
      }};
      const {{setSetupToken}} = await import({json.dumps(client)});
      setSetupToken("owner");
      const {{renderModel}} = await import({json.dumps(model)});
      const root = new StubNode("root"); root.isConnected = true;
      renderModel(root);
      await new Promise(resolve => setImmediate(resolve));
      const attr = {json.dumps(attribute)};
      const button = walk(root).find(
        node => attr in node.attrs && !("disabled" in node.attrs));
      if (!button) throw new Error("Action not offered: " + text(root));
      await button.events.click[0]();
      console.log(JSON.stringify({{posts}}));
    """
    posts = _run_node(script)["posts"]
    if action == "install":
        assert [post["path"] for post in posts] == ["/_local/routing/local/install"]
        assert posts[0]["body"]["catalog_id"] == "qwen3-8b"
        assert posts[0]["body"]["snapshot_id"] == TWO_CANDIDATES["snapshot"]["snapshot_id"]
        assert posts[0]["body"]["idempotency_key"]
    else:
        assert [post["path"] for post in posts] == [
            "/_local/routing/local/start",
            "/_local/routing/local/probe",
        ]
        assert all(post["body"] is None for post in posts)
    assert all(post["authenticated"] for post in posts)
