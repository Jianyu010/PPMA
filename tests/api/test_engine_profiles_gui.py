"""#1464: the GUI's saved connections — save, pick, use, and never switch by itself.

The page's own module runs in node against a stubbed DOM and ``fetch`` (skipped without node), so
these tests assert the real requests: method, path, body and the idempotency header. Everything
else is a stand-in: no model is called and the "keychain" is an object in memory.
"""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest

ASSETS = Path(__file__).resolve().parents[2] / "src/ppma/api/gui_assets/js"

# A DOM just large enough for dom.js and the settings sheet: attributes, events, and the handful
# of selectors the model page looks up.
PRELUDE = r"""
class TestNode {
  constructor(tag, text = null) {
    this.tag = tag; this.text = text; this.children = []; this.parent = null;
    this.events = {}; this.attrs = {}; this.isConnected = true;
  }
  set className(value) { this.attrs.class = value; }
  get className() { return this.attrs.class ?? ""; }
  get tagName() { return this.tag.toUpperCase(); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  removeAttribute(k) { delete this.attrs[k]; }
  getAttribute(k) { return this.attrs[k] ?? null; }
  addEventListener(name, cb) { (this.events[name] ??= []).push(cb); }
  removeEventListener(name, cb) {
    this.events[name] = (this.events[name] ?? []).filter(cb2 => cb2 !== cb);
  }
  append(child) { child.parent = this; this.children.push(child); }
  replaceChildren(...nodes) {
    for (const old of this.children) old.parent = null;
    this.children = []; for (const n of nodes) this.append(n);
  }
  get value() { return this.attrs.value ?? ""; }
  set value(v) { this.attrs.value = String(v); }
  get checked() { return 'checked' in this.attrs; }
  set checked(v) { if (v) this.attrs.checked = ''; else delete this.attrs.checked; }
  get disabled() { return 'disabled' in this.attrs; }
  set disabled(v) { if (v) this.attrs.disabled = ''; else delete this.attrs.disabled; }
  contains(node) {
    for (let n = node; n; n = n.parent) if (n === this) return true;
    return false;
  }
  closest() { return null; }
  querySelector(selector) {
    return this.flatten().find(n => n !== this && matches(n, selector)) ?? null;
  }
  querySelectorAll(selector) {
    return this.flatten().filter(n => n !== this && matches(n, selector));
  }
  matches(selector) { return matches(this, selector); }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter(n => n !== this); }
  flatten() { return [this, ...this.children.flatMap(n => n.flatten?.() ?? [])]; }
  find(predicate) { return this.flatten().find(predicate) ?? null; }
  get textContent() {
    return this.text ?? this.children.map(c => c.textContent ?? '').join('');
  }
  set textContent(value) { this.text = String(value); this.children = []; }
}
function matches(node, selector) {
  const m = /^([a-zA-Z][\w-]*)?\[([\w-]+)(?:=(?:"([^"]*)"|'([^']*)'|([^\]]*)))?\]$/.exec(
    selector.trim());
  if (!m) return false;
  const [, tag, name, quoted, single, bare] = m;
  if (tag && node.tag !== tag) return false;
  if (!(name in node.attrs)) return false;
  const wanted = quoted ?? single ?? bare;
  return wanted === undefined || String(node.attrs[name]) === wanted;
}
const listeners = {};
globalThis.Node = TestNode;
globalThis.document = {createElement: tag => new TestNode(tag),
  createTextNode: text => new TestNode('text', text), activeElement: null};
globalThis.window = {
  location: {search: '', hash: ''},
  setInterval: () => 1, clearInterval: () => {},
  setTimeout: (fn) => { fn(); return 1; }, clearTimeout: () => {},
  addEventListener: (name, cb) => { (listeners[name] ??= []).push(cb); },
  removeEventListener: (name, cb) => {
    listeners[name] = (listeners[name] ?? []).filter(cb2 => cb2 !== cb);
  },
  dispatchEvent: (event) => { for (const cb of listeners[event.type] ?? []) cb(); return true; },
  localStorage: {getItem: key => key === 'ppma.language' ? __LANGUAGE__ : null},
};
"""


def run_script(script: str, *, language: str = "en") -> dict[str, Any]:
    """Run one node script and return the JSON it prints; a failure prints the whole stderr."""
    body = PRELUDE.replace("__LANGUAGE__", json.dumps(language)) + script.replace(
        "__CLIENT__", json.dumps((ASSETS / "client.js").as_uri())
    ).replace("__MODEL__", json.dumps((ASSETS / "model.js").as_uri())).replace(
        "__PROFILES__", json.dumps((ASSETS / "engine-profiles.js").as_uri())
    )
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=body,
        capture_output=True,
        text=True,
        encoding="utf8",
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return cast(dict[str, Any], json.loads(result.stdout))


def engine_view(**overrides: Any) -> dict[str, Any]:
    """One ``EngineView`` as the settings API returns it, with a non-default slot revision."""
    view = {
        "slot": "main",
        "kind": "openai",
        "base_url": "https://api.example.com/v1",
        "model": "model-a",
        "has_api_key": True,
        "status": "works",
        "detail": None,
        "trust": "cloud",
        "cleared": [],
        "trust_source": "default",
        "session": None,
        "a2a_attested": False,
        "remembered": {},
        "settings_revision": 7,
        "profile_id": None,
        "profile_name": None,
        "profile_revision": None,
        "profile_outdated": False,
    }
    view.update(overrides)
    return view


def saved(identity: str, name: str, **overrides: Any) -> dict[str, Any]:
    """One ``ProfileView`` as the saved-connections API returns it."""
    item = {
        "id": identity,
        "revision": 2,
        "name": name,
        "kind": "openai",
        "base_url": "https://daily.example.com/v1",
        "model": "model-b",
        "allow_insecure_http": False,
        "created_at": "2026-10-27T10:00:00Z",
        "updated_at": "2026-10-27T10:00:00Z",
        "credential_state": "present",
        "credential_checked_at": "2026-10-27T10:00:00Z",
        "used_by": [],
    }
    item.update(overrides)
    return item


