"""The desktop shell speaks the GUI's language (#1042): ``desktop/i18n.js`` and its catalog.

The page reports the owner's pick over the preload bridge; the shell keeps it on disk, so the tray
is right before a window opens. Every string the shell writes itself is keyed by its English text
(as in the GUI, #946); text from PPMA, models and apps is shown as it came.
"""

# Chinese text in assertions is meant to use full-width punctuation.
# ruff: noqa: RUF001

from __future__ import annotations

import json
import re
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
DESKTOP = ROOT / "desktop"
GUI = ROOT / "src/ppma/api/gui_assets/js"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

_STRING = r'"((?:[^"\\]|\\.)*)"|\'((?:[^\'\\]|\\.)*)\''
_T = re.compile(r"\bt\(\s*(?:" + _STRING + ")")
_HAN = r"[㐀-鿿]"


def _catalog() -> dict[str, str]:
    text = (DESKTOP / "i18n-zh.js").read_text(encoding="utf-8")
    body = text[text.index("module.exports = ") + len("module.exports = ") : text.rindex(";")]
    found = json.loads(body)
    assert isinstance(found, dict)
    return found


def _keys() -> set[str]:
    """Every English key the shell passes to ``t``, plus the tables it translates by value."""
    keys: set[str] = set()
    for file in DESKTOP.glob("*.js"):
        for match in _T.finditer(file.read_text(encoding="utf-8")):
            double, single = match.groups()
            keys.add(
                json.loads(f'"{double}"') if double is not None else single.replace("\\'", "'")
            )
    notices = (DESKTOP / "notices.js").read_text(encoding="utf-8")
    titles = notices.split("const KIND_TITLES = {", 1)[1].split("};", 1)[0]
    keys |= set(re.findall(r':\s*"([^"]+)"', titles))
    names = (DESKTOP / "askpage.js").read_text(encoding="utf-8").split("const APP_NAMES = ", 1)[1]
    keys |= set(re.findall(r':\s*"([^"]+)"', names.split("};", 1)[0]))
    return keys


