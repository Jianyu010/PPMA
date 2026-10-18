"""Browser-free Feed UI regression tests for duplicate reasons and question replies (#683/#686)."""

import json
import shutil
import subprocess

import pytest

from ppma.api.gui import ASSETS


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
        append(child) { this.children.push(child); }
        replaceChildren() { this.children = []; }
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
      let timerId = 0;
      globalThis.window = {
        location: {search:""},
        setTimeout: fn => { timers.set(++timerId, fn); return timerId; },
        clearTimeout: id => { timers.delete(id); },
      };

      const question = {
        id: "ask-1", kind: "question", status: "pending", severity: "info",
        title: "What should PPMA do?", body: "", options: null, allow_free_text: true,
        decision_id: "decision-1", created_at: "2026-10-18T11:00:00Z",
      };
      let upstream = [question], posts = 0, postResolve, streamController;
      let sentBody, stuckPosts = 0, dismissPosts = 0, dismissResolve;
      globalThis.fetch = async (url, options) => {
        if (url === "/_local/feed") return Response.json(upstream);
        if (url === "/_local/feed/ask-1/why") return Response.json({
          rationale: "Needs an answer", basis: [
            {kind:"event",ref:"1",note:"same"}, {kind:"event",ref:"1",note:"same"},
            {kind:"event",ref:"2",note:"other"},
          ],
        });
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
      assert.equal(root.flatten().filter(n => n.tag === "li").length, 2,
        "Why shows identical evidence once, but keeps distinct sources");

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
      assert.equal(find("textarea"), undefined, "answered field hides immediately");
      assert.ok(root.textContent.includes("Sending your reply"));
      assert.deepEqual(sentBody, {answer:area.value, option_index:null});

      postResolve(Response.json({...question,status:"answered",answer:sentBody}, {status:202}));
      await flush(); await flush();
      assert.ok(root.textContent.includes("Reply submitted"),
        "a stale pending read cannot restore the input");
      assert.equal(find("textarea"), undefined);
      // An incomplete/empty frame also cannot clear the accepted-reply guard.
      upstream = [];
      assert.ok(streamController);
      streamController.enqueue(new TextEncoder().encode("data: []\\n\\n"));
      await flush(); await flush();
      assert.ok(root.textContent.includes("Reply submitted"));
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
      assert.ok(root.textContent.includes("Dismissal submitted"));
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
      assert.ok(root.textContent.includes("Dismissal submitted"));
      assert.equal(timers.size, 1);
      [...timers.values()][0]();
      assert.ok(!root.textContent.includes("Dismissal submitted"),
        "timed-out reinjected ghost card disappears");
      assert.equal(find("textarea"), undefined);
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
