"""#464: the app's Backup and export page, and the desktop shell's backup move.

The page tests run ``backup.js`` in node against a stubbed ``fetch`` and a stubbed
``window.ppmaShell``; the shell tests run ``desktop/backup.js`` in node on a temporary directory.
The route test runs the default path with the fake agent. Skipped without node.
"""

import io
import json
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import pytest

from ppma.api.gui import ASSETS
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from tests.api import helpers
from tests.api import system_helpers as v0

DESKTOP = Path(__file__).resolve().parents[2] / "desktop"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

PRELUDE = """
class TestNode {
  constructor(tag, text = null) {
    this.tag = tag; this.text = text; this.children = []; this.events = {}; this.attrs = {};
    this.isConnected = true;
  }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener(name, cb) { this.events[name] = cb; }
  append(child) { this.children.push(child); }
  replaceChildren() { this.children = []; }
  remove() {}
  click() { globalThis.clicked.push({ href: this.attrs.href, download: this.attrs.download }); }
  closest() { return null; }
  flatten() { return [this, ...this.children.flatMap((n) => n.flatten ? n.flatten() : [])]; }
  get textContent() { return this.text ?? this.children.map((c) => c.textContent).join(""); }
}
globalThis.Node = TestNode;
globalThis.clicked = [];
globalThis.document = {
  createElement: (tag) => new TestNode(tag),
  createTextNode: (text) => new TestNode("text", text),
  body: new TestNode("body"),
};
URL.createObjectURL = (blob) => { globalThis.blobSize = blob.size; return "blob:zip"; };
URL.revokeObjectURL = () => {};
const calls = [];
const shellCalls = [];
"""

RUN = """
const settle = () => new Promise((r) => setTimeout(r, 0));
const client = await import(__CLIENT__);
client.setSetupToken("owner-token");
const { renderBackup } = await import(__BACKUP__);
const root = new TestNode("root");
renderBackup(root);
for (let i = 0; i < 4; i++) await settle();
const text = () => root.textContent;
const button = (label) =>
  root.flatten().find((n) => n.tag === "button" && n.textContent === label);
const seen = { first: text() };
__ACTIONS__
console.log(JSON.stringify({ ...seen, calls, shellCalls, clicked: globalThis.clicked }));
process.exit(0); // the page revokes the zip's URL a minute later; don't wait for that timer
"""

STATUS_OK = {
    "location": "/home/me/.local/share/ppma-backup",
    "interval_s": 300.0,
    "last": {
        "at": "2026-10-17T09:00:00+00:00",
        "outcome": "ok",
        "copy": "copy-1",
        "ppma_version": "0.1.0",
        "error": None,
    },
    "last_ok_at": "2026-10-17T09:00:00+00:00",
}


def _fetch(status: Any, *, status_code: int = 200) -> str:
    """A stub fetch: ``/_local/status`` answers ``{backup: status}``; the export answers a zip."""
    return f"""
globalThis.fetch = async (path, init) => {{
  calls.push({{ path, bearer: init.headers.Authorization ?? null,
    setup: init.headers["X-PPMA-Setup-Token"] ?? null }});
  if (path.startsWith("/_local/status"))
    return new Response(JSON.stringify({status_code} === 200 ? {{ backup: {json.dumps(status)} }}
      : {{ detail: "Not Found" }}), {{ status: {status_code} }});
  if (path.startsWith("/_local/export"))
    return new Response(new Uint8Array(2048), {{ status: 200, headers: {{
      "Content-Disposition": 'attachment; filename="ppma-export-20261017T100000.zip"' }} }});
  return new Response("null", {{ status: 404 }});
}};
"""


def _shell(disk: Any, move: Any) -> str:
    return f"""
globalThis.window = {{ location: {{ search: "" }}, ppmaShell: {{
  platform: "darwin",
  backupDisk: async (location) => {{
    shellCalls.push(["disk", location]); return {json.dumps(disk)};
  }},
  moveBackup: async () => {{ shellCalls.push(["move"]); return {json.dumps(move)}; }},
}} }};
"""