def _node(script: str) -> Any:
    """Run ``script`` with ``i`` (i18n.js) and ``req(name)`` for the shell's modules; print JSON."""
    prelude = (
        f"const dir = {json.dumps(str(DESKTOP))};\n"
        "const req = (name) => require(require('node:path').join(dir, name));\n"
        "const i = req('i18n.js');\n"
    )
    result = subprocess.run(
        ["node", "--input-type=commonjs"],
        input=prelude + script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


# ------------------------------------------------------------------ the catalog


def test_every_shell_string_has_chinese_and_nothing_is_left_over() -> None:
    catalog, keys = _catalog(), _keys()
    assert sorted(keys - catalog.keys()) == []
    assert sorted(catalog.keys() - keys) == []


def test_the_chinese_keeps_every_placeholder_and_invents_none() -> None:
    for english, chinese in _catalog().items():
        assert sorted(re.findall(r"\{\w+\}", chinese)) == sorted(re.findall(r"\{\w+\}", english)), (
            english
        )


def test_the_chinese_reads_as_the_gui_writes_it() -> None:
    """你 not 您, full-width punctuation by Han text, a space between Han and Latin or digits."""
    for english, chinese in _catalog().items():
        assert "您" not in chinese, english
        assert "..." not in chinese, english  # progress is "…"
        assert not re.search(_HAN + r"[,.;:?!()]|[,;:?!()]" + _HAN, chinese), (english, chinese)
        assert not re.search(_HAN + r"[A-Za-z0-9]|[A-Za-z0-9]" + _HAN, chinese), (english, chinese)
        if english.endswith("…"):
            assert chinese.endswith("…"), english


def test_shared_terms_match_the_gui() -> None:
    gui = (GUI / "i18n" / "zh.js").read_text(encoding="utf-8")
    shell = _catalog()
    for english in ("Cancel", "Send", "Sending…"):
        assert f'"{english}": "{shell[english]}"' in gui, english
    assert "动态" in shell["Received. PPMA acts on your answer; it shows in PPMA's feed."]


# ------------------------------------------------------------------ the lookup and the pick


@needs_node
def test_lookup_falls_back_to_english_and_spaces_filled_values() -> None:
    out = _node(
        """
        const before = i.t("Running on 127.0.0.1:{port} (attached)", { port: 8765 });
        i.use("zh");
        console.log(JSON.stringify([
          before,
          i.t("Not a key {x}", { x: 1 }),
          i.t("From {app}", { app: "jira" }),
          i.t("From {app}", { app: "日历和提醒事项" }),
          i.t("PPMA exited ({code})", { code: 1 }),
          i.htmlLang(), i.use("fr"), i.htmlLang(),
        ]));
        """
    )
    assert out == [
        "Running on 127.0.0.1:8765 (attached)",
        "Not a key 1",
        "来自 jira",
        "来自日历和提醒事项",
        "PPMA 已退出（1）",
        "zh-CN",
        "en",
        "en",
    ]


@needs_node
def test_the_system_language_is_the_first_one_the_shell_speaks() -> None:
    out = _node(
        """
        console.log(JSON.stringify([
          i.fromSystem(["zh-Hans-CN", "en-US"]), i.fromSystem(["fr-FR", "zh_CN"]),
          i.fromSystem(["en-GB", "zh-CN"]), i.fromSystem(["de"]), i.fromSystem([]),
        ]));
        """
    )
    assert out == ["zh", "zh", "en", "en", "en"]


@needs_node
def test_the_pick_is_kept_privately_and_null_follows_the_system(tmp_path: Path) -> None:
    file = tmp_path / "d" / "language.json"
    out = _node(
        f"""
        const file = {json.dumps(str(file))};
        const out = [i.readPick(file)];
        i.writePick("zh", file); out.push(i.readPick(file));
        i.writePick("xx", file); out.push(i.readPick(file));
        i.writePick(null, file); out.push(i.readPick(file));
        require("node:fs").writeFileSync(file, "not json"); out.push(i.readPick(file));
        console.log(JSON.stringify(out));
        """
    )
    assert out == [None, "zh", None, None, None]
    assert stat.S_IMODE(file.parent.stat().st_mode) == 0o700
    file.unlink()
    _node(f"i.writePick('en', {json.dumps(str(file))}); console.log('1');")
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert json.loads(file.read_text()) == {"language": "en"}


# ------------------------------------------------------------------ what the shell shows


@needs_node
def test_a_question_window_speaks_chinese_and_keeps_the_question_as_written() -> None:
    out = _node(
        """
        i.use("zh");
        const n = req("notices.js");
        const q = n.parseAsk({
          heading: "Move the run to 7am?", prompt: "Rain at 6.", app: "eventkit",
          choices: [{ label: "Yes", effect: "Moves it." }], why: { rationale: "Rain </script>" },
        });
        const page = req("askpage.js").askPage(q);
        console.log(JSON.stringify({ title: q.title, later: q.later, page }));
        """
    )
    assert out["title"] == "PPMA 需要你做个决定"
    assert out["later"] == {"label": "稍后再问我", "effect": "现在先不处理，稍后会再问你。"}
    page = out["page"]
    assert '<html lang="zh-CN">' in page
    for words in ("来自日历和提醒事项", "PPMA 为什么问这个？", "稍后再问我", '"正在发送…"'):
        assert words in page
    for given in ("Move the run to 7am?", "Rain at 6.", ">Yes<", "Moves it."):
        assert given in page  # PPMA's and the app's words stay as they came
    script = page.split("<script>", 1)[1]
    assert "</script>" not in script.split("const effect", 1)[0]


@needs_node
def test_english_stays_as_it_was() -> None:
    out = _node(
        """
        const n = req("notices.js");
        const q = n.parseAsk({ heading: "H", choices: [{ label: "A", effect: "" }], app: "code" });
        const page = req("askpage.js").askPage(q);
        const inbox = req("inbox.js");
        const u = req("update.js");
        console.log(JSON.stringify({
          title: q.title, later: q.later.label, lang: page.includes('<html lang="en">'),
          from: page.includes(">From Code<"), sending: page.includes('"Sending…"'),
          more: inbox.noticesFor(
            [1, 2, 3, 4].map((k) => ({ id: String(k), kind: "notification" })),
          )[0].title,
          version: u.versionLabel(u.installInfo({
            install: { channel: "stable", ref: "main", commit: "abcdef123" },
          })),
          update: u.updateLabel(u.installInfo({ install: { channel: "ref", ref: "v1" } })),
        }));
        """
    )
    assert out == {
        "title": "PPMA needs your decision",
        "later": "Ask me later",
        "lang": True,
        "from": True,
        "sending": True,
        "more": "2 more in PPMA",
        "version": "PPMA · stable (no release yet: main @ abcdef1)",
        "update": "Reinstall v1…",
    }


@needs_node
def test_notifications_versions_and_backup_reasons_in_chinese(tmp_path: Path) -> None:
    out = _node(
        """
        i.use("zh");
        const inbox = req("inbox.js");
        const u = req("update.js");
        const b = req("backup.js");
        const items = [1, 2, 3, 4].map(
          (k) => ({ id: String(k), kind: "question", status: "pending" }),
        );
        const notices = inbox.noticesFor(items);
        const q = inbox.questionFor({ id: "1", title: "Lunch?", options: ["Noodles"] }, "me");
        (async () => {
          const moved = await b.applyMove({
            dir: "/x", previous: null, write: () => {}, removeEmpty: () => {},
            restart: async () => ({ ok: false, reason: "boom" }),
          });
          console.log(JSON.stringify({
            more: notices[0].title, ask: notices[1].title, sub: notices[1].subtitle,
            heading: q.heading, effect: q.choices[0].effect, later: q.later.effect,
            stable: u.versionLabel(u.installInfo({
              install: { channel: "stable", ref: "v0.4.0", version: "0.4.0" },
            })),
            update: u.updateLabel(u.installInfo({ install: { channel: "stable" } })),
            moved: moved.reason,
          }));
        })();
        """
    )
    assert out == {
        "more": "PPMA 里还有 2 条新消息",
        "ask": "PPMA 有个问题想问你",
        "sub": "请在 PPMA 里回答",
        "heading": "Lunch?",
        "effect": "回复 PPMA：Noodles",
        "later": "问题会在 PPMA 里保留，10 分钟后这个窗口会再弹出来。",
        "stable": "PPMA 0.4.0 · 稳定版",
        "update": "更新到最新稳定版…",
        "moved": "PPMA 没能用新的文件夹启动（boom），备份已改回原来的文件夹，"
        "但 PPMA 也没能重新启动：boom",
    }


# ------------------------------------------------------------------ the handoff


def test_the_page_reports_its_pick_and_the_shell_keeps_it() -> None:
    main = (DESKTOP / "main.js").read_text(encoding="utf-8")
    handler = main.split('ipcMain.handle("ppma:language", ', 1)[1].split("\n});", 1)[0]
    assert "if (!fromPage(event)) return null;" in handler  # only PPMA's own page may set it
    assert "writePick(code)" in handler
    assert "refreshTray()" in handler
    # the tray is built in the kept language (else the system's) before any window
    ready = main.split("app.whenReady().then(", 1)[1]
    assert ready.index("use(readPick() ?? systemLanguage())") < ready.index("createTray()")
    assert '"ppma:language"' in (DESKTOP / "preload.js").read_text(encoding="utf-8")
    assert "setLanguage:" in (DESKTOP / "preload.js").read_text(encoding="utf-8")
    page = (GUI / "main.js").read_text(encoding="utf-8")
    assert "shell.setLanguage?.(languagePinned() ? language() : null)" in page
    picker = (GUI / "language.js").read_text(encoding="utf-8")
    assert "window.ppmaShell?.setLanguage?.(code)" in picker
    assert picker.index("setLanguage?.(code)") < picker.index("window.location.reload()")
