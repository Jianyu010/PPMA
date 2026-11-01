"""Browser-free Feed UI regression tests for disclosure, reasons and replies (#683/#686/#788)."""

import json
import shutil
import subprocess

import pytest

from ppma.api.gui import ASSETS


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
@pytest.mark.parametrize("escaped", [False, True])
def test_feed_long_body_details_preserve_content_and_open_state_across_updates(
    escaped: bool,
) -> None:
    feed = (ASSETS / "js" / "feed.js").as_uri()
    client = (ASSETS / "js" / "client.js").as_uri()
    artifact_link = "[brief.md](/_local/artifacts/task/" + "a" * 64 + "?space=me)"
    if escaped:
        artifact_link = artifact_link.replace("(", r"\(").replace("_", r"\_")
    script = (
        """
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
        removeAttribute(k) { delete this.attrs[k]; }
        replaceChildren() {
          for (const child of this.children) child.parent = null;
          this.children = [];
        }
        setAttribute(k, v) { this.attrs[k] = v; }
        addEventListener(k, fn) { this.events[k] = fn; }
        flatten() { return [this, ...this.children.flatMap(c => c.flatten())]; }
        get textContent() { return this.text ?? this.children.map(c => c.textContent).join(""); }
        querySelectorAll(q) { if (q === ".free-text textarea") return []; throw Error(q); }
        querySelector(q) { return null; }
        scrollIntoView() {}
      }
      globalThis.Node = TestNode;
      globalThis.document = {activeElement:null, createElement:t=>new TestNode(t),
        createElementNS:(_,t)=>new TestNode(t), createTextNode:t=>new TestNode("text",t)};
      globalThis.CSS = {escape:v=>v};
      let streamController;
      globalThis.window = {location:{search:""}, localStorage:{getItem:()=>"en"},
        setTimeout, clearTimeout};
      const long = "A real pending question with enough context. " + "x".repeat(260) +
        "\\nSecond paragraph contains the full tail.";
      const short = {id:"short",kind:"notification",status:"done",severity:"info",
        title:"Short",body:"brief",created_at:"2026-10-18T11:00:00Z"};
      const edge = {...short,id:"edge",title:"At the preview limit",body:"e".repeat(240)};
      const html = {...short,id:"html",title:"Text stays text",body:"<script>alert(1)</script>"};
      const question = {id:"long",kind:"question",status:"pending",severity:"warning",
        title:"Choose a plan",body:long,options:["Keep it","Change it"],allow_free_text:false,
        decision_id:"d1",created_at:"2026-10-18T11:00:00Z"};
      const artifact = {...short, id:"artifact", body:__ARTIFACT__};
      const external = {...short, id:"external", body:"[evil](https://example.com" +
        "/_local/artifacts/task/" + "a".repeat(64) + ")"};
      const invalid = {...short, id:"invalid", body:"[bad](/_local/artifacts/task/not-a-hash)"};
      const publish = {...question, id:"publish", kind:"confirmation", tool:"inbox.deliver_mission",
        title:"Publish mission as draft PR?", choices:[{label:"Allow"},{label:"Don't allow"}]};
      const receipt = {...short, id:"receipt", delivery_url:"https://github.com/owner/repo/pull/7"};
      let upstream = [short, edge, html, question, artifact, external, invalid, publish, receipt];
      globalThis.fetch = async url => {
        if (url === "/_local/feed") return Response.json(upstream);
        if (url === "/_local/feed/events") return new Response(new ReadableStream({
          start(controller) { streamController = controller; },
        }), {status:200,headers:{"Content-Type":"text/event-stream"}});
        throw Error("Unexpected " + url);
      };
      const {setSetupToken} = await import(__CLIENT__); setSetupToken("owner");
      const {renderFeed} = await import(__FEED__);
      const root = new TestNode("root");
      const app = renderFeed(root,{openApps:()=>{},linked:()=>1});
      const flush = async () => { await new Promise(resolve => setImmediate(resolve)); };
      const card = id => root.flatten().find(n=>n.tag==="article"&&n.dataset.item===id);
      const button = (node,text) => node.flatten().find(n=>n.tag==="button"&&n.textContent===text);
      await flush(); await flush();
      assert.ok(button(card("artifact"),"Download brief.md"), "artifact action is accessible");
      assert.ok(button(card("publish"),"Publish draft PR"));
      assert.ok(button(card("publish"),"Cancel"));
      assert.ok(card("publish").textContent.includes("Second paragraph contains the full tail."));
      const pr = card("receipt").flatten().find(
        n=>n.tag==="a"&&n.textContent==="Open pull request");
      assert.equal(pr.attrs.href, receipt.delivery_url);
      assert.equal(button(card("external"),"Download evil"),undefined);
      assert.equal(button(card("invalid"),"Download bad"),undefined);
      assert.equal(button(card("short"),"Details"),undefined,"short body has no toggle");
      assert.equal(button(card("edge"),"Details"),undefined,"threshold itself has no toggle");
      assert.equal(button(card("html"),"Details"),undefined,"markup-looking text stays plain text");
      assert.ok(card("html").textContent.includes("<script>alert(1)</script>"));
      assert.ok(button(card("long"),"Details"),"long question also gets Details");
      assert.ok(button(card("long"),"Keep it"));
      let body = card("long").flatten().find(n=>n.className.includes("card-body"));
      assert.ok(body.textContent.length < long.length);
      assert.ok(!body.textContent.includes("Second paragraph"));
      assert.ok(body.className.includes("preview"));
      let details = button(card("long"),"Details");
      assert.equal(details.attrs["aria-expanded"],"false");
      assert.ok(details.attrs["aria-describedby"]);
      details.events.click();
      body = card("long").flatten().find(n=>n.className.includes("card-body"));
      assert.equal(body.textContent,long,"Details reveals the exact complete plain text safely");
      assert.ok(button(card("long"),"Show less"));
      assert.equal(button(card("long"),"Why?") !== undefined,true,"Why remains independent");
      upstream = [{...question,title:"Updated title"},short];
      const frame = "data: " + JSON.stringify(upstream) + "\\n\\n";
      streamController.enqueue(new TextEncoder().encode(frame));
      await flush(); await flush();
      body = card("long").flatten().find(n=>n.className.includes("card-body"));
      assert.equal(body.textContent,long,"SSE redraw preserves open Details state by item id");
      assert.equal(button(card("long"),"Show less").attrs["aria-expanded"],"true");
      button(card("long"),"Show less").events.click();
      assert.ok(button(card("long"),"Details"));
      app.dispose(); streamController.close(); console.log("ok");
    """.replace("__FEED__", json.dumps(feed))
        .replace("__CLIENT__", json.dumps(client))
        .replace("__ARTIFACT__", json.dumps(artifact_link))
    )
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


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_feed_deduplicates_only_identical_basis_entries() -> None:
    feed = (ASSETS / "js" / "feed.js").as_uri()
    script = """
      globalThis.window = {location:{search:""}};
      const {distinctBasis} = await import(__FEED__);
      const a = {kind:"event", ref:"event-1", note:"Same source"};
      const b = {kind:"event", ref:"event-2", note:"Same source"};
      const c = {kind:"decision", ref:"event-1", note:"Same source"};
      const result = distinctBasis([a, {...a}, b, c, {...b}]);
      console.log(JSON.stringify(result));
    """.replace("__FEED__", json.dumps(feed))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [
        {"kind": "event", "ref": "event-1", "note": "Same source"},
        {"kind": "event", "ref": "event-2", "note": "Same source"},
        {"kind": "decision", "ref": "event-1", "note": "Same source"},
    ]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_feed_multiline_reply_has_immediate_feedback_and_no_duplicate_submission() -> None:
    feed = (ASSETS / "js" / "feed.js").as_uri()
    client = (ASSETS / "js" / "client.js").as_uri()
    script = """
      import assert from "node:assert/strict";

      class TestNode {
        constructor(tag, text = null) {
          this.tag = tag; this.text = text; this.children = [];
          this.attrs = {}; this.events = {}; this.dataset = {}; this.style = {};
          this.className = ""; this.selectionStart = 0; this.selectionEnd = 0;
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
        removeAttribute(k) { delete this.attrs[k]; }
        replaceChildren() {
          for (const child of this.children) child.parent = null;
          this.children = [];
        }
        setAttribute(k, v) { this.attrs[k] = v; }
        addEventListener(k, fn) { this.events[k] = fn; }
        flatten() { return [this, ...this.children.flatMap(c => c.flatten())]; }
        get textContent() {
          return this.text ?? this.children.map(c => c.textContent).join("");
        }
        get value() {
          return this._value ?? (this.tag === "textarea"
            ? this.textContent : this.attrs.value ?? "");
        }
        set value(value) { this._value = value; }
        get scrollHeight() { return 70 + this.value.length; }
        focus() { document.activeElement = this; }
        setSelectionRange(start, end) { this.selectionStart = start; this.selectionEnd = end; }
        querySelectorAll(query) {
          if (query === ".free-text textarea")
            return this.flatten().filter(n => n.tag === "textarea");
          throw Error("Unexpected selector: " + query);
        }
        querySelector(query) {
          const match = query.match(/^\\[data-draft="(.*)"\\]$/);
          if (match) return this.flatten().find(n => n.dataset.draft === match[1]) ?? null;
          return null;
        }
        scrollIntoView() {}
      }
      globalThis.Node = TestNode;
      globalThis.document = {
        activeElement: null,
        createElement: tag => new TestNode(tag),
        createElementNS: (_, tag) => new TestNode(tag),
        createTextNode: text => new TestNode("text", text),
      };
      globalThis.CSS = {escape: value => value};
      const timers = new Map();
      const timerDelays = [];
      let timerId = 0;
      globalThis.window = {
        location: {search:""},
        setTimeout: (fn, delay) => {
          timerDelays.push(delay); timers.set(++timerId, fn); return timerId;
        },
        clearTimeout: id => { timers.delete(id); },
      };

      const question = {
        id: "ask-1", kind: "question", status: "pending", severity: "info",
        title: "What should PPMA do?", body: "", options: null, allow_free_text: true,
        decision_id: "decision-1", created_at: "2026-10-18T11:00:00Z",
      };
      let upstream = [question], posts = 0, postResolve, streamController;
      let sentBody, stuckPosts = 0, dismissPosts = 0, dismissResolve;
      const optionBodies = [];
      const whyCalls = new Map();
      let rejectMissingAnswer;
      globalThis.fetch = async (url, options) => {
        if (url === "/_local/feed") return Response.json(upstream);
        if (url === "/_local/feed/ask-1/why") return Response.json({
          rationale: "Needs an answer", basis: [
            {kind:"event",ref:"1",note:"same"}, {kind:"event",ref:"1",note:"same"},
            {kind:"event",ref:"2",note:"same"},
          ],
        });
        if (/^\\/_local\\/feed\\/cache-\\d+\\/why$/.test(url)) {
          const id = url.split("/")[3];
          whyCalls.set(id, (whyCalls.get(id) ?? 0) + 1);
          return Response.json({rationale:"Cache reason", basis:[]});
        }
        if (url === "/_local/feed/events") {
          return new Response(new ReadableStream({
            start(controller) { streamController = controller; },
          }), {status:200, headers: {"Content-Type":"text/event-stream"}});
        }
        if (url === "/_local/feed/ask-1/answer") {
          posts++; sentBody = JSON.parse(options.body);
          return await new Promise(resolve => { postResolve = resolve; });
        }
        if (url === "/_local/feed/ask-2/answer") {
          stuckPosts++;
          return await new Promise(() => {}); // a hung server
        }
        if (url === "/_local/feed/ask-3/dismiss") {
          dismissPosts++;
          return await new Promise(resolve => { dismissResolve = resolve; });
        }
        if (url === "/_local/feed/ask-4/dismiss") {
          return Response.json({id:"ask-4",status:"dismissed"}, {status:202});
        }
        if (url === "/_local/feed/ask-5/answer") {
          optionBodies.push(JSON.parse(options.body));
          return Response.json({id:"ask-5",status:"pending"}, {status:202});
        }
        if (url === "/_local/feed/ask-6/answer") {
          return Response.json({id:"ask-6",status:"pending"}, {status:202});
        }
        if (url === "/_local/feed/ask-7/answer") {
          return await new Promise((_, reject) => { rejectMissingAnswer = reject; });
        }
        if (/^\\/_local\\/feed\\/discard-\\d+\\/dismiss$/.test(url)) {
          return Response.json({status:"dismissed"}, {status:202});
        }
        throw Error("Unexpected " + url);
      };
      const {setSetupToken} = await import(__CLIENT__);
      setSetupToken("owner");
      const {renderFeed} = await import(__FEED__);
      const root = new TestNode("root");
      const app = renderFeed(root, {openApps:() => {}, linked:() => 1});
      const flush = async () => { await new Promise(resolve => setImmediate(resolve)); };
      const find = (tag, className) => root.flatten().find(n =>
        n.tag === tag && (!className || n.className === className));

      await flush(); await flush();
      const why = root.flatten().find(n => n.tag === "button" && n.textContent === "Why?");
      assert.ok(why);
      why.events.click();
      await flush();
      const evidence = root.flatten().filter(n => n.tag === "li");
      assert.equal(evidence.length, 2, "Why keeps distinct refs, not repeated triples");
      assert.ok(evidence[0].textContent.includes("ref: 1"));
      assert.ok(evidence[1].textContent.includes("ref: 2"));
      assert.notEqual(evidence[0].textContent, evidence[1].textContent,
        "F13: same-note, distinct-ref evidence must not render identical rows");

      const area = find("textarea");
      assert.ok(area, "answer is a multiline textarea");
      area.value = "A detailed answer with multiple lines\\nand a second line";
      area.events.input({target:area});
      assert.equal(area.style.height.endsWith("px"), true, "input grows");
      const form = find("form", "free-text");
      assert.ok(form);
      form.events.submit({preventDefault() {}});
      form.events.submit({preventDefault() {}});
      assert.equal(posts, 1, "double send is suppressed");
      assert.equal(timerDelays.at(-1), 30000, "F9: HTTP send has a 30 s bound");
      assert.equal(find("textarea"), undefined, "answered field hides immediately");
      assert.ok(root.textContent.includes("Sending your reply"));
      assert.deepEqual(sentBody, {answer:area.value, option_index:null});

      postResolve(Response.json({...question,status:"answered",answer:sentBody}, {status:202}));
      await flush(); await flush();
      assert.ok(root.textContent.includes("Received. PPMA is acting on your reply"),
        "a stale pending read cannot restore the input");
      assert.equal(timerDelays.at(-1), 90000,
        "F9: accepted outcome gets a separate 90 s window");
      assert.equal(find("textarea"), undefined);
      // An incomplete/empty frame also cannot clear the accepted-reply guard.
      upstream = [];
      assert.ok(streamController);
      streamController.enqueue(new TextEncoder().encode("data: []\\n\\n"));
      await flush(); await flush();
      assert.ok(root.textContent.includes("Received. PPMA is acting on your reply"));
      assert.equal(find("textarea"), undefined);
      // A fresh server snapshot that still lists it as pending shows the bounded warning.
      streamController.enqueue(new TextEncoder().encode(
        "data: " + JSON.stringify([question]) + "\\n\\n"));
      await flush(); await flush();
      // Missing durable outcome cannot leave the question locked forever.
      assert.equal(timers.size, 1);
      [...timers.values()][0]();
      assert.ok(root.textContent.includes("has not confirmed"));
      assert.equal(find("textarea").value, area.value, "retry retains the original draft");
      assert.equal(posts, 1, "a timeout never auto-resends");
      upstream = [{...question,status:"answered",answer:sentBody}];
      assert.ok(streamController, "live feed stream connected");
      streamController.enqueue(new TextEncoder().encode(
        "data: " + JSON.stringify(upstream) + "\\n\\n"));
      await flush(); await flush();
      assert.ok(root.textContent.includes("You answered:"));
      assert.ok(!root.textContent.includes("has not confirmed"),
        "late confirmation clears the stale warning");
      assert.equal(find("textarea"), undefined);
      // A late stale pending frame must not roll back an observed terminal answer.
      streamController.enqueue(new TextEncoder().encode(
        "data: " + JSON.stringify([question]) + "\\n\\n"));
      await flush(); await flush();
      assert.ok(root.textContent.includes("You answered:"));
      assert.equal(find("textarea"), undefined);

      // The HTTP sending phase is also bounded, even when the POST never settles.
      const ask2 = {...question, id:"ask-2"};
      streamController.enqueue(new TextEncoder().encode(
        "data: " + JSON.stringify([ask2]) + "\\n\\n"));
      await flush(); await flush();
      const second = find("textarea");
      assert.ok(second);
      second.value = "still awaiting HTTP";
      second.events.input({target:second});
      find("form", "free-text").events.submit({preventDefault() {}});
      assert.equal(stuckPosts, 1);
      assert.ok(root.textContent.includes("Sending your reply"));
      assert.equal(timers.size, 1);
      [...timers.values()][0]();
      assert.ok(root.textContent.includes("Reply status unknown"));
      assert.equal(find("textarea").value, second.value);
      assert.equal(stuckPosts, 1, "timeout does not retry the request");

      // Dismiss uses the same guarded pending lifecycle; stale frames cannot reopen it.
      const ask3 = {...question, id:"ask-3"};
      streamController.enqueue(new TextEncoder().encode(
        "data: " + JSON.stringify([ask3]) + "\\n\\n"));
      await flush(); await flush();
      const dismiss = root.flatten().find(n => n.tag === "button" &&
        n.textContent === "Dismiss");
      assert.ok(dismiss);
      dismiss.events.click();
      dismiss.events.click();
      assert.equal(dismissPosts, 1, "rapid dismiss clicks are idempotently suppressed");
      assert.ok(root.textContent.includes("Dismissing this question"));
      dismissResolve(Response.json({...ask3,status:"dismissed"}, {status:202}));
      await flush(); await flush();
      assert.ok(root.textContent.includes("Dismissed. Waiting for PPMA"));
      streamController.enqueue(new TextEncoder().encode(
        "data: " + JSON.stringify([{...ask3,status:"dismissed"}]) + "\\n\\n"));
      await flush(); await flush();
      assert.equal(find("textarea"), undefined);
      streamController.enqueue(new TextEncoder().encode(
        "data: " + JSON.stringify([ask3]) + "\\n\\n"));
      await flush(); await flush();
      assert.equal(find("textarea"), undefined, "dismissed cannot re-open on a stale frame");
      assert.ok(!root.flatten().some(n => n.tag === "button" &&
        n.textContent === "Dismiss"), "dismissed stays non-actionable");

      // If a pending submission is absent on the wire, temporarily retain it only until timeout.
      const ask4 = {...question, id:"ask-4"};
      streamController.enqueue(new TextEncoder().encode(
        "data: " + JSON.stringify([ask4]) + "\\n\\n"));
      await flush(); await flush();
      const dismiss4 = root.flatten().find(n => n.tag === "button" &&
        n.textContent === "Dismiss");
      assert.ok(dismiss4);
      dismiss4.events.click();
      await flush(); await flush();
      streamController.enqueue(new TextEncoder().encode("data: []\\n\\n"));
      await flush(); await flush();
      assert.ok(root.textContent.includes("Dismissed. Waiting for PPMA"));
      assert.equal(timers.size, 1);
      [...timers.values()][0]();
      assert.ok(!root.textContent.includes("Dismissed. Waiting for PPMA"),
        "timed-out reinjected ghost card disappears");
      assert.equal(find("textarea"), undefined);
      assert.ok(root.textContent.includes("Could not confirm dismissal"),
        "F11: the removed ghost card must leave a visible warning");
      assert.ok(root.flatten().some(n => n.attrs.role === "alert" &&
        n.textContent.includes("ask-4") === false &&
        n.textContent.includes("What should PPMA do?")),
        "F11: an orphaned error is visible with the question title");

      // F12: choosing an option must not turn into free-text when its outcome times out.
      const ask5 = {...question, id:"ask-5", options:["Approve", "Reject"]};
      upstream = [ask5];
      streamController.enqueue(new TextEncoder().encode(
        "data: " + JSON.stringify(upstream) + "\\n\\n"));
      await flush(); await flush();
      const approve = root.flatten().find(n => n.tag === "button" && n.textContent === "Approve");
      assert.ok(approve);
      approve.events.click();
      await flush(); await flush();
      assert.deepEqual(optionBodies, [{answer:"Approve", option_index:0}]);
      assert.equal(timerDelays.at(-1), 90000);
      assert.equal(timers.size, 1);
      [...timers.values()][0]();
      assert.equal(find("textarea").value, "",
        "F12: option answers must not become a free-text draft after timeout");
      assert.ok(root.textContent.includes("has not confirmed"));
      const retryOption = root.flatten().find(n => n.tag === "button" &&
        n.textContent === "Approve");
      retryOption.events.click();
      await flush(); await flush();
      assert.deepEqual(optionBodies, [
        {answer:"Approve", option_index:0}, {answer:"Approve", option_index:0},
      ], "F12: a deliberate option retry keeps its original option_index");

      // F17: an accepted but unconfirmed reply times out while still on the wire.
      // Repeated visible snapshots must not lose the warning once the card leaves later.
      const ask6 = {...question, id:"ask-6", title:"Delayed warning"};
      upstream = [ask6];
      streamController.enqueue(new TextEncoder().encode(
        "data: " + JSON.stringify(upstream) + "\\n\\n"));
      await flush(); await flush();
      const draft6 = find("textarea");
      assert.ok(draft6);
      draft6.value = "Needs confirmation";
      draft6.events.input({target:draft6});
      find("form", "free-text").events.submit({preventDefault() {}});
      await flush(); await flush();
      assert.equal(timerDelays.at(-1), 90000, "accepted reply starts outcome timer");
      [...timers.values()].at(-1)();
      assert.ok(root.textContent.includes("has not confirmed"),
        "F17: uncertainty is visible on a still-listed card");
      const extra = {...question, id:"extra-keep", kind:"notification", status:"done"};
      upstream = [ask6, extra];
      streamController.enqueue(new TextEncoder().encode(
        "data: " + JSON.stringify(upstream) + "\\n\\n"));
      await flush(); await flush();
      upstream = [];
      streamController.enqueue(new TextEncoder().encode("data: []\\n\\n"));
      await flush(); await flush();
      assert.ok(root.flatten().some(n => n.attrs.role === "alert" &&
        n.textContent.includes("Delayed warning") &&
        n.textContent.includes("has not confirmed")),
        "F17: a later omitted card retains its accessible uncertainty notice");
      upstream = [{...ask6, status:"answered",
        answer:{answer:"Needs confirmation", option_index:null}}];
      streamController.enqueue(new TextEncoder().encode(
        "data: " + JSON.stringify(upstream) + "\\n\\n"));
      await flush(); await flush();
      assert.ok(!root.textContent.includes("has not confirmed"),
        "F17: a delayed terminal outcome clears the orphaned warning");

      // F10: recent terminal statuses stay protected but the cache cannot grow unbounded.
      const terminal = Array.from({length:260}, (_, i) => ({
        ...question, id:`closed-${i}`, status:"answered",
        answer:{answer:"Recorded", option_index:null},
      }));
      streamController.enqueue(new TextEncoder().encode(
        "data: " + JSON.stringify(terminal) + "\\n\\n"));
      await flush(); await flush();
      const stale = [0, 259].map(i => ({...terminal[i], status:"pending"}));
      streamController.enqueue(new TextEncoder().encode(
        "data: " + JSON.stringify(stale) + "\\n\\n"));
      await flush(); await flush();
      assert.equal(root.flatten().filter(n => n.tag === "textarea").length, 1,
        "F10: oldest cache entry evicts while recent terminal state remains guarded");

      // F14: a POST failure after the Feed omits the card must leave a visible error.
      const ask7 = {...question, id:"ask-7"};
      upstream = [ask7];
      streamController.enqueue(new TextEncoder().encode(
        "data: " + JSON.stringify(upstream) + "\\n\\n"));
      await flush(); await flush();
      const missingArea = find("textarea");
      assert.ok(missingArea);
      missingArea.value = "Keep this draft";
      missingArea.events.input({target:missingArea});
      find("form", "free-text").events.submit({preventDefault() {}});
      assert.ok(rejectMissingAnswer);
      upstream = [];
      streamController.enqueue(new TextEncoder().encode("data: []\\n\\n"));
      await flush(); await flush();
      // client.js normalizes a rejected fetch into "PPMA is not reachable" before Feed sees it.
      rejectMissingAnswer(new Error("offline"));
      await flush(); await flush();
      assert.ok(root.textContent.includes("Not sent: PPMA is not reachable"),
        "F14: the failed send warning survives a follow-up empty read");
      assert.ok(root.flatten().some(n => n.attrs.role === "alert" &&
        n.textContent.includes("Not sent: PPMA is not reachable")));

      // F15: evicting an orphan notice also evicts its unreachable error entry.
      for (let i = 0; i < 22; i++) {
        const gone = {...question, id:`discard-${i}`, title:`Dropped ${i}`};
        upstream = [gone];
        streamController.enqueue(new TextEncoder().encode(
          "data: " + JSON.stringify(upstream) + "\\n\\n"));
        await flush(); await flush();
        const dismissButton = root.flatten().find(n => n.tag === "button" &&
          n.textContent === "Dismiss");
        assert.ok(dismissButton);
        dismissButton.events.click();
        await flush(); await flush();
        upstream = [];
        streamController.enqueue(new TextEncoder().encode("data: []\\n\\n"));
        await flush(); await flush();
        [...timers.values()].at(-1)();
      }
      assert.ok(!root.textContent.includes("Dropped 0:"),
        "F15: first detached notice is evicted when the cache exceeds 20");
      assert.ok(root.textContent.includes("Dropped 21:"));
      const first = {...question, id:"discard-0", title:"Dropped 0"};
      streamController.enqueue(new TextEncoder().encode(
        "data: " + JSON.stringify([first]) + "\\n\\n"));
      await flush(); await flush();
      const firstCard = root.flatten().find(n => n.tag === "article" &&
        n.dataset.item === "discard-0");
      assert.ok(firstCard);
      assert.ok(!firstCard.textContent.includes("Could not confirm dismissal"),
        "F15: the evicted item must not resurrect an orphaned error");
      // F18: only 250 Why? requests are retained by the client-side cache.
      for (let i = 0; i < 252; i++) {
        const item = {...question, id:`cache-${i}`};
        upstream = [item];
        streamController.enqueue(new TextEncoder().encode(
          "data: " + JSON.stringify(upstream) + "\\n\\n"));
        await flush(); await flush();
        const cacheCard = root.flatten().find(n => n.tag === "article" &&
          n.dataset.item === item.id);
        const whyButton = cacheCard?.flatten().find(n => n.tag === "button" &&
          n.textContent === "Why?");
        assert.ok(whyButton, "F18: open Why? on the target card, not an older pending card");
        whyButton.events.click();
        await flush();
        whyButton.events.click();
      }
      assert.equal(whyCalls.get("cache-0"), 1);
      upstream = [{...question, id:"cache-0"}];
      streamController.enqueue(new TextEncoder().encode(
        "data: " + JSON.stringify(upstream) + "\\n\\n"));
      await flush(); await flush();
      const oldestCard = root.flatten().find(n => n.tag === "article" &&
        n.dataset.item === "cache-0");
      const again = oldestCard?.flatten().find(n => n.tag === "button" &&
        n.textContent === "Why?");
      assert.ok(again);
      again.events.click();
      await flush();
      assert.equal(whyCalls.get("cache-0"), 2,
        "F18: an evicted explanation is fetched again, not cached without bound");

      // F19: an opened Why? panel is forgotten when its card leaves the Feed.
      // Returning cards must not auto-open explanations from a stale ID set.
      const openCard = root.flatten().find(n => n.tag === "article" &&
        n.dataset.item === "cache-0");
      assert.ok(openCard?.flatten().some(n => n.className === "why"),
        "F19: the open panel renders on the new DOM tree");
      upstream = [];
      streamController.enqueue(new TextEncoder().encode("data: []\\n\\n"));
      await flush(); await flush();
      upstream = [{...question, id:"cache-0"}];
      streamController.enqueue(new TextEncoder().encode(
        "data: " + JSON.stringify(upstream) + "\\n\\n"));
      await flush(); await flush();
      const returned = root.flatten().find(n => n.tag === "article" &&
        n.dataset.item === "cache-0");
      assert.ok(returned);
      assert.ok(!returned.flatten().some(n => n.className === "why"),
        "F19: a disappeared-and-returned card has its Why panel closed");

      app.dispose();
      streamController.close();
      console.log("ok");
    """.replace("__FEED__", json.dumps(feed)).replace("__CLIENT__", json.dumps(client))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_request_box_spins_shows_the_request_at_once_and_keeps_text_on_failure() -> None:
    """#739: Ask spins while PPMA takes the request in; once it has, the request's card shows
    at once (before the feed is read again) with "Received", and a failed send keeps the text."""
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
        removeAttribute(k) { delete this.attrs[k]; }
        replaceChildren() {
          for (const child of this.children) child.parent = null;
          this.children = [];
        }
        setAttribute(k, v) { this.attrs[k] = v; }
        addEventListener(k, fn) { this.events[k] = fn; }
        flatten() { return [this, ...this.children.flatMap(c => c.flatten())]; }
        get textContent() { return this.text ?? this.children.map(c => c.textContent).join(""); }
        querySelectorAll(q) { if (q === ".free-text textarea") return []; throw Error(q); }
        querySelector() { return null; }
        scrollIntoView() {}
      }
      globalThis.Node = TestNode;
      globalThis.document = {activeElement:null, createElement:t=>new TestNode(t),
        createElementNS:(_,t)=>new TestNode(t), createTextNode:t=>new TestNode("text",t)};
      globalThis.CSS = {escape:v=>v};
      globalThis.window = {location:{search:""}, setTimeout, clearTimeout};
      let post = null, feedReads = 0, holdFeed = null, budgetWrites = [];
      globalThis.fetch = async (url, init = {}) => {
        if (url === "/_local/interruptions") {
          if (init.method === "PUT") budgetWrites.push(JSON.parse(init.body));
          return Response.json({ pinned_cap: 4 });
        }
        if (url === "/_local/requests") return new Promise((resolve) => { post = resolve; });
        if (url === "/_local/feed") {
          feedReads += 1;
          if (holdFeed) await holdFeed;
          return Response.json([]);
        }
        if (url === "/_local/feed/events") return new Response(new ReadableStream({start() {}}),
          {status:200,headers:{"Content-Type":"text/event-stream"}});
        throw Error("Unexpected " + url);
      };
      const {setSetupToken} = await import(__CLIENT__); setSetupToken("owner");
      const {renderFeed} = await import(__FEED__);
      const root = new TestNode("root");
      const app = renderFeed(root,{openApps:()=>{},linked:()=>1});
      const flush = async () => {
        for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r));
      };
      await flush();
      const box = () => root.flatten().find(n => n.tag === "form" && n.className === "request-box");
      const input = () => box().flatten().find(n => n.tag === "input");
      const ask = () => box().flatten().find(n => n.tag === "button");
      const type = (text) => input().events.input({target:{value:text}});
      const submit = () => box().events.submit({preventDefault(){}});

      type("Plan my week"); submit();
      assert.ok(ask().textContent.includes("Sending"), "Ask says Sending at once");
      assert.ok(ask().flatten().some(n => n.className === "spinner"), "and spins");
      assert.equal(ask().attrs["aria-busy"], "true");
      assert.equal(input().value, "Plan my week", "the text stays while sending");

      let release; holdFeed = new Promise(r => { release = r; });
      post(Response.json({id:"01REQ", text:"Plan my week"}, {status:202}));
      await flush();
      const card = root.flatten().find(n => n.tag === "article" && n.dataset.item === "01REQ");
      assert.ok(card, "the request shows before the feed read answers");
      assert.ok(card.textContent.includes("Received"));
      assert.ok(card.textContent.includes("PPMA is thinking about it"));
      assert.equal(input().value, "", "the box is empty only once PPMA has the request");
      assert.equal(ask().textContent, "Ask");
      release(); await flush();
      assert.ok(root.flatten().some(n => n.tag === "article" && n.dataset.item === "01REQ"),
        "kept while the feed has not listed it yet");
      // #965 review F1: past its minute the card goes, though the feed never listed it.
      const realNow = Date.now; Date.now = () => realNow() + 61000;
      app.focus("nothing"); await flush(); // another read of the same (empty) feed
      Date.now = realNow;
      assert.ok(!root.flatten().some(n => n.tag === "article" && n.dataset.item === "01REQ"),
        "a sent request is shown for a minute at most");

      type("Book the dentist"); submit();
      post(new Response(JSON.stringify({detail:"PPMA is restarting"}),
        {status:503, headers:{"Content-Type":"application/json"}}));
      await flush();
      assert.equal(input().value, "Book the dentist", "a failed send keeps the text");
      assert.ok(box().textContent.includes("Not sent: PPMA is restarting"));
      type("Don't bother me before 8"); submit();
      const proposal = {pinned_quiet_hours: {start:"22:00", end:"08:00"}, pinned_cap:0};
      post(Response.json({proposal}, {status:202}));
      await flush();
      assert.equal(budgetWrites.length, 0, "a proposal never changes the owner's setting");
      const confirm = box().flatten().find(
        n => n.tag === "button" && n.textContent === "Confirm quiet hours");
      assert.ok(confirm, "the proposal offers an explicit confirmation");
      await confirm.events.click(); await flush();
      assert.deepEqual(budgetWrites, [{...proposal, pinned_cap:4}],
        "confirmation preserves a cap pin changed since the proposal");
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


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_an_apps_confirmation_is_answered_in_the_feed_with_its_digest() -> None:
    """#1650: an app's own confirmation needs the owner, shows its words, and posts the digest."""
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
        addEventListener(k, fn) { this.events[k] = fn; }
        flatten() { return [this, ...this.children.flatMap(c => c.flatten())]; }
        get textContent() { return this.text ?? this.children.map(c => c.textContent).join(""); }
        querySelectorAll(q) { if (q === ".free-text textarea") return []; throw Error(q); }
        querySelector(q) { return null; }
        scrollIntoView() {}
      }
      globalThis.Node = TestNode;
      globalThis.document = {activeElement:null, createElement:t=>new TestNode(t),
        createElementNS:(_,t)=>new TestNode(t), createTextNode:t=>new TestNode("text",t)};
      globalThis.CSS = {escape:v=>v};
      globalThis.window = {location:{search:""}, localStorage:{getItem:()=>"en"},
        setTimeout, clearTimeout};
      const asked = {id:"01ASKED",kind:"confirmation",app:"obsidian",status:"pending",
        severity:"info",title:"PPMA wants to: replace the note plan.md in the vault Notes",
        body:"-Ship on Thursday.\\n+Ship on Friday.",options:["Allow","Don't allow"],
        choices:[{label:"Allow",effect:"PPMA replaces plan.md now."},
                 {label:"Don't allow",effect:"Nothing is written."}],
        allow_free_text:false,decision_id:"d1",digest:"d".repeat(64),
        created_at:"2026-10-27T08:00:00Z"};
      let upstream = [asked];
      const posted = [];
      globalThis.fetch = async (url, init = {}) => {
        if (url === "/_local/feed") return Response.json(upstream);
        if (url === "/_local/feed/events") return new Response(new ReadableStream({start(){}}),
          {status:200,headers:{"Content-Type":"text/event-stream"}});
        if (url === "/_local/feed/01ASKED/confirm") {
          posted.push(JSON.parse(init.body)); upstream = [];
          return Response.json({...asked, status:"executed"});
        }
        throw Error("Unexpected " + url);
      };
      const {setSetupToken} = await import(__CLIENT__); setSetupToken("owner");
      const {renderFeed} = await import(__FEED__);
      const root = new TestNode("root");
      const app = renderFeed(root,{openApps:()=>{},linked:()=>1});
      const flush = async () => { await new Promise(resolve => setImmediate(resolve)); };
      const card = id => root.flatten().find(n=>n.tag==="article"&&n.dataset.item===id);
      const button = (node,text) => node.flatten().find(n=>n.tag==="button"&&n.textContent===text);
      await flush(); await flush();
      assert.ok(root.textContent.includes("Needs you"), "it waits for the owner");
      assert.ok(card("01ASKED").textContent.includes("obsidian asks first"));
      const body = card("01ASKED").flatten().find(n=>n.className.includes("card-body"));
      assert.ok(body.className.includes("card-body-exact"), "a diff keeps its columns");
      assert.equal(button(card("01ASKED"),"Allow").attrs.title, "PPMA replaces plan.md now.");
      assert.ok(button(card("01ASKED"),"Don't allow"));
      assert.ok(button(card("01ASKED"),"Dismiss"));
      button(card("01ASKED"),"Allow").events.click();
      await flush(); await flush(); await flush();
      assert.deepEqual(posted, [{action:"allow", digest:"d".repeat(64)}]);
      assert.equal(card("01ASKED"), undefined, "settled: gone from the feed");
      // #1660 F2: a question offering only "Don't allow" gets that button, and it says no.
      upstream = [{...asked, id:"01NOALLOW", options:["Don't allow"],
        choices:[{label:"Don't allow", effect:"Nothing is written."}]}];
      globalThis.fetch = async (url, init = {}) => {
        if (url === "/_local/feed") return Response.json(upstream);
        if (url === "/_local/feed/events") return new Response(new ReadableStream({start(){}}),
          {status:200,headers:{"Content-Type":"text/event-stream"}});
        if (url === "/_local/feed/01NOALLOW/confirm") {
          posted.push(JSON.parse(init.body)); upstream = [];
          return Response.json({...asked, id:"01NOALLOW", status:"rejected"});
        }
        throw Error("Unexpected " + url);
      };
      app.dispose();
      const again = renderFeed(root,{openApps:()=>{},linked:()=>1});
      await flush(); await flush();
      assert.equal(button(card("01NOALLOW"),"Allow"), undefined, "no Allow it does not offer");
      const only = button(card("01NOALLOW"),"Don't allow");
      assert.ok(only.className.includes("btn") && !only.className.includes("btn-primary"));
      only.events.click();
      await flush(); await flush(); await flush();
      assert.deepEqual(posted.at(-1), {action:"dont_allow", digest:"d".repeat(64)});
      again.dispose();
      // An unavailable response does not prove the app failed to perform the write.
      upstream = [asked];
      globalThis.fetch = async (url) => {
        if (url === "/_local/feed") return Response.json(upstream);
        if (url === "/_local/feed/events") return new Response(new ReadableStream({start(){}}),
          {status:200,headers:{"Content-Type":"text/event-stream"}});
        if (url === "/_local/feed/01ASKED/confirm") {
          return Response.json({detail:"The action may already have run"}, {status:502});
        }
        throw Error("Unexpected " + url);
      };
      const uncertain = renderFeed(root,{openApps:()=>{},linked:()=>1});
      await flush(); await flush();
      button(card("01ASKED"),"Allow").events.click();
      await flush(); await flush(); await flush();
      assert.ok(root.textContent.includes("Confirmation result unavailable:"));
      assert.ok(!root.textContent.includes("Not sent:"));
      uncertain.dispose(); console.log("ok");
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


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_a_withheld_publication_waits_in_the_feed_and_one_click_activates_it() -> None:
    """#2223: a record whose policy asks is shown as waiting, with one Activate that calls the
    owner route with its own delivery id — never a second door, and never twice."""
    feed = (ASSETS / "js" / "feed.js").as_uri()
    client = (ASSETS / "js" / "client.js").as_uri()
    script = r"""
      import assert from "node:assert/strict";
      class TestNode {
        constructor(tag, text = null) {
          this.tag = tag; this.text = text; this.children = []; this.attrs = {};
          this.events = {}; this.dataset = {}; this.style = {}; this.className = "";
          this.hidden = false;
        }
        append(child) { child.parent = this; this.children.push(child); }
        insertBefore(child, ref) {
          const from = child.parent?.children.indexOf(child) ?? -1;
          if (from >= 0) child.parent.children.splice(from, 1);
          const at = ref == null ? this.children.length : this.children.indexOf(ref);
          this.children.splice(at < 0 ? this.children.length : at, 0, child);
          child.parent = this; return child;
        }
        remove() {
          const from = this.parent?.children.indexOf(this) ?? -1;
          if (from >= 0) this.parent.children.splice(from, 1);
          this.parent = null;
        }
        replaceChildren() { for (const c of this.children) c.parent = null; this.children = []; }
        setAttribute(k, v) { this.attrs[k] = v; }
        addEventListener(k, fn) { this.events[k] = fn; }
        flatten() { return [this, ...this.children.flatMap(c => c.flatten())]; }
        get textContent() { return this.text ?? this.children.map(c => c.textContent).join(""); }
        querySelectorAll(q) { if (q === ".free-text textarea") return []; throw Error(q); }
        querySelector(q) { return null; }
        scrollIntoView() {}
      }
      globalThis.Node = TestNode;
      globalThis.document = {activeElement:null, createElement:t=>new TestNode(t),
        createElementNS:(_,t)=>new TestNode(t), createTextNode:t=>new TestNode("text",t)};
      globalThis.CSS = {escape:v=>v};
      const timers = new Map();
      let timerId = 0;
      globalThis.window = {location:{search:""}, localStorage:{getItem:()=>"en"},
        setTimeout: (fn, delay) => {
          timerId += 1; timers.set(timerId, {fn, delay}); return timerId;
        },
        clearTimeout: id => { timers.delete(id); }};
      const waiting = {id:"delivery.01ABC", kind:"notification", app:"inbox",
        tool:"inbox.deliver_mission", title:"Publication waiting for you",
        body:"https://github.com/owner/repo/pull/7", status:"pending", severity:"info",
        delivery_url:"https://github.com/owner/repo/pull/7", delivery_id:"01ABC",
        target:"github://owner/repo", promotion:"pending", promotion_kind:"draft",
        decision_id:"d1", created_at:"2026-10-31T08:00:00Z", options:null,
        allow_free_text:false, link:null, answer:null};
      const settled = {...waiting, id:"delivery.01DEF", delivery_id:"01DEF",
        status:"delivered", title:"Mission publication", promotion:"promoted",
        created_at:"2026-10-30T08:00:00Z"};
      let upstream = [settled, waiting];
      let posts = [];
      let refuse = false;
      let drop = false;
      let release = null;
      let gate = Promise.resolve();
      globalThis.fetch = async (url, init = {}) => {
        if (url === "/_local/feed") return Response.json(upstream);
        if (url === "/_local/feed/events") return new Response(new ReadableStream({start(){}}),
          {status:200, headers:{"Content-Type":"text/event-stream"}});
        if (url === "/_local/deliveries/01ABC/promote") {
          posts.push(init.method);
          if (refuse) {
            return Response.json({detail:"this delivery's target is set to never promote"},
              {status:409});
          }
          if (drop) throw new TypeError("fetch failed"); // the server may still have promoted
          await gate;
          upstream = [{...waiting, status:"delivered", title:"Mission publication",
            promotion:"promoted"}];
          return Response.json({...waiting, status:"delivered", promotion:"promoted"});
        }
        if (url === "/_local/feed/delivery.01ABC/dismiss") {
          return Response.json({detail:"the inbox is unavailable"}, {status:503});
        }
        throw Error("Unexpected " + url);
      };
      const {setSetupToken} = await import(__CLIENT__); setSetupToken("owner");
      const {renderFeed} = await import(__FEED__);
      const root = new TestNode("root");
      const app = renderFeed(root,{openApps:()=>{},linked:()=>1});
      const flush = async () => { await new Promise(resolve => setImmediate(resolve)); };
      const card = id => root.flatten().find(n=>n.tag==="article"&&n.dataset.item===id);
      const button = (node,text) => node.flatten().find(n=>n.tag==="button"&&n.textContent===text);
      const section = title => root.flatten().find(n=>n.className==="feed-section" &&
        n.children.some(c => c.tag === "h2" && c.textContent === title));
      await flush(); await flush();

      assert.ok(section("Needs you").flatten().includes(card("delivery.01ABC")),
        "a publication waiting for the owner is one PPMA needs them for");
      assert.ok(!section("Needs you").flatten().includes(card("delivery.01DEF")),
        "a settled publication is not waiting for anything");
      assert.ok(card("delivery.01ABC").textContent.includes("github://owner/repo"));
      const activate = button(card("delivery.01ABC"), "Activate");
      assert.ok(activate, "the card offers the owner's own activation");
      assert.equal(button(card("delivery.01ABC"), "Dismiss"), undefined,
        "a waiting activation is not dismissible before it is decided");
      assert.equal(button(card("delivery.01DEF"), "Activate"), undefined,
        "nothing to activate once the target made it live");

      let open = null;
      gate = new Promise(resolve => { open = resolve; });
      activate.events.click();
      activate.events.click();
      await flush();
      assert.deepEqual(posts, ["POST"], "one click sends one request, however fast it is repeated");
      assert.ok(card("delivery.01ABC").textContent.includes("Activating…"));
      assert.equal(button(card("delivery.01ABC"), "Activate"), undefined,
        "the button is not offered while its own request is in flight");
      open();
      await flush(); await flush(); await flush();
      assert.equal(button(card("delivery.01ABC"), "Activate"), undefined,
        "the committed record settles the card");
      assert.ok(!card("delivery.01ABC").textContent.includes("Activating…"),
        "the card follows the record, not the click that is still in flight");
      assert.equal(timers.size, 0,
        "settling the record clears the activation timeout, so it never fires a false warning");
      const link = card("delivery.01ABC").flatten().find(
        n => n.tag === "a" && n.textContent === "Open pull request");
      assert.equal(link?.attrs.href, "https://github.com/owner/repo/pull/7");

      upstream = [waiting];
      app.dispose();
      const root2 = new TestNode("root");
      const again = renderFeed(root2,{openApps:()=>{},linked:()=>1});
      const card2 = id => root2.flatten().find(n=>n.tag==="article"&&n.dataset.item===id);
      const button2 = (node,text) => node.flatten().find(n=>n.tag==="button"&&n.textContent===text);
      await flush(); await flush();
      posts = [];
      refuse = true;
      button2(card2("delivery.01ABC"), "Activate").events.click();
      await flush(); await flush(); await flush();
      assert.ok(root2.textContent.includes(
        "Not activated: this delivery's target is set to never promote"),
        "a refusal says why, in its own words");
      assert.ok(button2(card2("delivery.01ABC"), "Activate"), "a retry stays available");

      // Once the record settles the card is an ordinary delivered notice, and the activation's
      // settle path must not clear what another action on that card had to say (#2223 F3).
      upstream = [{...waiting, status:"delivered", title:"Mission publication",
        promotion:"promoted"}];
      again.focus("delivery.01ABC");
      await flush(); await flush();
      button2(card2("delivery.01ABC"), "Dismiss").events.click();
      await flush(); await flush();
      assert.ok(root2.textContent.includes("Not dismissed: the inbox is unavailable"),
        "a dismissal that fails says why");
      again.focus("delivery.01ABC");
      await flush(); await flush();
      assert.ok(root2.textContent.includes("Not dismissed: the inbox is unavailable"),
        "a later read does not erase a reason the settle path does not own");

      // The reply can be lost while the target did activate it (#2223 F4): once the record says
      // so, the page's own "not activated" guess has to go.
      refuse = false; drop = true;
      upstream = [waiting];
      again.focus("delivery.01ABC");
      await flush(); await flush();
      button2(card2("delivery.01ABC"), "Activate").events.click();
      await flush(); await flush();
      assert.ok(root2.textContent.includes("Not activated:"), "a lost reply says so at once");
      drop = false;
      upstream = [{...waiting, status:"delivered", title:"Mission publication",
        promotion:"promoted"}];
      again.focus("delivery.01ABC");
      await flush(); await flush();
      assert.ok(!root2.textContent.includes("Not activated:"),
        "the committed record takes the page's guess away");
      assert.equal(button2(card2("delivery.01ABC"), "Activate"), undefined);
      again.dispose(); console.log("ok");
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
