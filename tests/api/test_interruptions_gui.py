"""Exercise the real settings component: pins, failure recovery and independently unpinning."""

import json
import shutil
import subprocess

import pytest

from ppma.api.gui import ASSETS


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_budget_settings_keep_failed_edits_and_unpin_fields_independently() -> None:
    script = r"""
      import assert from "node:assert/strict";
      class TestNode {
        constructor(tag, text = null) {
          this.tag = tag; this.text = text; this.children = []; this.attrs = {};
          this.events = {}; this.dataset = {}; this.className = "";
        }
        append(child) { this.children.push(child); }
        replaceChildren() { this.children = []; }
        setAttribute(k, v) { this.attrs[k] = v; }
        addEventListener(k, fn) { this.events[k] = fn; }
        flatten() { return [this, ...this.children.flatMap(c => c.flatten())]; }
        get value() { return this.attrs.value; }
        set value(v) { this.attrs.value = v; }
        get textContent() { return this.text ?? this.children.map(c => c.textContent).join(""); }
      }
      globalThis.Node = TestNode;
      globalThis.document = { createElement:t=>new TestNode(t),
        createTextNode:t=>new TestNode("text",t) };
      globalThis.window = { location:{search:""}, localStorage:{getItem:()=>"en"} };
      let setting = {quiet_hours:{start:"22:00",end:"07:00"}, quiet_source:"default",
        cap:10, used:0, zone:"Asia/Shanghai", pinned_quiet_hours:null, pinned_cap:null};
      let fail = false;
      const sent = [];
      globalThis.fetch = async (url, init) => {
        assert.equal(url, "/_local/interruptions");
        if (init.method === "PUT") {
          const body = JSON.parse(init.body); sent.push(body);
          if (fail) return Response.json({detail:"Try again"}, {status:503});
          setting = {...setting, ...body,
            quiet_hours:body.pinned_quiet_hours ?? {start:"23:00",end:"08:00"},
            cap:body.pinned_cap ?? 10};
        }
        return Response.json(setting);
      };
      const {renderInterruptions} = await import(__COMPONENT__);
      const root = new TestNode("root");
      renderInterruptions(root);
      const flush = async () => { for (let i=0;i<4;i++) await new Promise(r=>setImmediate(r)); };
      const fields = () => root.flatten().filter(n=>n.tag==="input");
      const button = text => root.flatten().find(n=>n.tag==="button"&&n.textContent===text);
      const submit = () => root.flatten().find(
        n=>n.tag==="form").events.submit({preventDefault(){}});
      await flush();
      assert.equal(root.flatten().filter(n=>n.tag==="label").length, 3);
      fields()[0].value="21:00"; fields()[1].value="09:00"; fields()[2].value="2";
      fail=true; submit(); await flush();
      assert.deepEqual(fields().map(n=>n.value), ["21:00","09:00","2"], "failure keeps edits");
      assert.ok(root.textContent.includes("Try again"));
      fail=false; submit(); await flush();
      assert.deepEqual(sent.at(-1), {pinned_quiet_hours:{start:"21:00",end:"09:00"},pinned_cap:2});
      button("Use detected quiet hours").events.click(); await flush();
      assert.deepEqual(sent.at(-1), {pinned_quiet_hours:null,pinned_cap:2});
      assert.equal(fields()[1].value, "08:00");
      button("Use the dial's daily limit").events.click(); await flush();
      assert.deepEqual(sent.at(-1), {pinned_quiet_hours:null,pinned_cap:null});
      console.log("ok");
    """.replace("__COMPONENT__", json.dumps((ASSETS / "js/interruptions.js").as_uri()))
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