# A fetch stub: serves the settings reads, records every request, and answers the one write the
# test exercises. `__CREATE_STATUS__`/`__CREATE_BODY__` stand in for the server's answer.
HARNESS = r"""
const calls = [];
let views = __VIEWS__;
let list = __LIST__;
let slots = __SLOTS__;
globalThis.fetch = async (url, options = {}) => {
  calls.push({url, method: options.method ?? 'GET', headers: options.headers ?? {},
    body: options.body ? JSON.parse(options.body) : null});
  if (url === '/_local/engines') return new Response(JSON.stringify(views), {status: 200});
  if (url === '/_local/engines/health') return new Response(JSON.stringify(views), {status: 200});
  if (url === '/_local/engines/dispatch') return new Response('[]', {status: 200});
  if (url === '/_local/engine-profiles' && (options.method ?? 'GET') === 'GET') {
    return new Response(JSON.stringify(list), {status: 200});
  }
  if (url === '/_local/engine-profiles' && options.method === 'POST') {
    if (__CREATE_STATUS__ !== 201) {
      return new Response(JSON.stringify({detail: __CREATE_BODY__}), {status: __CREATE_STATUS__});
    }
    const created = __CREATED__;
    list = {...list, revision: list.revision + 1, items: [...list.items, created]};
    return new Response(JSON.stringify(created), {status: 201});
  }
  if (url === '/_local/engines/main/activate-profile') {
    // What the server reports afterwards is the only source of truth for what runs (#1464).
    slots = slots.map(v => v.slot === 'main'
      ? {...v, profile_id: __ACTIVATE_ID__, profile_name: 'Daily API',
         profile_revision: 2, settings_revision: v.settings_revision + 1,
         model: 'model-b', base_url: 'https://daily.example.com/v1'}
      : v);
    views = slots;
    return new Response(JSON.stringify(slots[0]), {status: 200});
  }
  throw new Error(`unexpected ${options.method} ${url}`);
};
const {setSetupToken} = await import(__CLIENT__);
setSetupToken('owner-test-token');
const {renderModel} = await import(__MODEL__);
const root = new TestNode('root');
renderModel(root);
await new Promise(r => setTimeout(r, 30));
const find = (selector) => root.find(n => matches(n, selector));
const wait = () => new Promise(r => setTimeout(r, 40));
const posts = (url) => calls.filter(c => c.url === url && c.method !== 'GET');
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_saving_the_current_connection_sends_its_own_key_and_never_switches() -> None:
    """Saving from the row is the "save the old value first" entry point, not a switch."""
    data = run_script(
        HARNESS.replace("__VIEWS__", json.dumps([engine_view()]))
        .replace(
            "__LIST__",
            json.dumps(
                {
                    "revision": 1,
                    "items": [],
                    "active": {"main": None, "system1": None},
                    "pending_cleanup": [],
                    "problems": [],
                }
            ),
        )
        .replace("__SLOTS__", "views")
        .replace("__CREATE_STATUS__", "201")
        .replace("__CREATE_BODY__", "null")
        .replace("__CREATED__", json.dumps(saved("01J0A", "Work API")))
        .replace("__ACTIVATE_ID__", json.dumps("01J0A"))
        + r"""
      find('[data-profile-save="main"]').events.click[0]();
      await wait();
      const name = find('[data-profile-name="main"]');
      name.value = 'Work API';
      name.events.input[0]({target: name});
      find('[data-profile-create="main"]').events.click[0]();
      await wait();
      const create = posts('/_local/engine-profiles')[0];
      console.log(JSON.stringify({
        method: create.method,
        body: create.body,
        key: create.headers['Idempotency-Key']?.length ?? 0,
        activated: posts('/_local/engines/main/activate-profile').length,
        current: find('[data-profile-current="main"]').textContent,
        message: find('[data-profile-message="main"]')?.textContent ?? null,
        offers: find('[data-profile-select="main"]').children.map(o => o.attrs.value),
      }));
    """,
    )
    assert data["method"] == "POST"
    assert data["body"] == {
        "name": "Work API",
        "base_url": "https://api.example.com/v1",
        "model": "model-a",
        "allow_insecure_http": False,
        # The key the slot already holds is copied by reference, never retyped or echoed (#1464 §6).
        "credential": {"kind": "slot", "slot": "main", "expected_slot_revision": 7},
    }
    assert data["key"] == 32, "one random idempotency key, so a lost reply cannot save twice"
    assert data["activated"] == 0, "saving is never using"
    assert data["current"] == "Current connection (not saved)", "the slot did not change"
    assert "Work API" in data["message"]
    assert data["offers"] == ["", "01J0A"], "the new connection is listed but not selected"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_a_key_is_not_reused_for_another_url() -> None:
    """A key belongs to the URL it was saved with (#936): another URL needs its own key."""
    data = run_script(
        HARNESS.replace("__VIEWS__", json.dumps([engine_view()]))
        .replace(
            "__LIST__",
            json.dumps(
                {
                    "revision": 1,
                    "items": [],
                    "active": {"main": None, "system1": None},
                    "pending_cleanup": [],
                    "problems": [],
                }
            ),
        )
        .replace("__SLOTS__", "views")
        .replace("__CREATE_STATUS__", "201")
        .replace("__CREATE_BODY__", "null")
        .replace("__CREATED__", json.dumps(saved("01J0A", "Work API")))
        .replace("__ACTIVATE_ID__", json.dumps("01J0A"))
        + r"""
      find('[data-profile-save="main"]').events.click[0]();
      await wait();
      const name = find('[data-profile-name="main"]');
      name.value = 'Work API';
      name.events.input[0]({target: name});
      const url = find('[data-profile-base-url="main"]');
      url.value = 'https://other.example.com/v1';
      url.events.input[0]({target: url});
      find('[data-profile-create="main"]').events.click[0]();
      await wait();
      const offer = kind => find('[data-profile-credential="main"]').children
        .find(o => o.attrs.value === kind);
      console.log(JSON.stringify({
        posts: posts('/_local/engine-profiles').length,
        message: find('[data-profile-message="main"]').textContent,
        role: find('[data-profile-message="main"]').attrs.role,
        slotKeyOffered: !offer('slot').disabled,
        keptName: find('[data-profile-name="main"]').attrs.value,
      }));
    """,
    )
    assert data["posts"] == 0, "nothing reaches the server for a key that cannot follow the URL"
    assert data["message"].startswith("A saved key only works for the URL it belongs to.")
    assert data["role"] == "alert"
    assert data["slotKeyOffered"] is False, "the slot's key is no longer offered for this URL"
    assert data["keptName"] == "Work API", "the typed name stays for the owner to correct"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_updating_a_connection_writes_a_new_revision_and_never_switches() -> None:
    """An update saves a new revision of the named copy; the running slot keeps its own (#1464)."""
    data = run_script(
        HARNESS.replace("__VIEWS__", json.dumps([engine_view()]))
        .replace(
            "__LIST__",
            json.dumps(
                {
                    "revision": 1,
                    "items": [saved("01J0A", "Daily API")],
                    "active": {"main": None, "system1": None},
                    "pending_cleanup": [],
                    "problems": [],
                }
            ),
        )
        .replace("__SLOTS__", "views")
        .replace("__CREATE_STATUS__", "201")
        .replace("__CREATE_BODY__", "null")
        .replace("__CREATED__", json.dumps(saved("01J0A", "Work API")))
        .replace("__ACTIVATE_ID__", json.dumps("01J0A"))
        + r"""
      const inner = globalThis.fetch;
      globalThis.fetch = async (url, options = {}) => {
        if (url === '/_local/engine-profiles/01J0A' && options.method === 'PUT') {
          const body = JSON.parse(options.body);
          calls.push({url, method: 'PUT', headers: options.headers ?? {}, body});
          list = {...list, revision: list.revision + 1,
            items: list.items.map(i => i.id === '01J0A'
              ? {...i, revision: i.revision + 1, model: body.model} : i)};
          return new Response(JSON.stringify(list.items[0]), {status: 200});
        }
        return inner(url, options);
      };
      find('[data-profile-manage="main"]').events.click[0]();
      await wait();
      find('[data-profile-update-open="01J0A"]').events.click[0]();
      const model = find('[data-profile-update-model="01J0A"]');
      model.value = 'model-c';
      model.events.input[0]({target: model});
      find('[data-profile-update-save="01J0A"]').events.click[0]();
      await wait();
      const put = calls.filter(c => c.method === 'PUT')[0];
      const saved = find('[data-profile-message="main"]').textContent;
      // Moving the URL drops the stored key: the update is refused here, before any write.
      find('[data-profile-update-open="01J0A"]').events.click[0]();
      const url = find('[data-profile-update-base-url="01J0A"]');
      url.value = 'https://other.example.com/v1';
      url.events.input[0]({target: url});
      find('[data-profile-update-save="01J0A"]').events.click[0]();
      await wait();
      console.log(JSON.stringify({
        body: put?.body ?? null,
        saved,
        puts: calls.filter(c => c.method === 'PUT').length,
        blocked: find('[data-profile-message="main"]').textContent,
        activated: posts('/_local/engines/main/activate-profile').length,
      }));
    """,
    )
    assert data["body"] == {
        "name": "Daily API",
        "base_url": "https://daily.example.com/v1",
        "model": "model-c",
        "allow_insecure_http": False,
        # The stored key is copied by reference at its own revision, never re-typed (#1464 §6).
        "credential": {"kind": "profile", "profile_id": "01J0A", "expected_profile_revision": 2},
        "expected_revision": 2,
    }
    assert data["saved"].startswith("Saved “Daily API” again.")
    assert data["puts"] == 1, "a key that cannot follow the URL blocks the second write"
    assert data["blocked"].startswith("A saved key only works for the URL it belongs to.")
    assert data["activated"] == 0, "an update is never a switch"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_saving_a_typed_connection_keeps_its_key_out_of_the_form_once_stored() -> None:
    """A connection typed into the slot's fields saves with that key, which then leaves the page."""
    data = run_script(
        HARNESS.replace("__VIEWS__", json.dumps([engine_view(has_api_key=False)]))
        .replace(
            "__LIST__",
            json.dumps(
                {
                    "revision": 1,
                    "items": [],
                    "active": {"main": None, "system1": None},
                    "pending_cleanup": [],
                    "problems": [],
                }
            ),
        )
        .replace("__SLOTS__", "views")
        .replace("__CREATE_STATUS__", "201")
        .replace("__CREATE_BODY__", "null")
        .replace("__CREATED__", json.dumps(saved("01J0B", "Second")))
        .replace("__ACTIVATE_ID__", json.dumps("01J0B"))
        + r"""
      // Typing a new endpoint starts from the editor, exactly as the owner would.
      find('[data-engine-update="main"]').events.click[0]();
      await wait();
      const base = find('input[name="base_url"]');
      base.value = 'https://second.example.com/v1';
      base.events.input[0]({target: base});
      const key = find('[data-engine-key="main"]');
      key.value = 'sk-typed-not-stored';
      key.events.input[0]({target: key});
      const model = find('input[name="model"]');
      model.value = 'model-c';
      model.events.input[0]({target: model});
      find('[data-profile-save="main"]').events.click[0]();
      await wait();
      const name = find('[data-profile-name="main"]');
      name.value = 'Second';
      name.events.input[0]({target: name});
      find('[data-profile-create="main"]').events.click[0]();
      await wait();
      const create = posts('/_local/engine-profiles')[0];
      console.log(JSON.stringify({
        body: create.body,
        input: find('[data-engine-key="main"]').value,
        text: root.textContent,
        activated: posts('/_local/engines/main/activate-profile').length,
      }));
    """,
    )
    assert data["body"]["credential"] == {"kind": "provided", "api_key": "sk-typed-not-stored"}
    assert data["body"]["base_url"] == "https://second.example.com/v1"
    assert data["input"] == "", "a stored key is cleared from the field"
    assert "sk-typed-not-stored" not in data["text"], "no key is ever rendered as text"
    assert data["activated"] == 0


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_picking_a_connection_only_drafts_it_until_use_is_pressed() -> None:
    """A selection changes nothing: no request, no keychain write, no probe (#1464 §4)."""
    data = run_script(
        HARNESS.replace("__VIEWS__", json.dumps([engine_view()]))
        .replace(
            "__LIST__",
            json.dumps(
                {
                    "revision": 3,
                    "items": [saved("01J0A", "Daily API")],
                    "active": {"main": None, "system1": None},
                    "pending_cleanup": [],
                    "problems": [],
                }
            ),
        )
        .replace("__SLOTS__", "views")
        .replace("__CREATE_STATUS__", "201")
        .replace("__CREATE_BODY__", "null")
        .replace("__CREATED__", "null")
        .replace("__ACTIVATE_ID__", json.dumps("01J0A"))
        + r"""
      const before = calls.length;
      const select = find('[data-profile-select="main"]');
      select.value = '01J0A';
      select.events.change[0]({target: select});
      await wait();
      const afterPick = calls.length;
      const current = find('[data-profile-current="main"]').textContent;
      const use = find('[data-profile-use="main"]');
      use.events.click[0]();
      await wait();
      const activate = posts('/_local/engines/main/activate-profile')[0];
      console.log(JSON.stringify({
        picked: afterPick - before,
        current,
        body: activate.body,
        key: activate.headers['Idempotency-Key']?.length ?? 0,
        after: find('[data-profile-current="main"]').textContent,
        message: find('[data-profile-message="main"]')?.textContent ?? null,
      }));
    """,
    )
    assert data["picked"] == 0, "picking a connection must not reach the server"
    assert data["current"] == "Current connection (not saved)"
    assert data["body"] == {
        "profile_id": "01J0A",
        "expected_profile_revision": 2,
        "expected_slot_revision": 7,
    }
    assert data["key"] == 32, "a lost activation reply must not switch the slot twice"
    assert data["after"].startswith("Current: Daily API"), data["after"]
    assert "Daily API" in (data["message"] or "")


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_a_rejected_save_keeps_what_was_typed_and_reports_the_server_reason() -> None:
    """P05/P07 in the page: a refusal is visible, never a fake success, and nothing switches."""
    data = run_script(
        HARNESS.replace("__VIEWS__", json.dumps([engine_view()]))
        .replace(
            "__LIST__",
            json.dumps(
                {
                    "revision": 1,
                    "items": [saved("01J0A", "Work API")],
                    "active": {"main": None, "system1": None},
                    "pending_cleanup": [],
                    "problems": [],
                }
            ),
        )
        .replace("__SLOTS__", "views")
        .replace("__CREATE_STATUS__", "409")
        .replace("__CREATE_BODY__", json.dumps("A saved connection already has that name"))
        .replace("__CREATED__", "null")
        .replace("__ACTIVATE_ID__", json.dumps("01J0A"))
        + r"""
      find('[data-profile-save="main"]').events.click[0]();
      await wait();
      const name = find('[data-profile-name="main"]');
      name.value = 'Work API';
      name.events.input[0]({target: name});
      find('[data-profile-create="main"]').events.click[0]();
      await wait();
      const message = find('[data-profile-message="main"]');
      console.log(JSON.stringify({
        kept: find('[data-profile-name="main"]')?.value ?? null,
        text: message?.textContent ?? null,
        role: message?.attrs.role ?? null,
        panel: Boolean(find('[data-profile-form="main"]')),
        activated: posts('/_local/engines/main/activate-profile').length,
        current: find('[data-profile-current="main"]').textContent,
      }));
    """,
    )
    assert data["kept"] == "Work API", "the name stays so a typo can be corrected"
    assert data["text"] == "A saved connection already has that name"
    assert data["role"] == "alert"
    assert data["panel"] is True, "the form stays open on a failure"
    assert data["activated"] == 0
    assert data["current"] == "Current connection (not saved)"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_the_manager_shows_credential_state_by_name_and_never_a_key() -> None:
    """Only "present"/"absent"/"unavailable" reach the page, in the owner's language (#1464 §4)."""
    items = [
        saved("01J0A", "Daily API"),
        saved("01J0B", "No key", credential_state="absent", revision=1),
        saved("01J0C", "Locked", credential_state="unavailable", revision=1),
        saved("01J0D", "In use", used_by=["main"]),
    ]
    data = run_script(
        HARNESS.replace("__VIEWS__", json.dumps([engine_view()]))
        .replace(
            "__LIST__",
            json.dumps(
                {
                    "revision": 4,
                    "items": items,
                    "active": {"main": None, "system1": None},
                    "pending_cleanup": [],
                    "problems": [],
                }
            ),
        )
        .replace("__SLOTS__", "views")
        .replace("__CREATE_STATUS__", "201")
        .replace("__CREATE_BODY__", "null")
        .replace("__CREATED__", "null")
        .replace("__ACTIVATE_ID__", json.dumps("01J0A"))
        + r"""
      find('[data-profile-manage="main"]').events.click[0]();
      await wait();
      console.log(JSON.stringify({
        states: ['01J0A', '01J0B', '01J0C'].map(id =>
          find(`[data-profile-credential-state="${id}"]`).textContent),
        used: find('[data-profile-used="01J0D"]')?.textContent ?? null,
        text: root.textContent,
        secrets: root.flatten().filter(n => n.attrs.type === 'password').length,
      }));
    """,
        language="zh",
    )
    assert data["states"] == ["凭据已保存", "无凭据", "凭据不可读取"]
    assert data["used"] == "正在被主智能体使用。"
    assert "凭据已保存" in data["text"], "the Chinese catalog covers this panel (#1464 P16)"
    # No field of the manager is a password: there is nothing secret to show there.
    assert data["secrets"] == 0


def test_the_narrow_layout_stacks_the_picker_instead_of_overflowing() -> None:
    """P16 at 390px: the picker and its button stack, so nothing is pushed off the screen."""
    css = (ASSETS.parent / "styles.css").read_text(encoding="utf-8")
    block = css[css.index("/* saved connections (#1464)") :]
    narrow = block[block.index("@media (max-width: 560px)") :]
    assert ".profiles-bar { flex-direction: column; align-items: stretch; }" in narrow
    assert ".profiles-pick { flex: 1 1 auto; min-width: 0; margin-bottom: 0; }" in block
    assert "overflow-wrap: anywhere" in block, "a long name or URL wraps instead of overflowing"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_a_read_that_fails_says_so_once_and_retries_on_request() -> None:
    """A vault PPMA cannot read must not look like "no saved connections" (#1464 §10)."""
    data = run_script(
        r"""
      let fail = true;
      const reads = [];
      globalThis.fetch = async (url, options = {}) => {
        const method = options.method ?? 'GET';
        reads.push(`${method} ${url}`);
        if (url === '/_local/engines')
          return new Response(JSON.stringify(__VIEWS__), {status: 200});
        if (url === '/_local/engines/dispatch') return new Response('[]', {status: 200});
        if (url === '/_local/engine-profiles' && method === 'GET') {
          if (fail) return new Response(JSON.stringify({detail: 'The vault is locked'}),
            {status: 500});
          return new Response(JSON.stringify(__LIST__), {status: 200});
        }
        throw new Error(`unexpected ${method} ${url}`);
      };
      const {setSetupToken} = await import(__CLIENT__);
      setSetupToken('owner-test-token');
      const {renderModel} = await import(__MODEL__);
      const root = new TestNode('root');
      renderModel(root);
      await new Promise(r => setTimeout(r, 30));
      const find = (selector) => root.find(n => matches(n, selector));
      const error = find('[data-profile-error]');
      const failed = {
        shown: error !== null,
        role: error?.children.find(c => c.tag === 'p')?.attrs.role ?? null,
        said: error?.textContent.length > 0,
        // The one thing that must not happen: an unreadable vault reading as an empty list.
        empty: root.textContent.includes('No saved connections yet'),
        offers: find('[data-profile-select="main"]').children.length,
      };
      fail = false;
      error.children.find(c => c.tag === 'button').events.click[0]();
      await new Promise(r => setTimeout(r, 40));
      console.log(JSON.stringify({failed, healed: {
        gone: find('[data-profile-error]') === null,
        offers: find('[data-profile-select="main"]').children.map(o => o.attrs.value),
        reads: reads.filter(read => read === 'GET /_local/engine-profiles').length,
      }}));
    """.replace("__VIEWS__", json.dumps([engine_view()])).replace(
            "__LIST__",
            json.dumps(
                {
                    "revision": 1,
                    "items": [saved("01J0A", "Daily API")],
                    "active": {"main": None, "system1": None},
                    "pending_cleanup": [],
                    "problems": [],
                }
            ),
        ),
    )
    assert data["failed"] == {
        "shown": True,
        "role": "alert",
        "said": True,
        "empty": False,
        "offers": 1,
    }
    assert data["healed"] == {
        "gone": True,
        "offers": ["", "01J0A"],
        "reads": 2,
    }, "retry reads the list again instead of reusing the failed answer"


def _run(
    body: str,
    *,
    views: list[dict[str, Any]] | None = None,
    items: list[dict[str, Any]] | None = None,
    active: dict[str, Any] | None = None,
    created: dict[str, Any] | None = None,
    create_status: int = 201,
    create_body: Any = None,
) -> dict[str, Any]:
    """Run a snippet against the harness, with one empty profile list unless a test fills it."""
    listing = {
        "revision": 1,
        "items": items or [],
        "active": {"main": None, "system1": None, **(active or {})},
        "pending_cleanup": [],
        "problems": [],
    }
    script = (
        HARNESS.replace("__VIEWS__", json.dumps(views if views is not None else [engine_view()]))
        .replace("__LIST__", json.dumps(listing))
        .replace("__SLOTS__", "views")
        .replace("__CREATE_STATUS__", str(create_status))
        .replace("__CREATE_BODY__", json.dumps(create_body))
        .replace("__CREATED__", json.dumps(created or saved("01J0A", "Work API")))
        .replace("__ACTIVATE_ID__", json.dumps("01J0A"))
        + body
    )
    return run_script(script)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_f02_saving_a_connection_is_offered_as_soon_as_the_api_backend_is_drafted() -> None:
    """A slot the owner has only drafted as API has no saved view yet; saving must still work."""
    data = _run(
        r"""
      // A CLI slot has nothing to save yet, so the row is not offered at all.
      find('[data-engine-update="main"]').events.click[0]();
      await wait();
      const before = find('[data-profile-save="main"]');
      const kind = root.find(n => n.attrs.id === 'main-kind');
      kind.value = 'openai';
      kind.events.change[0]({target: kind});
      await wait();
      const save = find('[data-profile-save="main"]');
      console.log(JSON.stringify({
        before: Boolean(before),
        offered: Boolean(save),
        disabled: save ? save.disabled : null,
        title: save ? save.attrs.title ?? null : null,
      }));
    """,
        views=[engine_view(kind="claude-code", base_url=None, model=None)],
    )
    assert data["before"] is False, "a CLI slot has no connection to save"
    assert data["offered"] is True
    assert data["disabled"] is False, "a drafted API slot can save a connection before it is saved"
    assert data["title"] is None


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_f06_the_save_form_fills_each_field_the_draft_left_alone() -> None:
    """A draft that touched only the key must not blank the URL and model on the save form."""
    data = _run(
        r"""
      // The editor is where a draft begins; touching only the key is the case that broke.
      find('[data-engine-update="main"]').events.click[0]();
      await wait();
      const key = find('[data-engine-key="main"]');
      key.value = 'sk-typed';
      key.events.input[0]({target: key});
      find('[data-profile-save="main"]').events.click[0]();
      await wait();
      console.log(JSON.stringify({
        base_url: find('[data-profile-base-url="main"]').value,
        model: find('[data-profile-model="main"]').value,
        key: find('[data-profile-key="main"]')?.value ?? null,
      }));
    """,
    )
    assert data["base_url"] == "https://api.example.com/v1"
    assert data["model"] == "model-a"
    assert data["key"] == "sk-typed"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_f08_a_plain_http_connection_needs_consent_and_https_needs_none() -> None:
    """Over http:// the key travels unencrypted: the save form asks, and only then sends yes."""
    https = _run(
        r"""
      find('[data-profile-save="main"]').events.click[0]();
      await wait();
      const box = find('[data-profile-http="main"]');
      console.log(JSON.stringify({
        present: Boolean(box), disabled: box ? box.disabled : null, checked: box?.checked ?? null,
      }));
    """,
    )
    assert https["present"] is True, "the consent is where the URL is chosen"
    assert https["disabled"] is True, "an https URL needs no consent"
    assert https["checked"] is False

    data = _run(
        r"""
      find('[data-profile-save="main"]').events.click[0]();
      await wait();
      const url = find('[data-profile-base-url="main"]');
      url.value = 'http://127.0.0.1:8080/v1';
      url.events.input[0]({target: url});
      const box = find('[data-profile-http="main"]');
      const before = box.disabled;
      box.checked = true;
      box.events.change[0]({target: box});
      // A key for this URL: the slot's own key is bound to another endpoint (#936).
      const choice = find('[data-profile-credential="main"]');
      choice.value = 'provided';
      choice.events.change[0]({target: choice});
      await wait();
      const key = find('[data-profile-key="main"]');
      key.value = 'sk-local';
      key.events.input[0]({target: key});
      const name = find('[data-profile-name="main"]');
      name.value = 'Local API';
      name.events.input[0]({target: name});
      find('[data-profile-create="main"]').events.click[0]();
      await wait();
      const create = posts('/_local/engine-profiles')[0];
      console.log(JSON.stringify({
        before, sent: create.body.allow_insecure_http, body: create.body,
      }));
    """,
    )
    assert data["before"] is False, "the box wakes up once the URL is plain HTTP"
    assert data["sent"] is True, "the consent the owner gave is what the server is told"
    assert data["body"]["credential"] == {"kind": "provided", "api_key": "sk-local"}


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_f09_the_current_line_shows_whichever_answer_the_server_made_newer() -> None:
    """A rename refreshes the list before the slot view: the current line must not lag behind."""
    data = _run(
        r"""
      const line = find('[data-profile-current="main"]').textContent;
      const option = find('[data-profile-select="main"]').children
        .find(o => o.attrs.value === '01J0A');
      console.log(JSON.stringify({
        line,
        option: option.textContent,
        stale: root.textContent.includes(
          'This saved connection was changed after it started'),
      }));
    """,
        # The registry already has revision 3 of the running connection; the slot's own view is
        # the answer the settings read made before the rename, at revision 2.
        views=[
            engine_view(
                profile_id="01J0A",
                profile_name="Old name",
                profile_revision=2,
                profile_outdated=False,
            )
        ],
        items=[saved("01J0A", "Daily API", revision=3)],
        active={"main": {"id": "01J0A", "name": "Daily API", "revision": 3, "outdated": True}},
    )
    assert data["line"].startswith("Current: Daily API"), data["line"]
    assert "Old name" not in data["line"], "the newer name is what the owner sees"
    assert data["stale"] is True, "and its revision is shown as not yet applied"
    assert "(update available)" in data["option"]
    assert "(current)" not in data["option"]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_f09_renaming_the_running_connection_re_reads_the_slot_it_runs_in() -> None:
    """A save writes one source of truth; the slot's view is re-read so both say the same thing."""
    data = _run(
        r"""
      const reads = () => calls.filter(c => c.url === '/_local/engines').length;
      const inner = globalThis.fetch;
      globalThis.fetch = async (url, options = {}) => {
        if (url === '/_local/engine-profiles/01J0A' && options.method === 'PATCH') {
          calls.push({url, method: 'PATCH', headers: options.headers ?? {},
            body: JSON.parse(options.body)});
          list = {...list, revision: list.revision + 1,
            items: list.items.map(i => ({...i, name: 'Daily API 2', revision: 3})),
            active: {main: {id: '01J0A', name: 'Daily API 2', revision: 3, outdated: true}}};
          views = views.map(v => ({...v, profile_name: 'Daily API 2', profile_revision: 3,
            profile_outdated: true}));
          return new Response(JSON.stringify(list.items[0]), {status: 200});
        }
        return inner(url, options);
      };
      const before = reads();
      find('[data-profile-manage="main"]').events.click[0]();
      await wait();
      find('[data-profile-rename-open="01J0A"]').events.click[0]();
      const input = find('[data-profile-rename-name="01J0A"]');
      input.value = 'Daily API 2';
      input.events.input[0]({target: input});
      find('[data-profile-rename-save="01J0A"]').events.click[0]();
      await wait();
      console.log(JSON.stringify({
        before,
        after: reads(),
        body: calls.filter(c => c.method === 'PATCH')[0]?.body ?? null,
        line: find('[data-profile-current="main"]').textContent,
      }));
    """,
        views=[
            engine_view(
                profile_id="01J0A",
                profile_name="Daily API",
                profile_revision=2,
                profile_outdated=False,
            )
        ],
        items=[saved("01J0A", "Daily API")],
        active={"main": {"id": "01J0A", "name": "Daily API", "revision": 2, "outdated": False}},
    )
    assert data["body"] == {"name": "Daily API 2", "expected_revision": 2}
    assert data["after"] > data["before"], "the slot's view is read again, not left stale"
    assert data["line"].startswith("Current: Daily API 2"), data["line"]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_f10_a_retried_save_replays_and_an_edited_one_asks_for_a_new_request() -> None:
    """The key belongs to the request: a retry replays, a corrected form does not (#1464 F10)."""
    data = _run(
        r"""
      find('[data-profile-save="main"]').events.click[0]();
      await wait();
      const name = find('[data-profile-name="main"]');
      name.value = 'Work API';
      name.events.input[0]({target: name});
      find('[data-profile-create="main"]').events.click[0]();
      await wait();
      // The same request again: the owner pressed save twice after a lost or failed reply.
      find('[data-profile-create="main"]').events.click[0]();
      await wait();
      name.value = 'Work API 2';
      name.events.input[0]({target: name});
      find('[data-profile-create="main"]').events.click[0]();
      await wait();
      const keys = posts('/_local/engine-profiles')
        .map(call => call.headers['Idempotency-Key'] ?? null);
      console.log(JSON.stringify({keys}));
    """,
        create_status=503,
        create_body="Unable to save the connection settings",
    )
    keys = data["keys"]
    assert len(keys) == 3
    assert all(len(key) == 32 for key in keys), "every attempt still sends its own key"
    assert keys[0] == keys[1], "a retried save replays instead of saving a second connection"
    assert keys[2] != keys[0], "a corrected form is a different request"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_f12_a_slot_drafted_back_to_the_api_keeps_the_url_and_its_consent() -> None:
    """A CLI slot drafted to API starts from what that backend remembers, not from nothing."""
    data = _run(
        r"""
      find('[data-engine-update="main"]').events.click[0]();
      await wait();
      const kind = root.find(n => n.attrs.id === 'main-kind');
      kind.value = 'openai';
      kind.events.change[0]({target: kind});
      await wait();
      find('[data-profile-save="main"]').events.click[0]();
      await wait();
      const box = find('[data-profile-http="main"]');
      console.log(JSON.stringify({
        base_url: find('[data-profile-base-url="main"]').value,
        model: find('[data-profile-model="main"]').value,
        consent: Boolean(box), checked: box?.checked ?? null, disabled: box?.disabled ?? null,
      }));
    """,
        views=[
            engine_view(
                kind="claude-code",
                base_url=None,
                model=None,
                remembered={
                    "openai": {
                        "base_url": "http://127.0.0.1:8080/v1",
                        "model": "model-a",
                        "allow_insecure_http": True,
                    }
                },
            )
        ],
    )
    assert data["base_url"] == "http://127.0.0.1:8080/v1", "the remembered URL is not lost"
    assert data["model"] == "model-a"
    assert data["consent"] is True
    assert data["disabled"] is False, "a plain-HTTP URL can be consented to"
    assert data["checked"] is True, "and the consent it was saved with is carried over"


# -- Fourth review round: F23, F25 -------------------------------------------------------

# The row's own module, drawn directly: a health poll republishes a slot's view without
# redrawing the card, so this is what the row must read a revision from.
ROW_HARNESS = r"""
const calls = [];
const listing = __LIST__;
globalThis.fetch = async (url, options = {}) => {
  calls.push({url, method: options.method ?? 'GET', body: options.body ?? null});
  if (url === '/_local/engine-profiles' && (options.method ?? 'GET') === 'GET') {
    return new Response(JSON.stringify(listing), {status: 200});
  }
  if (url === '/_local/engines/main/activate-profile') {
    return new Response(JSON.stringify(__VIEW__), {status: 200});
  }
  throw new Error(`unexpected ${options.method} ${url}`);
};
const {setSetupToken, sources} = await import(__CLIENT__);
setSetupToken('owner-test-token');
// The page's settings read is what marks the engine area live; here the stub is the backend.
sources.engines = {mode: 'live', reason: null};
const {savedConnectionsRow} = await import(__PROFILES__);
const wait = () => new Promise(r => setTimeout(r, 40));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_f23_the_row_reads_the_slot_view_the_page_holds_now() -> None:
    """A poll republishes a slot's view in place, so the row must not act on its own capture."""
    captured = engine_view(settings_revision=7)
    live = engine_view(
        settings_revision=9,
        model="model-b",
        base_url="https://daily.example.com/v1",
        profile_id="01J0A",
        profile_name="Daily API",
        profile_revision=3,
        profile_outdated=True,
    )
    script = (
        ROW_HARNESS.replace(
            "__LIST__",
            json.dumps(
                {
                    "revision": 1,
                    "items": [saved("01J0A", "Daily API")],
                    "active": {"main": None, "system1": None},
                    "pending_cleanup": [],
                    "problems": [],
                }
            ),
        ).replace("__VIEW__", json.dumps(live))
        + r"""
      const captured = __CAPTURED__;
      const live = __LIVE__;
      const element = savedConnectionsRow({
        slot: 'main',
        view: captured,
        viewFor: () => live,
        draft: () => ({kind: 'openai', base_url: live.base_url, model: live.model}),
        statusText: 'Ready',
        statusTextFor: () => 'Ready',
        onChanged: () => {},
      });
      await wait();
      const current = element.find(n => matches(n, '[data-profile-current="main"]')).textContent;
      const select = element.find(n => matches(n, '[data-profile-select="main"]'));
      select.value = '01J0A';
      select.events.change[0]({target: select});
      await wait();
      element.find(n => matches(n, '[data-profile-use="main"]')).events.click[0]();
      await wait();
      const post = calls.find(c => c.url === '/_local/engines/main/activate-profile');
      console.log(JSON.stringify({
        current,
        body: post ? JSON.parse(post.body) : null,
      }));
    """.replace("__CAPTURED__", json.dumps(captured)).replace("__LIVE__", json.dumps(live))
    )
    data = run_script(script)
    assert "Daily API" in data["current"], "the row names the connection the slot runs now"
    assert "changed after it started" in data["current"], "the marker behind is reported too"
    assert data["body"] == {
        "profile_id": "01J0A",
        "expected_profile_revision": 2,
        "expected_slot_revision": 9,
    }, "the slot revision is the one the page holds now, not the one the card was drawn with"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_f23_a_poll_repaint_leaves_focus_inside_the_row_alone() -> None:
    """A repaint the owner did not ask for may not close a dropdown or move their caret."""
    captured = engine_view(settings_revision=7, profile_id="01J0A", profile_name="Daily API")
    live = engine_view(settings_revision=9, profile_id="01J0A", profile_name="Nightly API")
    script = (
        ROW_HARNESS.replace(
            "__LIST__",
            json.dumps(
                {
                    "revision": 1,
                    "items": [saved("01J0A", "Daily API")],
                    "active": {"main": None, "system1": None},
                    "pending_cleanup": [],
                    "problems": [],
                }
            ),
        ).replace("__VIEW__", json.dumps(live))
        + r"""
      const {refreshRow} = await import(__PROFILES__);
      const captured = __CAPTURED__;
      const live = __LIVE__;
      let view = captured;
      const element = savedConnectionsRow({
        slot: 'main',
        view: captured,
        viewFor: () => view,
        draft: () => ({kind: 'openai', base_url: view.base_url, model: view.model}),
        statusText: 'Ready',
        statusTextFor: () => 'Ready',
        onChanged: () => {},
      });
      await wait();
      const select = element.find(n => matches(n, '[data-profile-select="main"]'));
      select.value = '01J0A';
      select.events.change[0]({target: select});
      await wait();
      const line = () => element.find(n => matches(n, '[data-profile-current="main"]')).textContent;
      const before = line();
      // The owner is in the dropdown: repainting would close it under them.
      document.activeElement = element.find(n => matches(n, '[data-profile-select="main"]'));
      view = live;
      refreshRow('main');
      const held = line();
      // A button holds focus but has nothing open: the poll's news must still land, or the row
      // would stop following its slot after any click.
      document.activeElement = element.find(n => matches(n, '[data-profile-use="main"]'));
      refreshRow('main');
      const clicked = line();
      // Nothing of theirs is in the row at all.
      document.activeElement = null;
      view = captured;
      refreshRow('main');
      console.log(JSON.stringify({before, held, clicked, after: line()}));
    """.replace("__CAPTURED__", json.dumps(captured)).replace("__LIVE__", json.dumps(live))
    )
    data = run_script(script)
    assert "Daily API" in data["before"], "the row starts on the view it was drawn with"
    assert data["held"] == data["before"], "a poll never repaints over an open dropdown (#1464 F23)"
    assert "Nightly API" in data["clicked"], "a focused button does not keep the row stale"
    assert "Daily API" in data["after"], "and a poll repaints the row nobody is in at all"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_f25_a_typed_key_is_never_what_the_idempotency_map_remembers() -> None:
    """The same form retried replays; a form the owner cancelled is over, whatever it contains."""
    data = _run(
        r"""
      find('[data-profile-save="main"]').events.click[0]();
      await wait();
      const credential = () => find('[data-profile-credential="main"]');
      // The exact same words every time, so only the form's own identity can tell them apart.
      const fill = async () => {
        credential().value = 'provided';
        credential().events.change[0]({target: credential()});
        await wait();
        const name = find('[data-profile-name="main"]');
        name.value = 'Work API';
        name.events.input[0]({target: name});
        const key = find('[data-profile-key="main"]');
        key.value = 'typed-key-1';
        key.events.input[0]({target: key});
      };
      const typeKey = async () => {
        find('[data-profile-create="main"]').events.click[0]();
        await wait();
      };
      await fill();
      const keys = () => posts('/_local/engine-profiles')
        .map(call => call.headers['Idempotency-Key']);
      await typeKey();                       // refused, so the form stays as it is
      const first = keys()[0];
      find('[data-profile-create="main"]').events.click[0]();
      await wait();                          // the same form again: one request, replayed
      const second = keys()[1];
      find('[data-profile-cancel="main"]').events.click[0]();
      await wait();
      find('[data-profile-save="main"]').events.click[0]();
      await wait();
      await fill();                          // a fresh form with the same words
      await typeKey();                       // …yet a new request, because that form is over
      const third = keys()[2];
      console.log(JSON.stringify({first, second, third, bodies: posts('/_local/engine-profiles')
        .map(call => call.body.credential)}));
    """,
        create_status=503,
        create_body="The OS credential store is unavailable",
    )
    assert data["first"] == data["second"], "a retry of the same form must replay (#1464 F10)"
    assert data["third"] != data["second"], "a cancelled form is over: the next save is new"
    assert data["bodies"][2] == data["bodies"][0], "the two requests are identical in content"
    assert all(len(key) == 32 for key in (data["first"], data["second"], data["third"]))
    assert data["bodies"][2] == {"kind": "provided", "api_key": "typed-key-1"}, (
        "the body still carries the key: only the map that outlives the form may not"
    )


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_f26_an_open_update_form_saves_the_revision_it_was_opened_on() -> None:
    """Saving cannot overwrite a change another window made while this form was open."""
    data = _run(
        r"""
      // Answer the write this test makes, and record it like the harness's own stub does.
      const outer = globalThis.fetch;
      globalThis.fetch = async (url, options = {}) => {
        if (url === '/_local/engine-profiles/01J0A' && options.method === 'PUT') {
          const body = JSON.parse(options.body);
          calls.push({url, method: 'PUT', headers: options.headers ?? {}, body});
          return new Response(JSON.stringify({...list.items[0], ...body, revision: 4}),
            {status: 200});
        }
        return outer(url, options);
      };
      find('[data-profile-manage="main"]').events.click[0]();
      await wait();
      find('[data-profile-update-open="01J0A"]').events.click[0]();
      await wait();
      const model = find('[data-profile-update-model="01J0A"]');
      model.value = 'model-form';
      model.events.input[0]({target: model});
      // Another window revised the same connection while this form stood open, and this page has
      // since re-read the list: the rendered entry is newer than the form.
      list = {...list, revision: list.revision + 1,
        items: [{...list.items[0], revision: 3, model: 'model-other'}]};
      const {refreshProfiles} = await import(__PROFILES__);
      await refreshProfiles();
      await wait();
      const rendered = find('[data-profile-update-model="01J0A"]').value;
      find('[data-profile-update-save="01J0A"]').events.click[0]();
      await wait();
      const put = posts('/_local/engine-profiles/01J0A')[0];
      console.log(JSON.stringify({
        rendered,
        body: put ? put.body : null,
        message: find('[data-profile-message="main"]')?.textContent ?? null,
      }));
    """,
        items=[saved("01J0A", "Daily API")],
    )
    assert data["rendered"] == "model-form", "the open form keeps what the owner typed"
    assert data["body"]["model"] == "model-form", "and saves what they are looking at"
    assert data["body"]["expected_revision"] == 2, "the revision the form was opened on (#1464 F26)"
    assert data["body"]["credential"] == {
        "kind": "profile",
        "profile_id": "01J0A",
        "expected_profile_revision": 2,
    }, "so the key it keeps is the one that URL had when the form opened"


def _row_script(body: str, captured: dict[str, Any], live: dict[str, Any]) -> str:
    """One ROW_HARNESS script with the two views its row is drawn with, and its one saved item."""
    listing = {
        "revision": 1,
        "items": [saved("01J0A", "Daily API")],
        "active": {"main": None, "system1": None},
        "pending_cleanup": [],
        "problems": [],
    }
    return ROW_HARNESS.replace("__LIST__", json.dumps(listing)).replace(
        "__VIEW__", json.dumps(live)
    ) + body.replace("__CAPTURED__", json.dumps(captured)).replace("__LIVE__", json.dumps(live))


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_f29_a_repaint_a_poll_deferred_is_painted_once_focus_leaves() -> None:
    """A poll that must not disturb the owner leaves its repaint owed, and the next tick pays it."""
    captured = engine_view(settings_revision=7, profile_id="01J0A", profile_name="Daily API")
    live = engine_view(settings_revision=9, profile_id="01J0A", profile_name="Nightly API")
    script = _row_script(
        r"""
      const {refreshRow, repaintDeferred} = await import(__PROFILES__);
      const captured = __CAPTURED__;
      const live = __LIVE__;
      let view = captured;
      const element = savedConnectionsRow({
        slot: 'main',
        view: captured,
        viewFor: () => view,
        draft: () => ({kind: 'openai', base_url: view.base_url, model: view.model}),
        statusText: 'Ready',
        statusTextFor: () => 'Ready',
        onChanged: () => {},
      });
      await wait();
      const line = () => element.find(n => matches(n, '[data-profile-current="main"]')).textContent;
      const watched = () => ({
        line: line(),
        options: element.find(n => matches(n, '[data-profile-select="main"]'))
          .children.map(option => option.attrs.value),
      });
      const before = watched();
      // The owner is in the dropdown when the poll's news arrives: the repaint is deferred.
      document.activeElement = element.find(n => matches(n, '[data-profile-select="main"]'));
      view = live;
      refreshRow('main');
      const held = watched();
      // A tick that runs before they leave must not take it either — and must not drop it.
      repaintDeferred();
      const stillHeld = watched();
      // They click away: the next tick paints what it owed, with nothing of theirs to disturb.
      document.activeElement = null;
      repaintDeferred();
      console.log(JSON.stringify({before, held, stillHeld, after: watched()}));
    """,
        captured,
        live,
    )
    data = run_script(script)
    assert "Daily API" in data["before"]["line"], "the row starts on the view it was drawn with"
    assert data["held"] == data["before"], "a poll never repaints over an open dropdown (#1464 F23)"
    assert data["stillHeld"] == data["before"], "and never while the owner is still in it"
    assert "Nightly API" in data["after"]["line"], "the deferred repaint is paid (#1464 F29)"
    # The row the poll owes is one the whole page can pay: the settings poll finishes it.
    model_source = (ASSETS / "model.js").read_text(encoding="utf8")
    assert "repaintDeferred();" in model_source, "the poll tick must finish a repaint it deferred"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_f45_a_list_reread_leaves_the_row_the_owner_is_in_alone() -> None:
    """A list re-read paints the other rows; the open dropdown's paint stays owed."""
    captured = engine_view(settings_revision=7, profile_id="01J0A", profile_name="Daily API")
    live = engine_view(settings_revision=9, profile_id="01J0A", profile_name="Nightly API")
    script = _row_script(
        r"""
      const {refreshProfiles, repaintDeferred} = await import(__PROFILES__);
      const captured = __CAPTURED__;
      const live = __LIVE__;
      let view = captured;
      const element = savedConnectionsRow({
        slot: 'main',
        view: captured,
        viewFor: () => view,
        draft: () => ({kind: 'openai', base_url: view.base_url, model: view.model}),
        statusText: 'Ready',
        statusTextFor: () => 'Ready',
        onChanged: () => {},
      });
      await wait();
      const line = () => element.find(n => matches(n, '[data-profile-current="main"]')).textContent;
      const options = () => element.find(n => matches(n, '[data-profile-select="main"]'))
        .children.map(option => option.attrs.value);
      const watched = () => ({line: line(), options: options()});
      const reads = () => calls.filter(
        c => c.url === '/_local/engine-profiles' && c.method === 'GET').length;
      const before = watched();
      const readsBefore = reads();
      // Another window activated this slot's connection, or saved its settings by hand; here the
      // owner has the saved-connections dropdown open when the 1 Hz poll re-reads the list.
      document.activeElement = element.find(n => matches(n, '[data-profile-select="main"]'));
      view = live;
      await refreshProfiles();
      const held = watched();
      // A tick that runs before they leave must not take it either — and must not drop it.
      repaintDeferred();
      const stillHeld = watched();
      // They click away: the tick after paints what the re-read owed them.
      document.activeElement = null;
      repaintDeferred();
      console.log(JSON.stringify({
        before, held, stillHeld, after: watched(), reread: reads() > readsBefore,
      }));
    """,
        captured,
        live,
    )
    data = run_script(script)
    assert data["reread"], "the poll's re-read of the list really ran"
    assert "Daily API" in data["before"]["line"], "the row starts on the view it was drawn with"
    assert data["held"] == data["before"], "a re-read leaves an open dropdown alone (#1464 F45)"
    assert data["stillHeld"] == data["before"], "and never repaints while the owner is still in it"
    assert "Nightly API" in data["after"]["line"], "the repaint the re-read owed is paid, not lost"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_f30_a_conflict_reloads_the_panel_and_rebases_the_open_form() -> None:
    """The message says reload and retry, so the panel reloads: the retry must be a real one."""
    data = _run(
        r"""
      const outer = globalThis.fetch;
      let writes = 0;
      globalThis.fetch = async (url, options = {}) => {
        if (url === '/_local/engine-profiles/01J0A' && options.method === 'PUT') {
          writes += 1;
          const body = JSON.parse(options.body);
          calls.push({url, method: 'PUT', headers: options.headers ?? {}, body});
          if (writes === 1) {
            // Another window got there first: this revision is gone, and the list says so.
            list = {...list, revision: list.revision + 1,
              items: [{...list.items[0], revision: 5, model: 'model-other'}]};
            return new Response(
              JSON.stringify({detail: 'That saved connection changed; reload and retry'}),
              {status: 409},
            );
          }
          return new Response(JSON.stringify({...list.items[0], ...body, revision: 6}),
            {status: 200});
        }
        return outer(url, options);
      };
      const reads = () => calls.filter(
        call => call.url === '/_local/engine-profiles' && call.method === 'GET').length;
      find('[data-profile-manage="main"]').events.click[0]();
      await wait();
      find('[data-profile-update-open="01J0A"]').events.click[0]();
      await wait();
      const model = find('[data-profile-update-model="01J0A"]');
      model.value = 'model-form';
      model.events.input[0]({target: model});
      const readsBefore = reads();
      find('[data-profile-update-save="01J0A"]').events.click[0]();
      await wait();
      const refused = {
        message: find('[data-profile-message="main"]')?.textContent ?? null,
        reads: reads() - readsBefore,
        // The form is still the owner's: nothing they typed is thrown away by the reload.
        form: find('[data-profile-update-model="01J0A"]')?.value ?? null,
      };
      find('[data-profile-update-save="01J0A"]').events.click[0]();
      await wait();
      const puts = posts('/_local/engine-profiles/01J0A');
      console.log(JSON.stringify({
        refused,
        saved: puts[1]?.body ?? null,
        message: find('[data-profile-message="main"]')?.textContent ?? null,
      }));
    """,
        items=[saved("01J0A", "Daily API")],
    )
    assert data["refused"]["message"] == "That saved connection changed; reload and retry", (
        "the server's reason is what the owner reads"
    )
    assert data["refused"]["reads"] >= 1, "so the panel re-reads instead of leaving a stale row"
    assert data["refused"]["form"] == "model-form", "the reload never discards what was typed"
    assert data["saved"]["expected_revision"] == 5, "the retry runs on the revision now current"
    assert data["saved"]["model"] == "model-form", "and saves exactly what the owner is looking at"
    assert data["message"].startswith("Saved"), "and the retry succeeds rather than failing again"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_f32_the_save_form_ignores_a_draft_for_another_backend() -> None:
    """Save as pre-fills what the slot runs: a draft of another backend's fields is not that."""
    captured = engine_view(settings_revision=7)
    script = _row_script(
        r"""
      const captured = __CAPTURED__;
      const element = savedConnectionsRow({
        slot: 'main',
        view: captured,
        viewFor: () => captured,
        // The backend picker says CLI, whose model is not a URL-and-key connection at all.
        draft: () => ({
          kind: 'claude-code',
          base_url: '',
          model: 'claude-sonnet-4-5',
          api_key: 'cli-typed',
          allow_insecure_http: false,
        }),
        statusText: 'Ready',
        statusTextFor: () => 'Ready',
        onChanged: () => {},
      });
      await wait();
      element.find(n => matches(n, '[data-profile-save="main"]')).events.click[0]();
      await wait();
      console.log(JSON.stringify({
        kind: 'openai',
        base_url: element.find(n => matches(n, '[data-profile-base-url="main"]')).value,
        model: element.find(n => matches(n, '[data-profile-model="main"]')).value,
        key: element.find(n => matches(n, '[data-profile-key="main"]'))?.value ?? null,
        // The select marks its choice on the option, the way the page builds it.
        credential: element.find(n => matches(n, '[data-profile-credential="main"]')).children
          .filter(option => 'selected' in option.attrs).map(option => option.attrs.value),
      }));
    """,
        captured,
        captured,
    )
    data = run_script(script)
    assert data["model"] == "model-a", "the saved slot's own model, not the CLI draft's (#1464 F32)"
    assert data["base_url"] == "https://api.example.com/v1", "and the URL that model belongs to"
    assert data["key"] is None, "so no key field appears: this slot's key is not re-typed"
    assert data["credential"] == ["slot"], "the form offers the key this slot already holds"

    # An API-shaped draft that says nothing about consent still takes the saved slot's answer: the
    # form must never drop a consent the owner already gave (#1464 F6, F32).
    plain = engine_view(base_url="http://10.0.0.5:8080/v1", allow_insecure_http=True)
    kept = _row_script(
        r"""
      const captured = __CAPTURED__;
      const element = savedConnectionsRow({
        slot: 'main',
        view: captured,
        viewFor: () => captured,
        draft: () => ({kind: 'openai', api_key: ''}),
        statusText: 'Ready',
        statusTextFor: () => 'Ready',
        onChanged: () => {},
      });
      await wait();
      element.find(n => matches(n, '[data-profile-save="main"]')).events.click[0]();
      await wait();
      console.log(JSON.stringify({
        checked: element.find(n => matches(n, '[data-profile-http="main"]'))?.checked ?? null,
      }));
    """,
        plain,
        plain,
    )
    assert run_script(kept)["checked"] is True, "the saved consent survives a draft that omits it"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_f34_a_rename_form_saves_the_revision_it_was_opened_on() -> None:
    """A rename cannot overwrite another window's rename with the name this form still holds."""
    data = _run(
        r"""
      const outer = globalThis.fetch;
      globalThis.fetch = async (url, options = {}) => {
        if (url === '/_local/engine-profiles/01J0A' && options.method === 'PATCH') {
          const body = JSON.parse(options.body);
          calls.push({url, method: 'PATCH', headers: options.headers ?? {}, body});
          return new Response(JSON.stringify({...list.items[0], name: body.name, revision: 8}),
            {status: 200});
        }
        return outer(url, options);
      };
      find('[data-profile-manage="main"]').events.click[0]();
      await wait();
      find('[data-profile-rename-open="01J0A"]').events.click[0]();
      await wait();
      const name = find('[data-profile-rename-name="01J0A"]');
      name.value = 'typed name';
      name.events.input[0]({target: name});
      // Another window renamed the same connection while this form stood open, and this page has
      // since re-read the list: the rendered entry is newer than the form.
      list = {...list, revision: list.revision + 1,
        items: [{...list.items[0], revision: 5, name: 'other name'}]};
      const {refreshProfiles} = await import(__PROFILES__);
      await refreshProfiles();
      await wait();
      find('[data-profile-rename-save="01J0A"]').events.click[0]();
      await wait();
      const patch = posts('/_local/engine-profiles/01J0A')[0];
      console.log(JSON.stringify({
        body: patch ? patch.body : null,
        message: find('[data-profile-message="main"]')?.textContent ?? null,
      }));
    """,
        items=[saved("01J0A", "Daily API")],
    )
    assert data["body"]["name"] == "typed name", "the form saves the name the owner typed"
    assert data["body"]["expected_revision"] == 2, "the revision it was opened on (#1464 F34)"
    assert data["message"].startswith("Renamed"), "and the rename it does make is reported"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_f36_a_rebased_update_keeps_the_name_another_window_set() -> None:
    """The update form has no name field, so its rebase must take the name now current."""
    data = _run(
        r"""
      const outer = globalThis.fetch;
      let writes = 0;
      globalThis.fetch = async (url, options = {}) => {
        if (url === '/_local/engine-profiles/01J0A' && options.method === 'PUT') {
          writes += 1;
          const body = JSON.parse(options.body);
          calls.push({url, method: 'PUT', headers: options.headers ?? {}, body});
          if (writes === 1) {
            // Another window renamed this connection, which moved the revision this form holds.
            list = {...list, revision: list.revision + 1,
              items: [{...list.items[0], revision: 5, name: 'Renamed elsewhere'}]};
            return new Response(
              JSON.stringify({detail: 'That saved connection changed; reload and retry'}),
              {status: 409},
            );
          }
          return new Response(JSON.stringify({...list.items[0], ...body, revision: 6}),
            {status: 200});
        }
        return outer(url, options);
      };
      find('[data-profile-manage="main"]').events.click[0]();
      await wait();
      find('[data-profile-update-open="01J0A"]').events.click[0]();
      await wait();
      const model = find('[data-profile-update-model="01J0A"]');
      model.value = 'model-form';
      model.events.input[0]({target: model});
      find('[data-profile-update-save="01J0A"]').events.click[0]();
      await wait();
      find('[data-profile-update-save="01J0A"]').events.click[0]();
      await wait();
      const puts = posts('/_local/engine-profiles/01J0A');
      console.log(JSON.stringify({
        first: puts[0]?.body ?? null,
        retried: puts[1]?.body ?? null,
        message: find('[data-profile-message="main"]')?.textContent ?? null,
      }));
    """,
        items=[saved("01J0A", "Daily API")],
    )
    assert data["first"]["name"] == "Daily API", "the form left with the name it was opened on"
    assert data["retried"]["expected_revision"] == 5, "the retry runs on the revision now current"
    assert data["retried"]["name"] == "Renamed elsewhere", (
        "and carries the name another window set, not the one it still holds (#1464 F36)"
    )
    assert data["retried"]["model"] == "model-form", "while still saving what the owner typed"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_f40_the_same_endpoint_typed_with_a_trailing_slash_keeps_its_key_option() -> None:
    """The server stores a base URL without trailing slashes, so the guard compares that form.

    Typing the slot's own URL with one extra slash is the same endpoint: the slot's key is still
    offered, and the save goes through instead of being refused for a key that does fit (#1464
    F40).
    """
    data = run_script(
        HARNESS.replace("__VIEWS__", json.dumps([engine_view()]))
        .replace(
            "__LIST__",
            json.dumps(
                {
                    "revision": 1,
                    "items": [],
                    "active": {"main": None, "system1": None},
                    "pending_cleanup": [],
                    "problems": [],
                }
            ),
        )
        .replace("__SLOTS__", "views")
        .replace("__CREATE_STATUS__", "201")
        .replace("__CREATE_BODY__", "null")
        .replace("__CREATED__", json.dumps(saved("01J0A", "Work API")))
        .replace("__ACTIVATE_ID__", json.dumps("01J0A"))
        + r"""
      find('[data-profile-save="main"]').events.click[0]();
      await wait();
      const name = find('[data-profile-name="main"]');
      name.value = 'Work API';
      name.events.input[0]({target: name});
      const url = find('[data-profile-base-url="main"]');
      url.value = 'https://api.example.com/v1/';
      url.events.input[0]({target: url});
      const offer = kind => find('[data-profile-credential="main"]').children
        .find(o => o.attrs.value === kind);
      const offered = !offer('slot').disabled;
      find('[data-profile-create="main"]').events.click[0]();
      await wait();
      const create = posts('/_local/engine-profiles')[0] ?? null;
      console.log(JSON.stringify({
        offered,
        posts: posts('/_local/engine-profiles').length,
        body: create?.body ?? null,
        message: find('[data-profile-message="main"]')?.textContent ?? null,
      }));
    """,
    )
    assert data["offered"] is True, "the same endpoint with one slash is still the same endpoint"
    assert data["posts"] == 1, "the save reaches the server"
    assert data["body"]["base_url"] == "https://api.example.com/v1/"
    assert data["body"]["credential"] == {
        "kind": "slot",
        "slot": "main",
        "expected_slot_revision": 7,
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_f43_a_view_with_no_connection_wins_over_a_stale_registry_marker() -> None:
    """What a slot runs comes from the server, and its own view is the answer for "nothing".

    The registry marker is read at mount and after this page's own actions, so another window
    saving the slot by hand leaves it naming a connection the slot already left. The row must
    read the live view instead, not draw the stale name as the slot's current connection (#1464
    F43).
    """
    listed = saved("01J0A", "Daily API")
    data = run_script(
        HARNESS.replace("__VIEWS__", json.dumps([engine_view()]))
        .replace(
            "__LIST__",
            json.dumps(
                {
                    "revision": 3,
                    "items": [listed],
                    "active": {
                        "main": {
                            "slot": "main",
                            "id": "01J0A",
                            "name": "Daily API",
                            "revision": 2,
                            "outdated": False,
                        },
                        "system1": None,
                    },
                    "pending_cleanup": [],
                    "problems": [],
                }
            ),
        )
        .replace("__SLOTS__", "views")
        .replace("__CREATE_STATUS__", "201")
        .replace("__CREATE_BODY__", "null")
        .replace("__CREATED__", json.dumps(listed))
        .replace("__ACTIVATE_ID__", json.dumps("01J0A"))
        + r"""
      const option = find('[data-profile-select="main"]').children
        .find(o => o.attrs.value === '01J0A');
      console.log(JSON.stringify({
        current: find('[data-profile-current="main"]').textContent,
        option: option.textContent,
      }));
    """,
    )
    assert data["current"] == "Current connection (not saved)", (
        "the slot runs hand-typed settings, whatever the registry still says"
    )
    assert "(current)" not in data["option"], "the stale marker is not drawn as current"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_f43_a_re_read_asked_for_during_a_read_is_owed_not_dropped() -> None:
    """The list is re-read for a slot change another window made, and that request survives.

    A re-read that arrives while one is in flight asked for an answer newer than the one on its
    way, so dropping it would leave the registry marker stale exactly when it was being corrected
    (#1464 F43).
    """
    data = run_script(r"""
      const {setSetupToken, sources} = await import(__CLIENT__);
      setSetupToken('owner-test-token');
      sources.engines = {mode: 'live', reason: null};  // the saved-connections API exists
      let release;
      const gate = new Promise(r => { release = r; });
      let lists = 0;
      globalThis.fetch = async (url) => {
        if (url !== '/_local/engine-profiles') throw new Error(`unexpected ${url}`);
        lists += 1;
        if (lists === 1) await gate;
        return new Response(JSON.stringify({revision: lists, items: [],
          active: {main: null, system1: null}, pending_cleanup: [], problems: []}), {status: 200});
      };
      const {refreshProfiles} = await import(__PROFILES__);
      const first = refreshProfiles();
      refreshProfiles();
      release();
      await first;
      console.log(JSON.stringify({lists}));
    """)
    assert data["lists"] == 2, "the second request was kept and answered"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_f47_closing_the_save_form_drops_the_key_it_was_holding() -> None:
    """The Save as button closes the form like Cancel does, so the typed key leaves with it.

    A form closed without Cancel used to keep `state.form[slot]`, so opening the panel again showed
    the secret the owner believed they had closed the door on, and the request the idempotency map
    still held came back with it (#1464 F47).
    """
    data = _run(
        r"""
      find('[data-profile-save="main"]').events.click[0]();
      await wait();
      const credential = find('[data-profile-credential="main"]');
      credential.value = 'provided';
      credential.events.change[0]({target: credential});
      await wait();
      const name = find('[data-profile-name="main"]');
      name.value = 'Work API';
      name.events.input[0]({target: name});
      const key = find('[data-profile-key="main"]');
      key.value = 'typed-key-1';
      key.events.input[0]({target: key});
      const typed = key.value;
      // Closed with the button that opened it, never with Cancel.
      find('[data-profile-save="main"]').events.click[0]();
      await wait();
      const closed = find('[data-profile-key="main"]') === null;
      find('[data-profile-save="main"]').events.click[0]();
      await wait();
      const reopenedKey = find('[data-profile-key="main"]');
      console.log(JSON.stringify({
        typed,
        closed,
        key: reopenedKey === null ? null : reopenedKey.value,
        name: find('[data-profile-name="main"]').value,
        credential: find('[data-profile-credential="main"]').value,
      }));
    """,
    )
    assert data["typed"] == "typed-key-1", "the key really was typed into the open form"
    assert data["closed"], "closing the form takes its fields away with it"
    assert data["key"] in (None, ""), (
        "reopening the form shows an empty key field, never the closed form's secret (#1464 F47)"
    )
    assert data["name"] == "", "the reopened form is a new one, not the closed one repainted"
    assert data["credential"] != "provided", "and it does not come back in the typed-key state"
