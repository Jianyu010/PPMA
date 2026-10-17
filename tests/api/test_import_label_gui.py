"""The import picker has an accessible label and submits the selected owner classification."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ASSETS = Path(__file__).resolve().parents[2] / "src/ppma/api/gui_assets/js"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_import_label_selection_is_visible_and_sent_with_upload() -> None:
    script = r"""
class TestNode {
  constructor(tag, text = null) {
    this.tag=tag; this.text=text; this.children=[]; this.attrs={};
    this.events={}; this.isConnected=true;
  }
  setAttribute(k,v) { this.attrs[k]=v; }
  addEventListener(k,v) { this.events[k]=v; }
  append(child) { this.children.push(child); }
  replaceChildren() { this.children=[]; }
  flatten() { return [this,...this.children.flatMap(c=>c.flatten())]; }
  get textContent() { return this.text ?? this.children.map(c=>c.textContent).join(""); }
}
globalThis.Node=TestNode;
globalThis.document={createElement:tag=>new TestNode(tag),
  createElementNS:(ns,tag)=>new TestNode(tag),
  createTextNode:text=>new TestNode("text",text)};
globalThis.window={location:{search:""}};
let sent=null;
globalThis.fetch=async (url, options)=>{
  if (url.includes("/formats")) return new Response(JSON.stringify([]),{status:200});
  if (options.method==="POST") {
    sent=url; return new Response(JSON.stringify({status:"done"}),{status:202});
  }
  return new Response(JSON.stringify([]),{status:200});
};
const client=await import(__CLIENT__);
client.setSetupToken("owner-test");
const {renderImport}=await import(__IMPORT__);
const root=new TestNode("root"); renderImport(root);
await new Promise(r=>setImmediate(r));
const find=fn=>root.flatten().find(fn);
const select=find(n=>n.tag==="select" && n.attrs.id==="import-sensitivity");
const label=find(n=>n.tag==="label" && n.attrs.for===select.attrs.id);
const defaults=select.children.filter(n=>n.attrs.selected!==undefined).map(n=>n.attrs.value);
select.events.change({target:{value:"general"}});
const picker=find(n=>n.tag==="input" && n.attrs.type==="file");
await picker.events.change({target:{files:[new File(["public"],"note.txt",{type:"text/plain"})]}});
console.log(JSON.stringify({label:label.textContent, defaults, sent,
  help:select.attrs["aria-describedby"], options:select.children.length}));
""".replace("__CLIENT__", json.dumps((ASSETS / "client.js").as_uri())).replace(
        "__IMPORT__", json.dumps((ASSETS / "imports.js").as_uri())
    )
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    observed = json.loads(result.stdout)
    assert observed == {
        "label": "What do these files contain?",
        "defaults": [""],
        "sent": "/_local/imports?sensitivity=general",
        "help": "import-sensitivity-help",
        "options": 5,
    }
