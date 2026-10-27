"""#946: the GUI's interface language — catalogs, fallback to English, and the browser default.

The helpers run in node against stubbed ``window``/``navigator`` (skipped without node).
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from ppma.api.gui import ASSETS
from scripts import i18n_report

PLACEHOLDER = re.compile(r"\{\w+\}")


def test_zh_catalog_is_strict_json_and_invents_no_placeholder() -> None:
    zh = i18n_report.catalog("zh")
    assert zh["Language"] == "语言"
    for english, chinese in zh.items():
        # Chinese may drop one (no "it/them", no verb agreement), never add one.
        assert set(PLACEHOLDER.findall(chinese)) <= set(PLACEHOLDER.findall(english)), english
        assert chinese.strip(), english


def test_zh_catalog_names_each_key_once() -> None:
    """A repeated key is silent in JS and JSON (the last wins), so a later edit of one is lost."""
    text = (ASSETS / "js" / "i18n" / "zh.js").read_text(encoding="utf-8")
    body = text[text.index("export default") + len("export default") : text.rindex(";")]
    seen: list[str] = []

    def note(pairs: list[tuple[str, object]]) -> dict[str, object]:
        seen.extend(key for key, _ in pairs)
        return dict(pairs)

    json.loads(body, object_pairs_hook=note)
    repeated = sorted({key for key in seen if seen.count(key) > 1})
    assert repeated == []


def test_every_gui_string_has_a_zh_entry() -> None:
    """#1478: a key the GUI passes to t/tx/tn with no zh entry shows English to a zh user."""
    missing = sorted(i18n_report.keys() - i18n_report.catalog("zh").keys())
    assert missing == []


def test_zh_keeps_different_controls_apart() -> None:
    """#1479: controls that do different things must not share one accessible name in zh."""
    zh = i18n_report.catalog("zh")
    for one, other in (("Ask", "Send"), ("Link", "Link it"), ("Allow", "Allowed")):
        assert zh[one] != zh[other], (one, other)


SCOPED_LABELS = {
    "Update the {slot}": "Update",
    "Test connection for the {slot}": "Test connection",
    "Save the {slot}": "Save",
    "Cancel editing the {slot}": "Cancel",
    "Save what the {engine} may see": "Save",
    "Save timezone": "Save",
    "Read again: app events": "Read again",
    "Read again: {name}": "Read again",
    "Configure app to link your first one": "Configure app",
}


def test_scoped_aria_labels_contain_the_visible_label() -> None:
    """#1479 F1/F2: an aria-label must contain the button's visible text (WCAG 2.5.3)."""
    zh = i18n_report.catalog("zh")
    for scoped, visible in SCOPED_LABELS.items():
        assert scoped.startswith(visible), scoped
        assert zh[scoped].startswith(zh[visible]), (zh[scoped], zh[visible])


def test_report_finds_t_tx_and_tn_keys() -> None:
    keys = i18n_report.keys()
    assert {"Language", "Settings", "{n} min ago"} <= keys


