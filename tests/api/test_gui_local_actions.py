"""Local model buttons must send their own requests through the real GUI client (#773)."""

from __future__ import annotations

import json
import shutil

import pytest

from tests.api.test_gui_preference import ASSET, STUB, TWO_CANDIDATES, _job, _run_node


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
@pytest.mark.parametrize("action", ["install", "restart", "switch", "switch-failed", "probe"])
def test_download_and_restart_do_not_replace_each_others_client_method(action: str) -> None:
    """A rendered button uses the real client; route strings alone miss duplicate keys."""
    model = (ASSET / "model.js").as_uri()
    client = (ASSET / "client.js").as_uri()
    attribute = {
        "install": "data-install-start",
        "restart": "data-local-start",
        "switch": "data-local-switch",
        "switch-failed": "data-local-switch",
        "probe": "data-local-probe",
    }[action]
    switching = action.startswith("switch")
    local = {
        "deployment_mode": "none" if action == "install" else "managed",
        "status": "stopped"
        if action == "restart"
        else "not_installed"
        if action == "install"
        else "works",
        "model": None if action == "install" else "llama3.2:3b",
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
      const switching = {json.dumps(switching)};
      globalThis.fetch = async (path, options = {{}}) => {{
        const method = options.method ?? "GET";
        if (method === "POST") posts.push({{
          path, body: options.body ? JSON.parse(options.body) : null,
          authenticated: options.headers["X-PPMA-Setup-Token"] === "owner",
        }});
        if (path.endsWith("/attach") && {json.dumps(action == "switch-failed")})
          return new Response(JSON.stringify(
            {{detail: "Model removed from runtime"}}), {{status: 422}});
        const replies = {{
          "/_local/engines": [{{slot: "main", kind: "openai", model: "api", status: "works"}}],
          "/_local/engines/dispatch": [],
          "/_local/routing": {{
            settings: {{enabled: false}}, local, api_ready: true,
          }},
          "/_local/routing/diagnostics": {{}},
          "/_local/routing/local/candidates": {json.dumps(TWO_CANDIDATES)},
          "/_local/routing/local/install":
            method === "POST" ? {json.dumps(_job())}
              : switching ? [{json.dumps(_job(phase="ready_unprofiled"))}] : [],
          "/_local/routing/local/install/job-1/attach": {{
            settings: {{enabled: false}},
            local: {{...local, model: "qwen3:8b"}}, api_ready: true,
          }},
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
      if (switching) {{
        const chooser = walk(root).find(node => "data-local-model-select" in node.attrs);
        if (!chooser) throw new Error("Model chooser missing");
        await chooser.events.change[0]({{target: {{value: "qwen3:8b"}}}});
        if (posts.length) throw new Error("Selecting a draft switched the model");
      }}
      const attr = {json.dumps(attribute)};
      const button = walk(root).find(
        node => attr in node.attrs && !("disabled" in node.attrs));
      if (!button) throw new Error("Action not offered: " + text(root));
      await button.events.click[0]();
      const current = walk(root).find(node => "data-local-state" in node.attrs);
      console.log(JSON.stringify({{posts, current: text(current), text: text(root)}}));
    """
    result = _run_node(script)
    posts = result["posts"]
    if action == "install":
        assert [post["path"] for post in posts] == ["/_local/routing/local/install"]
        assert posts[0]["body"]["catalog_id"] == "qwen3-8b"
        assert posts[0]["body"]["snapshot_id"] == TWO_CANDIDATES["snapshot"]["snapshot_id"]
        assert posts[0]["body"]["idempotency_key"]
    elif action == "restart":
        assert [post["path"] for post in posts] == [
            "/_local/routing/local/start",
            "/_local/routing/local/probe",
        ]
        assert all(post["body"] is None for post in posts)
    elif switching:
        assert [post["path"] for post in posts] == ["/_local/routing/local/install/job-1/attach"]
        assert (
            "llama3.2:3b" in result["current"]
            if action == "switch-failed"
            else ("qwen3:8b" in result["current"])
        )
        if action == "switch-failed":
            assert "Model removed from runtime" in result["text"]
    else:
        assert [post["path"] for post in posts] == ["/_local/routing/local/probe"]
    assert all(post["authenticated"] for post in posts)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_chooser_keeps_current_models_and_rejects_stale_install_evidence() -> None:
    """A selected tag is not installation proof; only a matching verified record permits attach."""
    script = f"""
      const {{localModelChoices, selectedLocalModel}} = await import(
        {json.dumps((ASSET / "local-model-choice.js").as_uri())});
      const choices = localModelChoices(
        {{local: {{deployment_mode: "external", model: "custom:local"}}}},
        {json.dumps(TWO_CANDIDATES)},
        [{json.dumps(_job(phase="ready_unprofiled", digest="sha256:changed"))}]);
      const chosen = selectedLocalModel(choices);
      console.log(JSON.stringify({{
        current: chosen.model,
        unique: new Set(choices.map(item => item.model)).size === choices.length,
        changed: choices.find(item => item.model === "qwen3:8b").job,
        draft: selectedLocalModel(choices, "qwen3:8b").model,
      }}));
    """
    result = _run_node(script)
    assert result == {
        "current": "custom:local",
        "unique": True,
        "changed": None,
        "draft": "qwen3:8b",
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_health_poll_refreshes_local_counts_without_replacing_drafts() -> None:
    script = rf"""
      {STUB}
      const originalQuery = StubNode.prototype.querySelector;
      StubNode.prototype.querySelector = function(selector) {{
        const match = selector.match(/^\[([^=\]]+)\]$/);
        return match ? walk(this).find(n => match[1] in n.attrs) ?? null
                     : originalQuery.call(this, selector);
      }};
      StubNode.prototype.contains = function(node) {{return walk(this).includes(node)}};
      const timers=new Map(); let seq=0, now=0, localAnswers=1, probes=0;
      Date.now=()=>now;
      Object.assign(window, {{location:{{search:""}},
        setInterval:(fn,ms)=>{{timers.set(++seq,fn);return seq}},
        clearInterval:id=>timers.delete(id), setTimeout:()=>++seq,clearTimeout:()=>{{}},
        addEventListener:()=>{{}},removeEventListener:()=>{{}}}});
      let local={{deployment_mode:"external",model:"qwen3:8b",status:"works"}};
      globalThis.fetch=async(path, options={{}})=>{{
        const replies={{
          "/_local/engines":[{{slot:"main",kind:"openai",status:"works",model:"api"}}],
          "/_local/engines/health":[{{slot:"main",kind:"openai",status:"works",model:"api"}}],
          "/_local/engines/dispatch":[],
          "/_local/routing":{{settings:{{enabled:true}},local,api_ready:true}},
          "/_local/routing/diagnostics":{{asks:localAnswers,answered_local:localAnswers}},
          "/_local/routing/local/candidates":null,
          "/_local/routing/local/install":[],
          "/_local/routing/local/probe":local,
        }};
        if(path.endsWith("/probe")){{probes++; if(options.method!=="POST")throw Error("method");}}
        if(!(path in replies))throw Error("unexpected "+path);
        return Response.json(replies[path]);
      }};
      const {{setSetupToken}}=await import({json.dumps((ASSET / "client.js").as_uri())});
      setSetupToken("owner");
      const {{renderModel}}=await import({json.dumps((ASSET / "model.js").as_uri())});
      const root=new StubNode("root");root.isConnected=true;
      renderModel(root); await new Promise(r=>setImmediate(r));
      const chooser=walk(root).find(n=>"data-local-model-select" in n.attrs);
      chooser.value="qwen3:4b"; document.activeElement=chooser;
      localAnswers=3;now=6000;local={{...local,status:"failing"}};
      await [...timers.values()][0]();
      console.log(JSON.stringify({{content:text(root),probes,
        sameChooser:walk(root).includes(chooser),draft:chooser.value}}));
    """
    result = _run_node(script)
    assert "answered 3" in result["content"]
    assert "Disconnected" in result["content"]
    assert result["probes"] == 1
    assert result["sameChooser"]
    assert result["draft"] == "qwen3:4b"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_deleting_the_model_takes_its_row_out_of_the_chooser() -> None:
    """F22: the record PPMA just deleted cannot stay on offer as an installed model.

    The chooser draws its rows from the install list the page read when it opened, so a delete that
    only replaced the routing view left the deleted model listed as «Installed» with a «Use this
    model» button — a click that posts an attach the service refuses, because the bytes are gone.
    The card is redrawn from the same list, so the deleted record has to leave it (and a draft
    naming it has to stop selecting it) for the card to describe the machine it is now on.
    """
    model = (ASSET / "model.js").as_uri()
    client = (ASSET / "client.js").as_uri()
    local = {
        "deployment_mode": "managed",
        "status": "works",
        "model": "llama3.2:3b",
        "installed_model": "qwen3:8b",
        "removable": True,
        "reclaimable_bytes": 5_225_388_164,
    }
    installs = [
        _job(job_id="job-1", model="qwen3:8b", catalog_id="qwen3-8b", phase="ready_unprofiled"),
        _job(
            job_id="job-2",
            model="llama3.2:3b",
            catalog_id="llama32-3b",
            phase="ready_unprofiled",
        ),
    ]
    script = f"""
      {STUB}
      Object.assign(window, {{
        location: {{search: ""}},
        setInterval: () => 1, clearInterval: () => {{}},
        setTimeout: () => 1, clearTimeout: () => {{}},
        addEventListener: () => {{}}, removeEventListener: () => {{}},
      }});
      const local = {json.dumps(local)};
      const deleted = [];
      globalThis.fetch = async (path, options = {{}}) => {{
        const method = options.method ?? "GET";
        if (method === "DELETE") {{
          deleted.push(path);
          // What PPMA answers once the newest model's bytes are gone: the older record is what it
          // can offer now, and the bound engine is untouched because it was not the one deleted.
          return Response.json(
            {{...local, installed_model: "llama3.2:3b", reclaimable_bytes: 4_096}});
        }}
        const replies = {{
          "/_local/engines": [{{slot: "main", kind: "openai", model: "api", status: "works"}}],
          "/_local/engines/dispatch": [],
          "/_local/routing": {{settings: {{enabled: true}}, local, api_ready: true}},
          "/_local/routing/diagnostics": {{}},
          "/_local/routing/local/candidates": {{"candidates": []}},
          "/_local/routing/local/install": {json.dumps(installs)},
        }};
        if (!(path in replies)) throw new Error("Unexpected request " + path);
        return Response.json(replies[path]);
      }};
      const {{setSetupToken}} = await import({json.dumps(client)});
      setSetupToken("owner");
      const {{renderModel}} = await import({json.dumps(model)});
      const root = new StubNode("root"); root.isConnected = true;
      renderModel(root); await new Promise(resolve => setImmediate(resolve));
      const chooser = () => walk(root).find(node => "data-local-model-select" in node.attrs);
      const labels = () => (chooser()?.children ?? []).map(option => text(option));
      const before = labels();
      // The owner picks the newest model in the chooser, then deletes it: the draft names a record
      // that is about to stop existing.
      await chooser().events.change[0]({{target: {{value: "qwen3:8b"}}}});
      const chosen = chooser().value;
      await walk(root).find(node => "data-local-delete" in node.attrs).events.click[0]();
      await walk(root).find(node => "data-local-delete-confirm" in node.attrs).events.click[0]();
      await new Promise(resolve => setImmediate(resolve));
      console.log(JSON.stringify({{
        deleted,
        before,
        chosen,
        after: labels(),
        kept: chooser()?.value ?? null,
        attachAfter: walk(root).some(node => "data-install-attach" in node.attrs),
        mentions: text(root).includes("qwen3:8b"),
      }}));
    """
    result = _run_node(script)
    assert result["deleted"] == ["/_local/routing/local/model"]
    assert result["before"] == ["qwen3:8b · Installed", "llama3.2:3b · Current"]
    assert result["chosen"] == "qwen3:8b"
    # The deleted model keeps no row, no attach button and no mention anywhere on the card.
    assert result["after"] == ["llama3.2:3b · Current"]
    assert result["kept"] == "llama3.2:3b"
    assert result["attachAfter"] is False
    assert result["mentions"] is False