def _page(fetch: str, *, shell: str | None = None, actions: str = "") -> dict[str, Any]:
    window = shell or 'globalThis.window = { location: { search: "" } };\n'
    script = PRELUDE + window + fetch + RUN.replace("__ACTIONS__", actions)
    script = script.replace("__CLIENT__", json.dumps((ASSETS / "js" / "client.js").as_uri()))
    script = script.replace("__BACKUP__", json.dumps((ASSETS / "js" / "backup.js").as_uri()))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout)
    assert isinstance(seen, dict)
    return seen


@needs_node
def test_export_downloads_the_zip_as_the_owner_and_says_it_is_unencrypted() -> None:
    seen = _page(
        _fetch(STATUS_OK),
        actions="""
await button("Export as zip").events.click();
for (let i = 0; i < 4; i++) await settle();
seen.after = text();
""",
    )
    assert "Not encrypted." in seen["first"]
    assert "Last backup:" in seen["first"]
    assert "It worked." in seen["first"]
    assert "/home/me/.local/share/ppma-backup" in seen["first"]
    assert seen["clicked"] == [{"href": "blob:zip", "download": "ppma-export-20261017T100000.zip"}]
    assert "Saved ppma-export-20261017T100000.zip (2 KB). It is not encrypted." in seen["after"]
    exports = [c for c in seen["calls"] if c["path"].startswith("/_local/export")]
    assert exports == [
        {"path": "/_local/export?space=me", "bearer": "Bearer owner-token", "setup": "owner-token"}
    ]
    # In a browser there is no shell: the page says what a same-disk backup means, offers no move.
    assert "does not survive that disk" in seen["first"]
    assert "Move to another disk" not in seen["first"]


@needs_node
def test_a_preview_shows_no_backup_and_exports_nothing() -> None:
    seen = _page(
        _fetch(None, status_code=404),
        actions="""
await button("Export as zip").events.click();
for (let i = 0; i < 4; i++) await settle();
seen.after = text();
seen.disabled = button("Export as zip").attrs.disabled === "";
""",
    )
    assert "Preview." in seen["first"]
    assert "Shown when PPMA is connected." in seen["first"]
    assert seen["disabled"]
    assert seen["clicked"] == []
    assert not [c for c in seen["calls"] if c["path"].startswith("/_local/export")]
    assert "nothing to export" in seen["after"]


@needs_node
def test_backups_off_and_a_failed_run_are_said_plainly() -> None:
    off = _page(_fetch(None))
    assert "Automatic backup is off on this PPMA" in off["first"]
    failed = {
        **STATUS_OK,
        "last": {
            "at": "2026-10-17T09:05:00+00:00",
            "outcome": "failed",
            "copy": None,
            "ppma_version": None,
            "error": "No space left on device",
        },
    }
    seen = _page(_fetch(failed))
    assert "Last backup failed" in seen["first"]
    assert "No space left on device" in seen["first"]
    assert "stands." in seen["first"]


@needs_node
def test_the_desktop_app_warns_of_a_same_disk_backup_and_moves_it() -> None:
    seen = _page(
        _fetch(STATUS_OK),
        shell=_shell(
            {"same_disk": True, "movable": True, "reason": None},
            {"ok": True, "backup_dir": "/Volumes/Backup/ppma-backup", "same_disk": False},
        ),
        actions="""
await button("Move to another disk…").events.click();
for (let i = 0; i < 6; i++) await settle();
seen.after = text();
""",
    )
    assert "Same disk." in seen["first"]
    assert "If that disk fails or is lost, the backup goes with it." in seen["first"]
    assert seen["shellCalls"][0] == ["disk", "/home/me/.local/share/ppma-backup"]
    assert ["move"] in seen["shellCalls"]
    assert "now backs up to /Volumes/Backup/ppma-backup" in seen["after"]
    # After the move the page reads the status again from the restarted PPMA.
    assert len([c for c in seen["calls"] if c["path"].startswith("/_local/status")]) == 2


