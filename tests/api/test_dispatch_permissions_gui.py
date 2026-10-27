"""The dispatch permission editor saves explicit labels without enabling an engine."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ASSETS = Path(__file__).resolve().parents[2] / "src/ppma/api/gui_assets/js"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_dispatch_permission_editor_shows_and_saves_effective_labels() -> None:
    script = r"""
      class TestNode {
        constructor(tag, text = null) {
          this.tag = tag; this.text = text; this.children = [];
          this.events = {}; this.attrs = {}; this.isConnected = true;
          // local.js sets the dial's fill through the CSSOM (the page's CSP refuses inline style).
          this.style = { setProperty: (key, value) => { this.attrs["style:" + key] = value; } };
        }
        setAttribute(k, v) { this.attrs[k] = v; if(k === 'checked') this.checked = true; }
        addEventListener(name, cb) { this.events[name] = cb; }
        append(child) { this.children.push(child); }
        replaceChildren() { this.children = []; }
        querySelector() { return null; }
        closest() { return null; }
        flatten() { return [this, ...this.children.flatMap(n => n.flatten?.() ?? [])]; }
        get textContent() { return this.text ?? this.children.map(c => c.textContent).join(''); }
        set textContent(value) { this.text = value; this.children = []; }
      }
      globalThis.Node = TestNode;
      globalThis.document = {createElement: tag => new TestNode(tag),
        createTextNode: text => new TestNode('text', text)};
      globalThis.window = {location: {search:''}, setInterval: () => 1, clearInterval: () => {},
        addEventListener: () => {}, removeEventListener: () => {},
        localStorage: {getItem: key => key === 'ppma.language' ? 'en' : null}};
      let view = {id:'claude-code',kind:'claude-code',available:true,checked_in:false,
        workspace:true,trust:'cloud',cleared:[],trust_source:'default'};
      let saved;
      globalThis.fetch = async (url, options = {}) => {
        let value;
        if (url === '/_local/engines/dispatch/claude-code') {
          saved = JSON.parse(options.body);
          view = {...view, checked_in:saved.checked_in, cleared:saved.authorization.cleared};
          value = view;
        } else if (url === '/_local/engines/dispatch') value = [view];
        else if (url.startsWith('/_local/routing')) value = null;
        else value = [{slot:'main',kind:'openai',status:'works'},
          {slot:'system1',kind:null,status:'not_configured'}];
        return new Response(JSON.stringify(value), {status:200});
      };
      const {setSetupToken} = await import(__CLIENT__);
      setSetupToken('owner-test-token');
      const {renderModel} = await import(__MODEL__);
      const root = new TestNode('root');
      renderModel(root);
      await new Promise(r => setTimeout(r, 20));
      const warning = root.textContent.includes('General data only');
      root.flatten().find(n => n.attrs['data-dispatch-clearance'] === 'personal').checked = true;
      root.flatten().find(n => n.attrs['data-dispatch-model']).value = 'GLM-5.3';
      root.flatten().find(n => n.attrs['data-dispatch-save-permissions']).events.click();
      await new Promise(r => setTimeout(r, 20));
      console.log(JSON.stringify({warning, saved,
        confirmed:root.textContent.includes('Data permissions saved.'),
        updated:root.textContent.includes('Authorized data: Personal data')}));
    """.replace("__CLIENT__", json.dumps((ASSETS / "client.js").as_uri())).replace(
        "__MODEL__", json.dumps((ASSETS / "model.js").as_uri())
    )
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        encoding="utf8",
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data == {
        "warning": True,
        "saved": {
            "checked_in": False,
            "authorization": {"trust": "cloud", "cleared": ["personal"]},
            "model": "GLM-5.3",
        },
        "confirmed": True,
        "updated": True,
    }
