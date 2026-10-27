"""Dismissing a delivered notice or brief in the PPMA app's feed (#647).

It is the inbox's own UI state: ``POST /_local/feed/{id}/dismiss`` marks the item ``dismissed`` in
``/_local/feed``, also after a restart, and records no ledger message and no Core commit.
"""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from ppma.api import dismissals as dismissals_module
from ppma.api.dismissals import Dismissals
from ppma.api.gui import ASSETS
from ppma.api.local import LOCAL_SPACE
from ppma.core.records import INBOX_APP
from tests.api import helpers
from tests.api import system_helpers as v0
from tests.api.test_inbox import _agent, _ask, _feed, _first, _outcomes, _question, _saved


async def _dismiss(app: FastAPI, item_id: str) -> helpers.Response:
    return await helpers.request(
        app, "POST", f"/_local/feed/{item_id}/dismiss", headers=helpers.AUTH
    )


async def _listed(app: FastAPI, item_id: str) -> dict[str, Any]:
    return next(i for i in await _feed(app) if i["id"] == item_id)


@pytest.mark.anyio
async def test_a_dismissed_notice_reads_dismissed_also_after_a_restart(tmp_path: Path) -> None:
    agent = _agent(lambda: v0.notify([], target=INBOX_APP, title="Tennis noted"))
    async with v0.v0_backend(tmp_path, agent) as app:
        await _saved(app)
        notice = await v0.wait_for(lambda: _first(app))
        assert notice["status"] == "delivered"
        await v0.wait_for(lambda: _outcomes(app))
        assert await app.state.runtime.settle(10.0)
        ledger = await v0.ledger_messages(app, space=LOCAL_SPACE)

        response = await _dismiss(app, notice["id"])
        assert response.status == 202, response.body
        assert response.json()["status"] == "dismissed"
        assert (await _listed(app, notice["id"]))["status"] == "dismissed"
        assert await app.state.runtime.settle(10.0)
        # No event, no outcome, no commit: the Core still holds the notice as delivered.
        assert await v0.ledger_messages(app, space=LOCAL_SPACE) == ledger
        held = await app.state.views.feed_items(LOCAL_SPACE)
        assert next(i for i in held if i["id"] == notice["id"])["status"] == "delivered"

    async with v0.v0_backend(tmp_path, agent) as app:
        assert await app.state.runtime.settle(10.0)
        assert (await _listed(app, notice["id"]))["status"] == "dismissed"
        assert await v0.ledger_messages(app, space=LOCAL_SPACE) == ledger


@pytest.mark.anyio
async def test_a_brief_can_be_dismissed(tmp_path: Path) -> None:
    brief = {
        "target": INBOX_APP,
        "type": "ui.deliver_brief",
        "args": {"title": "Your week", "body_markdown": "Three runs, one rest day."},
        "about": [],
        "confidence": 0.9,
        "reason": "the weekly brief",
    }
    async with v0.v0_backend(tmp_path, _agent(lambda: brief)) as app:
        await _saved(app)
        item = await v0.wait_for(lambda: _first(app))
        assert item["kind"] == "brief"
        response = await _dismiss(app, item["id"])
        assert response.status == 202, response.body
        assert (await _listed(app, item["id"]))["status"] == "dismissed"


@pytest.mark.anyio
async def test_a_question_still_dismisses_through_its_outcome(tmp_path: Path) -> None:
    async with v0.v0_backend(tmp_path, _agent(_ask)) as app:
        await _saved(app)
        question = await v0.wait_for(lambda: _question(app))
        response = await _dismiss(app, question["id"])
        assert response.status == 202, response.body
        await v0.wait_for(lambda: _question(app, "dismissed"))
        assert await _outcomes(app) == [{"status": "dismissed", "path": "asked"}]
        assert not (tmp_path / "data" / "inbox" / "dismissed.json").exists()


@pytest.mark.anyio
async def test_an_unknown_item_is_not_found(tmp_path: Path) -> None:
    async with v0.v0_backend(tmp_path, _agent(_ask)) as app:
        response = await _dismiss(app, "01J00000000000000000000000")
        assert response.status == 404, response.body