@needs_node
def test_the_page_says_why_the_desktop_app_cannot_move_the_backup() -> None:
    reason = "PPMA_BACKUP_DIR is set, and it decides where the backup goes."
    seen = _page(
        _fetch(STATUS_OK),
        shell=_shell({"same_disk": True, "movable": False, "reason": reason}, None),
    )
    assert "Same disk." in seen["first"]
    assert reason in seen["first"]
    assert "Move to another disk" not in seen["first"]
    # On another disk the reason is shown too (F3).
    other = _page(
        _fetch(STATUS_OK),
        shell=_shell({"same_disk": False, "movable": False, "reason": reason}, None),
    )
    assert "On another disk than PPMA's data" in other["first"]
    assert reason in other["first"]
    # Unknown disk (an attached PPMA): the hint does not offer a move the app can't make.
    attached = "This PPMA wasn't started by the desktop app."
    unknown = _page(
        _fetch(STATUS_OK),
        shell=_shell({"same_disk": None, "movable": False, "reason": attached}, None),
    )
    assert attached in unknown["first"]
    assert "the desktop app can move it" not in unknown["first"]
    assert "--backup-dir" in unknown["first"]


# ------------------------------------------------------------------ the desktop shell


def _desktop(call: str, *, tmp: Path) -> Any:
    module = json.dumps(str(DESKTOP / "backup.js"))
    script = f"""
const b = require({module});
const fs = require("node:fs");
const path = require("node:path");
const tmp = {json.dumps(str(tmp))};
(async () => {{ {call} }})().then((out) => console.log(JSON.stringify(out ?? null)));
"""
    result = subprocess.run(
        ["node", "--input-type=commonjs"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@needs_node
def test_the_backup_goes_into_a_folder_inside_the_one_picked(tmp_path: Path) -> None:
    picked = tmp_path / "Volume"
    assert _desktop(f"return b.backupFolder({json.dumps(str(picked))});", tmp=tmp_path) == str(
        picked / "ppma-backup"
    )


@needs_node
def test_a_move_is_refused_into_the_data_dir_or_under_an_env_override(tmp_path: Path) -> None:
    data = tmp_path / "ppma"
    data.mkdir()
    inside = _desktop(
        f"return b.checkMove({json.dumps(str(data / 'x'))}, {json.dumps(str(data))}, {{}});",
        tmp=tmp_path,
    )
    assert inside["ok"] is False
    assert "inside PPMA's data" in inside["reason"]
    env = _desktop(
        f"return b.checkMove(path.join(tmp, 'b'), {json.dumps(str(data))},"
        " { PPMA_BACKUP_DIR: '/x' });",
        tmp=tmp_path,
    )
    assert env["ok"] is False
    assert "PPMA_BACKUP_DIR" in env["reason"]
    target = tmp_path / "disk" / "ppma-backup"
    fine = _desktop(
        f"return b.checkMove({json.dumps(str(target))}, {json.dumps(str(data))}, {{}});",
        tmp=tmp_path,
    )
    assert fine == {"ok": True}
    # Checking creates nothing: a move that fails later leaves no folder behind (F6).
    assert not target.exists()
    (tmp_path / "file").write_text("x")
    blocked = _desktop(
        f"return b.checkMove(path.join(tmp, 'file'), {json.dumps(str(data))}, {{}});",
        tmp=tmp_path,
    )
    assert blocked["ok"] is False
    assert "is not a folder" in blocked["reason"]
    # A file where one of the target's folders should be is refused too.
    under = _desktop(
        "return b.checkMove(path.join(tmp, 'file', 'ppma-backup'),"
        f" {json.dumps(str(data))}, {{}});",
        tmp=tmp_path,
    )
    assert under["ok"] is False
    assert "is not a folder" in under["reason"]


@needs_node
def test_desktop_json_keeps_its_keys_and_its_auth(tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.mkdir()
    (config / "desktop.json").write_text(json.dumps({"port": 8765, "auth": "strict"}))
    written = _desktop(
        f"return b.writeBackupDir({json.dumps(str(config))}, '/Volumes/B/ppma-backup',"
        " { auth: 'dev' });",
        tmp=tmp_path,
    )
    assert written == {"port": 8765, "auth": "strict", "backup_dir": "/Volumes/B/ppma-backup"}
    assert json.loads((config / "desktop.json").read_text()) == written
    assert (config / "desktop.json").stat().st_mode & 0o777 == 0o600
    removed = _desktop(f"return b.writeBackupDir({json.dumps(str(config))}, null);", tmp=tmp_path)
    assert removed == {"port": 8765, "auth": "strict"}

    # No desktop.json yet: the sidecar's auth is written too, so the file never reads as an old
    # install's dev auth (sidecar.authMode).
    fresh = tmp_path / "fresh"
    created = _desktop(
        f"return b.writeBackupDir({json.dumps(str(fresh))}, '/B', {{ auth: 'strict' }});",
        tmp=tmp_path,
    )
    assert created == {"backup_dir": "/B", "auth": "strict"}
    sidecar = json.dumps(str(DESKTOP / "sidecar.js"))
    auth = _desktop(
        f"return require({sidecar}).authMode({json.dumps(created)}, {{}});", tmp=tmp_path
    )
    assert auth == "strict"

    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "desktop.json").write_text("{not json")
    error = _desktop(
        f"try {{ b.writeBackupDir({json.dumps(str(broken))}, '/B'); return null; }}"
        " catch (e) { return e.message; }",
        tmp=tmp_path,
    )
    assert "left as it is" in error
    assert (broken / "desktop.json").read_text() == "{not json"

    # Valid JSON that is not an object is refused the same way, not with a raw TypeError (F4).
    (broken / "desktop.json").write_text("null")
    error = _desktop(
        f"try {{ b.writeBackupDir({json.dumps(str(broken))}, '/B'); return null; }}"
        " catch (e) { return e.message; }",
        tmp=tmp_path,
    )
    assert "is not a JSON object; it was left as it is" in error
    assert (broken / "desktop.json").read_text() == "null"


@needs_node
def test_same_disk_compares_the_nearest_existing_directories(tmp_path: Path) -> None:
    # A backup folder PPMA has not made yet is on its parent's disk.
    same = _desktop("return b.sameDisk(path.join(tmp, 'yet'), tmp);", tmp=tmp_path)
    assert same is True
    # Parent missing too (an ejected volume's mount point): unknown, not a guess (F2).
    unknown = _desktop(
        "return b.sameDisk(path.join(tmp, 'gone', 'ppma-backup'), tmp);", tmp=tmp_path
    )
    assert unknown is None
    stub = (
        "const stat = (p) => ({ dev: p === tmp ? 2 : 1 });"
        " return [b.sameDisk(tmp, '/', stat), b.sameDisk('/a', '/b', stat),"
        " b.sameDisk('/a', '/b', () => { throw new Error('EACCES'); })];"
    )
    assert _desktop(stub, tmp=tmp_path) == [False, True, None]


@needs_node
def test_an_ejected_volume_that_is_itself_the_backup_dir_is_unknown(tmp_path: Path) -> None:
    # PPMA_BACKUP_DIR=/Volumes/Backup with the volume ejected: /Volumes (the boot disk) exists,
    # /Volumes/Backup does not, so its disk is unknown rather than the boot disk's.
    stub = (
        "const present = new Set(['/', '/Volumes', '/Volumes/Disk', '/mnt', '/run', '/run/media',"
        " '/run/media/me', '/media', '/media/me', '/home', '/home/me']);"
        " const exists = (p) => present.has(p);"
        " const stat = (p) => ({ dev: p.startsWith('/Volumes/Disk') ? 2 : 1 });"
        " const same = (a) => b.sameDisk(a, '/home/me', stat, exists);"
        " return [same('/Volumes/Backup'), same('/mnt/usb'), same('/run/media/me/USB'),"
        " same('/media/me/USB'), same('/media/USB'), same('/Volumes/Disk/ppma-backup'),"
        " same('/home/me/ppma-backup')];"
    )
    # Unknown for each missing mount point; a folder PPMA has not made yet on a mounted volume, or
    # in the home folder, still takes its parent's disk.
    assert _desktop(stub, tmp=tmp_path) == [None, None, None, None, None, False, True]


_MOVE = """
const writes = [];
const removed = [];
const restarts = __RESTARTS__;
const failWrite = __FAIL_WRITE__;
let call = 0;
const result = await b.applyMove({
  dir: "/new/ppma-backup",
  previous: "/old/ppma-backup",
  write: (value) => {
    if (failWrite && writes.length === 1) throw new Error("desktop.json unreadable");
    writes.push(value);
  },
  restart: async () => {
    const step = restarts[call++];
    if (step === "throw") throw new Error("spawn EACCES");
    return step;
  },
  removeEmpty: (folder) => removed.push(folder),
});
return { result, writes, removed };
"""


def _move(restarts: str, tmp_path: Path, *, fail_write: bool = False) -> Any:
    script = _MOVE.replace("__RESTARTS__", restarts)
    return _desktop(script.replace("__FAIL_WRITE__", json.dumps(fail_write)), tmp=tmp_path)


@needs_node
def test_a_move_that_starts_keeps_the_new_folder(tmp_path: Path) -> None:
    seen = _move("[{ ok: true }]", tmp_path)
    assert seen == {"result": {"ok": True}, "writes": ["/new/ppma-backup"], "removed": []}


@needs_node
def test_a_failed_or_throwing_restart_puts_the_old_folder_back(tmp_path: Path) -> None:
    failed = _move('[{ ok: false, reason: "no answer" }, { ok: true }]', tmp_path)
    assert failed["writes"] == ["/new/ppma-backup", "/old/ppma-backup"]
    assert failed["removed"] == ["/new/ppma-backup"]
    assert failed["result"]["ok"] is False
    assert "no answer" in failed["result"]["reason"]
    assert "back on the old one" in failed["result"]["reason"]

    # A restart that throws is a failed start, so the move is still reverted (F5).
    thrown = _move('["throw", { ok: true }]', tmp_path)
    assert thrown["writes"] == ["/new/ppma-backup", "/old/ppma-backup"]
    assert thrown["result"]["ok"] is False
    assert "spawn EACCES" in thrown["result"]["reason"]

    # The old folder could not be written back: PPMA comes back on the new one, which is kept.
    stuck = _move('[{ ok: false, reason: "no answer" }, { ok: true }]', tmp_path, fail_write=True)
    assert stuck["writes"] == ["/new/ppma-backup"]
    assert stuck["removed"] == []
    assert "putting the old one back failed too" in stuck["result"]["reason"]

    both = _move('["throw", "throw"]', tmp_path)
    assert both["writes"] == ["/new/ppma-backup", "/old/ppma-backup"]
    assert "It didn't restart either" in both["result"]["reason"]


# ------------------------------------------------------------------ the routes it reads


@pytest.mark.anyio
async def test_the_default_path_serves_the_status_and_zip_the_page_reads(tmp_path: Path) -> None:
    async with v0.v0_backend(tmp_path, FakeAgent(clock=v0.utcnow)) as app:
        status = await helpers.request(app, "GET", "/_local/status?space=me", headers=helpers.AUTH)
        assert status.status == 200, status.body
        assert "backup" in status.json()
        export = await helpers.request(app, "GET", "/_local/export?space=me", headers=helpers.AUTH)
        assert export.status == 200
        assert 'filename="ppma-export-' in (export.header("Content-Disposition") or "")
        with zipfile.ZipFile(io.BytesIO(export.body)) as archive:
            assert "manifest.json" in archive.namelist()
