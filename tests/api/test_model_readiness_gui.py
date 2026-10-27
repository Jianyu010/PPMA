"""Home feedback follows main-engine readiness without making inference calls (#679)."""

import json
import shutil
import subprocess

import pytest

from ppma.api.gui import ASSETS


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_waiting_ready_preview_and_unknown_states_update_home_and_stop_polling() -> None:
    script = """
      import assert from "node:assert/strict";
      class TestNode {
        constructor(tag,text=null) {
          this.tag=tag; this.text=text; this.children=[]; this.attrs={};
          this.dataset={}; this.style={}; this.events={}; this.className="";
        }
        append(child) { this.children.push(child); }
        replaceChildren() { this.children=[]; }
        setAttribute(k,v) { this.attrs[k]=v; }
        addEventListener(k,fn) { this.events[k]=fn; }
        querySelectorAll() { return []; }
        querySelector() { return null; }
        get textContent() { return this.text ?? this.children.map(c=>c.textContent).join(""); }
      }
      globalThis.Node=TestNode;
      globalThis.document={activeElement:null, body:new TestNode("body"),
        createElement:t=>new TestNode(t), createElementNS:(_,t)=>new TestNode(t),
        createTextNode:t=>new TestNode("text",t)};
      const events=new Map();
      globalThis.window={location:{search:""}, setTimeout, clearTimeout,
        addEventListener:(type,fn)=>events.set(type,fn),
        removeEventListener:type=>events.delete(type),
        dispatchEvent:event=>events.get(event.type)?.()};
      const requests=[];
      let views=[{slot:"main",kind:null,status:"not_configured"}];
      let failure=false;
      let preview=false;
      globalThis.fetch=async (url, options)=>{
        requests.push(url);
        if(url==="/_local/engines/main" && options.method==="PUT") return Response.json(views[0]);
        if(url==="/_local/engines" || url==="/_local/engines/health") {
          if(failure) return new Response("unavailable",{status:503});
          if(preview) return new Response("missing",{status:404});
          return Response.json(views);
        }
        if(url==="/_local/feed") return Response.json([]);
        if(url==="/_local/feed/events") return new Response(new ReadableStream({
          start(controller) {
            options.signal.addEventListener("abort",()=>controller.close());
          }
        }),{headers:{"Content-Type":"text/event-stream"}});
        throw Error("Unexpected request "+url);
      };
      const client=await import(__CLIENT__); client.setSetupToken("owner");
      const readiness=await import(__READY__);
      assert.equal(readiness.classifyModel([
        {slot:"main",kind:"openai",status:"works"},
        {slot:"system1",kind:"openai",status:"failing"}],true),"ready");
      assert.equal(readiness.classifyModel([],true),"unknown");
      assert.equal(readiness.classifyModel([],false),"preview");
      const {renderFeed}=await import(__FEED__);
      const root=new TestNode("root"); let linked=0;
      const feed=renderFeed(root,{openApps:()=>{},linked:()=>linked});
      const stop=readiness.watchModel();
      const flush=async()=>{await new Promise(r=>setImmediate(r));};
      try {
        await flush(); await flush();
        assert.equal(document.body.dataset.modelState,"waiting");
        assert.match(root.textContent,/PPMA is waiting for its model/);
        assert.match(root.textContent,/Events are still recorded/);
        linked=2; feed.setLinked(2);
        assert.match(root.textContent,/PPMA is waiting for its model/);
        views=[{slot:"main",kind:"openai",status:"works"}];
        await client.engines.update("main",{kind:"openai",model:"test"});
        await flush(); await flush();
        assert.equal(document.body.dataset.modelState,"ready");
        assert.match(root.textContent,/PPMA is listening/);
        failure=true;
        window.dispatchEvent(new Event("ppma:engines-changed")); await flush(); await flush();
        assert.equal(document.body.dataset.modelState,"unknown");
        assert.doesNotMatch(root.textContent,/Events are still recorded/);
        failure=false; preview=true;
        window.dispatchEvent(new Event("ppma:engines-changed")); await flush(); await flush();
        assert.equal(document.body.dataset.modelState,"preview");
        assert.match(root.textContent,/PPMA preview/);
        assert.doesNotMatch(root.textContent,/Events are still recorded/);
        assert(requests.every(url=>!url.includes("/test")&&!url.includes("/completions")));
      } finally { stop(); feed.dispose(); }
      assert.equal(events.has("ppma:engines-changed"),false);
    """
    for marker, filename in [
        ("__CLIENT__", "client.js"),
        ("__READY__", "readiness.js"),
        ("__FEED__", "feed.js"),
    ]:
        script = script.replace(marker, json.dumps((ASSETS / "js" / filename).as_uri()))
    subprocess.run(["node", "--input-type=module", "-e", script], check=True, timeout=20)