def _run(stored: str | None, languages: list[str], body: str) -> str:
    first = languages[0] if languages else None
    script = f"""
globalThis.window = {{ localStorage: {{
  value: {json.dumps(stored)},
  getItem() {{ return this.value; }},
  setItem(_k, v) {{ this.value = v; }},
  removeItem() {{ this.value = null; }},
}} }};
Object.defineProperty(globalThis, "navigator", {{
  value: {{ languages: {json.dumps(languages)}, language: {json.dumps(first)} }},
  configurable: true,
}});
const i18n = await import({json.dumps((ASSETS / "js" / "i18n.js").as_uri())});
{body}
"""
    command = ["node", "--input-type=module", "-e", script]
    done = subprocess.run(command, capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


@node
def test_a_picked_language_wins_over_the_browser() -> None:
    out = _run("zh", ["en-US"], 'console.log(i18n.language(), i18n.t("Language"), i18n.locale())')
    assert out == "zh 语言 zh-CN"


@node
def test_first_run_follows_the_browser_language() -> None:
    pinned = "console.log(i18n.language(), i18n.languagePinned())"
    assert _run(None, ["zh-CN", "en"], pinned) == "zh false"
    tag = "console.log(i18n.language(), i18n.locale())"
    assert _run(None, ["fr-FR", "en-GB"], tag) == "en en"
    assert _run(None, ["en-GB", "fr-FR"], tag) == "en undefined"
    assert _run("en", ["zh-CN", "en-US"], tag) == "en en"
    assert _run(None, ["fr-FR"], "console.log(i18n.language())") == "en"


@node
def test_untranslated_text_falls_back_to_english_with_placeholders() -> None:
    out = _run("zh", [], 'console.log(i18n.t("No such string, {name}.", { name: "Ada" }))')
    assert out == "No such string, Ada."


@node
def test_english_keeps_the_text_and_fills_counts() -> None:
    apps = '"{n} app", "{n} apps"'
    body = f'console.log(i18n.t("Language"), i18n.tn(1, {apps}), "|", i18n.tn(3, {apps}))'
    out = _run("en", ["zh-CN"], body)
    assert out == "Language 1 app | 3 apps"


@node
def test_tx_puts_elements_where_the_sentence_says() -> None:
    out = _run("en", [], 'console.log(JSON.stringify(i18n.tx("Open {link} now.", { link: 7 })))')
    assert json.loads(out) == ["Open ", 7, " now."]


@node
def test_set_language_remembers_and_null_follows_the_browser_again() -> None:
    body = """
i18n.setLanguage("zh");
const picked = [i18n.language(), window.localStorage.value];
i18n.setLanguage(null);
console.log(picked.join(","), i18n.language(), window.localStorage.value);
"""
    assert _run("en", ["en-US"], body) == "zh,zh en null"


@node
def test_chinese_spaces_filled_in_latin_and_joins_lists_natively() -> None:
    body = """
console.log(i18n.t("Your {what} information", { what: "Calendar" }));
const apps = i18n.listOf(["Calendar", "Diet", "Mail"]);
console.log(i18n.t("Language"), apps, i18n.listOf(["健康", "财务"], "or"));
"""
    out = _run("zh", [], body).splitlines()
    assert out[0] == "你的 Calendar 信息"
    assert out[1] == "语言 Calendar、Diet 和 Mail 健康或财务"


@node
def test_english_lists_keep_their_shape() -> None:
    out = _run("en", [], 'console.log(i18n.listOf(["Calendar", "Diet", "Mail"], "or"))')
    assert out == "Calendar, Diet or Mail"


@node
def test_picking_a_language_in_a_browser_keeps_the_setup_token() -> None:
    """#1044 F2: the reload must not drop the token main.js took from #token=…."""
    script = f"""
class N {{
  constructor(tag, text = null) {{
    this.tag = tag; this.text = text; this.children = []; this.attrs = {{}}; this.events = {{}};
  }}
  setAttribute(k, v) {{ this.attrs[k] = v; }}
  addEventListener(name, cb) {{ this.events[name] = cb; }}
  append(child) {{ this.children.push(child); }}
  replaceChildren() {{ this.children = []; }}
  all() {{ return [this, ...this.children.flatMap((c) => (c.all ? c.all() : []))]; }}
}}
globalThis.Node = N;
globalThis.document = {{ createElement: (t) => new N(t), createTextNode: (t) => new N("text", t) }};
const log = [];
globalThis.history = {{ replaceState: (_s, _t, url) => log.push(url) }};
globalThis.window = {{
  location: {{ pathname: "/app/", search: "", hash: "", reload: () => log.push("reload") }},
  localStorage: {{
    value: null, getItem() {{ return this.value; }}, setItem(_k, v) {{ this.value = v; }},
  }},
}};
const client = await import({json.dumps((ASSETS / "js" / "client.js").as_uri())});
client.setSetupToken("owner token");
const {{ renderLanguage }} = await import({json.dumps((ASSETS / "js" / "language.js").as_uri())});
const root = new N("root");
renderLanguage(root);
const zh = root.all().find((n) => n.tag === "input" && n.attrs.value === "zh");
zh.events.change();
console.log(JSON.stringify([window.localStorage.value, ...log]));
"""
    command = ["node", "--input-type=module", "-e", script]
    done = subprocess.run(command, capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == ["zh", "/app/#token=owner%20token", "reload"]


@node
def test_gui_tests_speak_english_on_a_chinese_host() -> None:
    """#1277: the harness pins the locale, so a zh-CN host still finds the GUI's English text."""
    target = "tests/api/test_privacy.py::test_a_kept_pin_is_shown_and_keep_pins_it_as_it_is"
    env = {**os.environ, "LC_ALL": "zh_CN.UTF-8", "LANG": "zh_CN.UTF-8"}
    root = Path(__file__).resolve().parents[2]
    argv = [
        sys.executable,
        "-m",
        "pytest",
        target,
        "-q",
        "-p",
        "no:xdist",
        "-p",
        "no:cacheprovider",
    ]
    done = subprocess.run(argv, cwd=root, env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout[-2000:]