@pytest.mark.anyio
async def test_the_store_keeps_the_newest_ids_and_survives_a_bad_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dismissals_module, "KEPT", 2)
    path = tmp_path / "inbox" / "dismissed.json"
    store = Dismissals(path)
    for command_id in ("a", "b", "c"):
        await store.add(command_id)
    assert json.loads(path.read_text()) == {"dismissed": ["b", "c"]}
    assert path.stat().st_mode & 0o777 == 0o600
    reopened = Dismissals(path)
    assert "a" not in reopened
    assert "c" in reopened

    path.write_text("not json")
    assert not Dismissals(path)  # unreadable: nothing dismissed, and the server still starts


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_notices_and_briefs_have_dismiss_and_leave_the_feed() -> None:
    feed = (ASSETS / "js" / "feed.js").as_uri()
    client = (ASSETS / "js" / "client.js").as_uri()
    script = """
      import assert from "node:assert/strict";
      class TestNode {
        constructor(tag, text = null) {
          this.tag = tag; this.text = text; this.children = []; this.attrs = {};
          this.events = {}; this.dataset = {}; this.style = {}; this.className = "";
        }
        append(child) { child.parent = this; this.children.push(child); }
        // Keyed reconciliation (#1528) needs the moves a browser does: insert, detach, remove.
        insertBefore(child, ref) {
          const from = child.parent?.children.indexOf(child) ?? -1;
          if (from >= 0) child.parent.children.splice(from, 1);
          const at = ref == null ? this.children.length : this.children.indexOf(ref);
          this.children.splice(at < 0 ? this.children.length : at, 0, child);
          child.parent = this;
          return child;
        }
        remove() {
          const from = this.parent?.children.indexOf(this) ?? -1;
          if (from >= 0) this.parent.children.splice(from, 1);
          this.parent = null;
        }
        replaceChildren() {
          for (const child of this.children) child.parent = null;
          this.children = [];
        }
        setAttribute(k, v) { this.attrs[k] = v; }
        removeAttribute(k) { delete this.attrs[k]; }
        addEventListener(k, fn) { this.events[k] = fn; }
        flatten() { return [this, ...this.children.flatMap(c => c.flatten())]; }
        get textContent() { return this.text ?? this.children.map(c => c.textContent).join(""); }
        querySelectorAll(q) { return []; }
        querySelector(q) { return null; }
        scrollIntoView() {}
      }
      globalThis.Node = TestNode;
      globalThis.document = {activeElement:null, createElement:t=>new TestNode(t),
        createElementNS:(_,t)=>new TestNode(t), createTextNode:t=>new TestNode("text",t)};
      globalThis.CSS = {escape:v=>v};
      globalThis.window = {location:{search:""}, localStorage:{getItem:()=>"en"},
        setTimeout, clearTimeout};
      const base = {severity:"info", body:"", created_at:"2026-10-18T11:00:00Z"};
      const notice = {...base, id:"n1", kind:"notification", status:"delivered", title:"Noted"};
      const brief = {...base, id:"b1", kind:"brief", status:"delivered", title:"Your week"};
      const request = {...base, id:"r1", kind:"request", status:"done", title:"Received"};
      let upstream = [notice, brief, request];
      const posted = [];
      globalThis.fetch = async (url, init = {}) => {
        if (url === "/_local/feed") return Response.json(upstream);
        if (url === "/_local/feed/events") return new Response(new ReadableStream({
          start() {},
        }), {status:200,headers:{"Content-Type":"text/event-stream"}});
        if (url === "/_local/feed/n1/dismiss" && init.method === "POST") {
          posted.push(url);
          upstream = upstream.map(i => i.id === "n1" ? {...i, status:"dismissed"} : i);
          return Response.json({...notice, status:"dismissed"}, {status:202});
        }
        throw Error("Unexpected " + url);
      };
      const {setSetupToken} = await import(__CLIENT__); setSetupToken("owner");
      const {renderFeed} = await import(__FEED__);
      const root = new TestNode("root");
      const app = renderFeed(root,{openApps:()=>{},linked:()=>1});
      const flush = async () => { await new Promise(resolve => setImmediate(resolve)); };
      const card = id => root.flatten().find(n=>n.tag==="article"&&n.dataset.item===id);
      const button = (node,text) => node?.flatten().find(n=>n.tag==="button"&&n.textContent===text);
      await flush(); await flush();
      assert.ok(button(card("n1"),"Dismiss"), "a notice has Dismiss");
      assert.ok(button(card("b1"),"Dismiss"), "a brief has Dismiss");
      assert.equal(button(card("r1"),"Dismiss"), undefined, "a request has none");
      button(card("n1"),"Dismiss").events.click();
      assert.equal(card("n1"), undefined, "the notice leaves the feed at once");
      await flush(); await flush();
      assert.deepEqual(posted, ["/_local/feed/n1/dismiss"]);
      assert.equal(card("n1"), undefined);
      assert.ok(card("b1"));
      app.dispose(); console.log("ok");
    """.replace("__FEED__", json.dumps(feed)).replace("__CLIENT__", json.dumps(client))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
