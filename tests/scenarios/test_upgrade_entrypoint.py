"""Offline rehearsals of the weekly candidate-upgrade and rollback drill (#2049).

A stateful stub stands in for the installed ``ppma``: its installer records the hand-over the way
the real one does (preserving app-written settings), and the stub itself serves the ``/_local``
reads, keeps per-space state in its data directory, writes a checkpoint backup copy on every
mutation, and answers ``restore``/``schema``. Sabotage markers in the candidate's source tree
model a candidate that loses state on migration or leaves a corrupt, incompatible or foreign
checkpoint behind, so every refusal path is rehearsed end to end without a real install. No
model, no GitHub and no connection off loopback.
"""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import ci_upgrade
from scripts.ci_upgrade import Server, UpgradeError
from tests.scenarios import case_checks, install_entrypoint, runner
from tests.scenarios.schema import Case, _read_yaml

REPO = Path(__file__).resolve().parents[2]
UPGRADE_YAML = Path(__file__).parent / "install-clean/cases/linux-upgrade/case.yaml"
ROLLBACK_YAML = Path(__file__).parent / "install-clean/cases/linux-rollback/case.yaml"
TAG = "ppma-v0.4.0"
SHA = "d" * 40
STABLE_VERSION = "0.4.0"
CANDIDATE_VERSION = "0.5.0.dev1"

LINUX_ONLY = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the worker runs the Linux-only case for real"
)

# The stand-in for an installed ppma. It is written into the stub release trees verbatim.
STUB = """#!/usr/bin/env python3
import hashlib
import io
import json
import os
import sys
import time
import zipfile
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

SCHEMA = 2
MARKERS = (
    "lose-state", "lose-credentials", "lose-money", "lose-work",
    "corrupt-checkpoint", "incompatible-checkpoint", "foreign-checkpoint",
    "break-ledger", "break-export",
)
MONEY = {
    "balances": [[60, 20, 10, 10], [60, 20, 10, 10]],
    "statuses": {
        "sent-unknown": "unknown", "crash-pending": "pending",
        "verified-cost": "settled", "never-sent": "unsent",
    },
}


def config_dir():
    return os.path.join(os.environ["HOME"], ".config", "ppma")


def state_path(data):
    return os.path.join(data, "state.json")


def load_state(data):
    try:
        with open(state_path(data), encoding="utf-8") as handle:
            state = json.load(handle)
        if isinstance(state, dict) and isinstance(state.get("spaces"), dict):
            return state
    except (OSError, ValueError):
        pass
    return {"spaces": {}}


def save_state(data, state):
    os.makedirs(data, exist_ok=True)
    temporary = state_path(data) + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(state, handle, sort_keys=True)
    os.replace(temporary, state_path(data))
    return json.dumps(state, sort_keys=True).encode()


def installed_version():
    try:
        with open(os.path.join(config_dir(), "desktop.json"), encoding="utf-8") as handle:
            record = json.load(handle)
        return str(record.get("install", {}).get("version"))
    except (OSError, ValueError):
        return "unknown"


def sync_backup(backup, state_bytes):
    os.makedirs(backup, exist_ok=True)
    name = "copy-%d-%d" % (time.time(), len(os.listdir(backup)))
    copy = os.path.join(backup, name)
    os.makedirs(copy)
    with open(os.path.join(copy, "ppma.sqlite"), "wb") as handle:
        handle.write(state_bytes)
    digest = hashlib.sha256(state_bytes).hexdigest()
    manifest = {
        "format": 1,
        "ppma_version": installed_version(),
        "schema": SCHEMA,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "spaces": sorted(json.loads(state_bytes).get("spaces", {})),
        "fingerprint": digest[:16],
        "database": {"path": "ppma.sqlite", "sha256": digest},
        "files": {},
    }
    with open(os.path.join(copy, "manifest.json"), "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, indent=1, sort_keys=True)
    record_path = os.path.join(backup, "state.json")
    previous = None
    try:
        with open(record_path, encoding="utf-8") as handle:
            previous = json.load(handle).get("current")
    except (OSError, ValueError):
        pass
    record = {
        "current": name,
        "previous": (
            {"copy": previous, "ppma_version": installed_version()} if previous else None
        ),
        "last": {
            "at": manifest["created_at"],
            "outcome": "ok",
            "copy": name,
            "ppma_version": installed_version(),
        },
    }
    with open(record_path, "w", encoding="utf-8") as handle:
        json.dump(record, handle, indent=1, sort_keys=True)


def has_marker(name):
    return os.path.exists(os.path.join(config_dir(), name))


def apply_markers(backup):
    if not any(has_marker(name) for name in MARKERS) or not os.path.isdir(backup):
        return
    for name in sorted(os.listdir(backup)):
        copy = os.path.join(backup, name)
        database = os.path.join(copy, "ppma.sqlite")
        manifest_path = os.path.join(copy, "manifest.json")
        if not os.path.isfile(database) or not os.path.isfile(manifest_path):
            continue
        if has_marker("corrupt-checkpoint"):
            with open(database, "ab") as handle:
                handle.write(b"junk")
        with open(manifest_path, encoding="utf-8") as handle:
            manifest = json.load(handle)
        if has_marker("incompatible-checkpoint"):
            manifest["schema"] = 999
        if has_marker("foreign-checkpoint"):
            manifest["ppma_version"] = "9.9.9"
        with open(manifest_path, "w", encoding="utf-8") as handle:
            json.dump(manifest, handle, indent=1, sort_keys=True)


def record_install(channel, ref, version):
    os.makedirs(config_dir(), exist_ok=True)
    path = os.path.join(config_dir(), "desktop.json")
    try:
        with open(path, encoding="utf-8") as handle:
            record = json.load(handle)
        if not isinstance(record, dict):
            record = {}
    except (OSError, ValueError):
        record = {}
    record["ppma"] = os.path.join(os.environ["HOME"], ".local", "bin", "ppma")
    record["install"] = {"channel": channel, "ref": ref, "version": version}
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(record, handle, indent=2, sort_keys=True)


def restore(copy, data):
    try:
        with open(os.path.join(copy, "manifest.json"), encoding="utf-8") as handle:
            manifest = json.load(handle)
    except (OSError, ValueError) as exc:
        print("%s has no readable manifest.json: %s" % (copy, exc), file=sys.stderr)
        return 1
    if int(manifest.get("format", 0)) > 1:
        print("backup format is newer than this ppma reads", file=sys.stderr)
        return 1
    if int(manifest.get("schema", 0)) > SCHEMA:
        print("storage schema is newer than this ppma reads", file=sys.stderr)
        return 1
    database = os.path.join(copy, "ppma.sqlite")
    try:
        with open(database, "rb") as handle:
            payload = handle.read()
    except OSError as exc:
        print("%s has no database: %s" % (copy, exc), file=sys.stderr)
        return 1
    if hashlib.sha256(payload).hexdigest() != manifest.get("database", {}).get("sha256"):
        print("the database does not match its manifest", file=sys.stderr)
        return 1
    os.makedirs(data, exist_ok=True)
    with open(state_path(data), "wb") as handle:
        handle.write(payload)
    return 0


def serve(data, backup, port):
    state = {"spaces": {}} if has_marker("lose-state") else load_state(data)
    if has_marker("lose-credentials"):
        state["credentials"] = 0
    if has_marker("lose-money"):
        state["money"] = {}
    if has_marker("lose-work"):
        for room in state["spaces"].values():
            room.pop("command", None)
            room.pop("pending", None)
            room.pop("pending_import", None)
    state_bytes = save_state(data, state)
    sync_backup(backup, state_bytes)
    apply_markers(backup)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, payload):
            body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            nonlocal state_bytes
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            space = query.get("space", ["me"])[0]
            if parsed.path == "/_local/money":
                if query.get("seed") == ["1"]:
                    state["money"] = MONEY
                    state_bytes = save_state(data, state)
                    sync_backup(backup, state_bytes)
                self._send(200, state.get("money", {}))
            elif parsed.path == "/_local/status":
                # The real server takes its interval backup independently of mutations; a status
                # poll is the stub's timer tick, including after a post-settle checkpoint cutoff.
                sync_backup(backup, save_state(data, state))
                apply_markers(backup)
                try:
                    with open(os.path.join(backup, "state.json"), encoding="utf-8") as handle:
                        last = json.load(handle).get("last")
                except (OSError, ValueError):
                    last = None
                self._send(200, {
                    "state": "idle",
                    "inference": {"cap": {"max_calls": 0, "sent": 0, "refused": 0}},
                    "failed_dispatches": [],
                    "backup": {"last": last},
                })
            elif parsed.path == "/_local/ledger":
                if has_marker("break-ledger"):
                    self._send(500, {})
                    return
                events = state["spaces"].get(space, {}).get("events", [])
                self._send(200, {
                    "entries": [{"kind": "event", "id": e.get("id")} for e in events],
                    "head": len(events),
                })
            elif parsed.path == "/_local/feed":
                self._send(200, {"items": []})
            elif parsed.path.startswith("/_local/export"):
                if has_marker("break-export"):
                    self._send(500, {})
                    return
                buffer = io.BytesIO()
                with zipfile.ZipFile(buffer, "w") as archive:
                    room = state["spaces"].get(space, {})
                    archive.writestr("manifest.json", json.dumps(
                        {"counts": {"files": room.get("imports", 0)},
                         "left_out": {"credentials": state.get("credentials", 0)
                                      if space == "_ppma" else 0}}))
                    archive.writestr("ledger/events.jsonl", "".join(
                        json.dumps({"message": event}) + "\\n"
                        for event in room.get("events", [])))
                    commands = ([{"key": "commands/command-1",
                                  "value": {"command_id": "command-1"}, "outcomes": []}]
                                if room.get("command") else [])
                    work = ([{"key": "imports/" + room["pending_import"],
                              "value": {"status": "open"}}] if room.get("pending_import") else [])
                    archive.writestr("commands.jsonl", "".join(
                        json.dumps(row) + "\\n" for row in commands))
                    archive.writestr("state/other.jsonl", "".join(
                        json.dumps(row) + "\\n" for row in work))
                self._send(200, buffer.getvalue())
            else:
                self._send(404, {})

        def do_PUT(self):
            if urlparse(self.path).path == "/v0/apps/upgradecheck/manifest":
                self._send(200, {})
            else:
                self._send(404, {})

        def do_POST(self):
            nonlocal state, state_bytes
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            space = query.get("space", ["me"])[0]
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length) if length else b""
            parts = parsed.path.split("/")
            if len(parts) >= 4 and parts[1] == "v0" and parts[2] == "spaces":
                space = parts[3]
            if parsed.path == "/v0/apps/upgradecheck/token":
                state["credentials"] = state.get("credentials", 0) + 1
                state_bytes = save_state(data, state)
                sync_backup(backup, state_bytes)
                self._send(200, {"app": "upgradecheck", "token": "stub-only"})
            elif parsed.path.startswith("/v0/spaces/") and parsed.path.endswith("/messages"):
                room = state["spaces"].setdefault(space, {"events": [], "imports": 0})
                for message in json.loads(body or b'{"messages": []}').get("messages", []):
                    room["events"].append(message)
                    if message.get("type") == "import.started":
                        room["pending_import"] = message["payload"]["import_id"]
                state_bytes = save_state(data, state)
                sync_backup(backup, state_bytes)
                self._send(202, {})
            elif parsed.path == "/_local/imports":
                room = state["spaces"].setdefault(space, {"events": [], "imports": 0})
                room["imports"] = room.get("imports", 0) + 1
                state_bytes = save_state(data, state)
                sync_backup(backup, state_bytes)
                self._send(202, {})
            elif parsed.path == "/_local/settle":
                # Settling is the quiesce point: a fresh copy records it, so a checkpoint can
                # be requested for everything committed before the settle.
                state_bytes = save_state(data, state)
                sync_backup(backup, state_bytes)
                self._send(200, {})
            else:
                self._send(404, {})

    HTTPServer(("127.0.0.1", port), Handler).serve_forever()


def main():
    args = sys.argv[1:]
    if args[:1] == ["record-install"]:
        return record_install(
            args[args.index("--channel") + 1],
            args[args.index("--ref") + 1],
            args[args.index("--version") + 1],
        )
    if args[:1] == ["restore"]:
        return restore(args[1], args[args.index("--data-dir") + 1])
    if args[:1] == ["schema"]:
        print(SCHEMA)
        return 0
    if args[:1] == ["serve"]:
        serve(
            args[args.index("--data-dir") + 1],
            args[args.index("--backup-dir") + 1],
            int(args[args.index("--port") + 1]),
        )
        return 0
    print("stub ppma: unknown command", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
"""

INSTALL = """#!/bin/sh
set -eu
env > "{dump}"
[ ! -f "$PPMA_HANDOVER_SRC/stub-markers/slow-install" ] || sleep 30
mkdir -p "$HOME/.config/ppma" "$HOME/.local/bin"
for mark in lose-state lose-credentials lose-money lose-work \\
  corrupt-checkpoint incompatible-checkpoint foreign-checkpoint \\
  break-ledger break-export; do
  [ ! -f "$PPMA_HANDOVER_SRC/stub-markers/$mark" ] || touch "$HOME/.config/ppma/$mark"
done
cp "$PPMA_HANDOVER_SRC/ppma-stub" "$HOME/.local/bin/ppma"
chmod +x "$HOME/.local/bin/ppma"
"$HOME/.local/bin/ppma" record-install --channel "$PPMA_HANDOVER_CHANNEL" \\
  --ref "$PPMA_HANDOVER_REF" --version "$(cat "$PPMA_HANDOVER_SRC/stub-version")"
"""


def _write_tree(root: Path, version: str, markers: tuple[str, ...] = ()) -> Path:
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    (root / "scripts" / "install.sh").write_text(INSTALL.format(dump=root / "install-env.txt"))
    (root / "ppma-stub").write_text(STUB)
    (root / "stub-version").write_text(version)
    for mark in markers:
        (root / "stub-markers").mkdir(exist_ok=True)
        (root / "stub-markers" / mark).write_text("")
    return root


def _release(tmp_path: Path, version: str = STABLE_VERSION) -> Path:
    release = tmp_path / "release"
    _write_tree(release / "src", version)
    (release / "release.json").write_text(json.dumps({"channel": "stable", "ref": TAG, "sha": SHA}))
    (release / "electron").mkdir(parents=True)
    return release


def _candidate(
    tmp_path: Path, version: str = CANDIDATE_VERSION, markers: tuple[str, ...] = ()
) -> Path:
    return _write_tree(tmp_path / "candidate", version, markers)


@pytest.fixture
def loopback_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any connection off loopback fails the test; proxy env vars never reroute loopback."""
    connect = socket.socket.connect

    def guarded(self: socket.socket, address: Any) -> Any:
        if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError(f"the drill tried to reach {address!r}")
        return connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", guarded)
    monkeypatch.setattr(install_entrypoint, "ON_LINUX", True)
    for var in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(var, raising=False)


def _context(tmp_path: Path) -> dict[str, Any]:
    return {
        "platform": "linux",
        "agent": "openai",
        "model": "pinned-model",
        "backend": "openai-compat",
        "artifact_dir": str(tmp_path / "evidence"),
    }


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case_yaml: Path,
    *,
    release: Path | None,
    candidate: Path,
) -> dict[str, Any]:
    if release is None:
        monkeypatch.delenv(install_entrypoint.RELEASE_ENV, raising=False)
    else:
        monkeypatch.setenv(install_entrypoint.RELEASE_ENV, str(release))
    monkeypatch.setenv(install_entrypoint.CANDIDATE_ENV, SHA)
    expected = candidate / "stub-version"
    monkeypatch.setenv(
        install_entrypoint.CANDIDATE_VERSION_ENV,
        expected.read_text() if expected.is_file() else CANDIDATE_VERSION,
    )
    monkeypatch.setattr(install_entrypoint, "CANDIDATE_ROOT", candidate)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-live-row-key")
    case = Case.model_validate(_read_yaml(case_yaml)).model_dump(mode="json")
    return install_entrypoint.run_upgrade_case(case, _context(tmp_path))


def test_the_candidate_version_comes_from_the_trusted_lane_for_a_tarball(tmp_path: Path) -> None:
    home = tmp_path / "home"
    ppma = home / ".local" / "bin" / "ppma"
    ppma.parent.mkdir(parents=True)
    ppma.write_text("")
    ppma.chmod(0o755)
    config = home / ".config" / "ppma" / "desktop.json"
    config.parent.mkdir(parents=True)
    config.write_text(
        json.dumps(
            {
                "ppma": str(ppma),
                "install": {"channel": "nightly", "ref": SHA, "version": "0.1.0+unknown"},
            }
        )
    )
    assert install_entrypoint._installed_candidate(
        home, SHA, STABLE_VERSION, CANDIDATE_VERSION
    ) == (ppma, CANDIDATE_VERSION)


def test_the_schema_probe_reads_a_uv_tool_launchers_interpreter(tmp_path: Path) -> None:
    ppma = tmp_path / "bin" / "ppma"
    ppma.parent.mkdir()
    ppma.write_text(f"#!{sys.executable}\nraise SystemExit(2)\n")
    ppma.chmod(0o755)
    assert install_entrypoint._schema_of(ppma, {"PYTHONPATH": str(REPO / "src")}) == 2


def test_install_windows_and_probes_share_the_attempt_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(time, "monotonic", lambda: 100.0)
    monkeypatch.setattr(install_entrypoint, "START_RESERVE_S", 90.0)
    monkeypatch.setattr(install_entrypoint, "INSTALL_FLOOR_S", 20.0)
    assert install_entrypoint._drill_install_window(1000.0, 3) == 270.0
    assert install_entrypoint._drill_install_window(1000.0, 2) == 405.0
    assert install_entrypoint._drill_install_window(1000.0, 1) == 810.0
    assert install_entrypoint._within(105.0, 300.0) == 5.0
    assert install_entrypoint._within(100.0, 300.0) == 1.0

    server = Server(
        tmp_path / "ppma", tmp_path / "data", tmp_path / "backup", tmp_path, tmp_path / "log"
    )
    timeouts: list[float] = []

    def answers(
        method: str,
        path: str,
        body: bytes | None = None,
        ctype: str = "application/json",
        *,
        timeout: float,
    ) -> tuple[int, bytes]:
        timeouts.append(timeout)
        return 200, b"{}"

    monkeypatch.setattr(server, "call", answers)
    assert server.money(until=105.0) == {}
    assert timeouts == [5.0]


@pytest.mark.usefixtures("loopback_only")
@pytest.mark.parametrize(
    ("case_yaml", "failed_read"),
    [(UPGRADE_YAML, 1), (ROLLBACK_YAML, 2)],
)
def test_a_failed_required_evidence_read_never_qualifies(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case_yaml: Path,
    failed_read: int,
) -> None:
    """A missing §7.3 read cannot become a green upgrade or rollback (#2049 F1)."""
    original = install_entrypoint._evidence
    reads = 0

    def fail_one(server: Any, until: float) -> dict[str, Any]:
        nonlocal reads
        reads += 1
        if reads == failed_read:
            raise UpgradeError("injected required evidence failure")
        return original(server, until)

    monkeypatch.setattr(install_entrypoint, "_evidence", fail_one)
    result = _run(
        tmp_path,
        monkeypatch,
        case_yaml,
        release=_release(tmp_path),
        candidate=_candidate(tmp_path),
    )
    assert reads >= failed_read
    assert result["hard_invariants"] is False
    assert "injected required evidence failure" in (tmp_path / "evidence" / "log.txt").read_text()
    if case_yaml == ROLLBACK_YAML:
        assert not (tmp_path / "evidence" / "rollback.json").exists()
        for name in ("status.json", "ledger.json", "feed.json"):
            assert not (tmp_path / "evidence" / name).exists(), (
                "candidate evidence leaked into rollback"
            )


@pytest.mark.usefixtures("loopback_only")
def test_a_failed_restore_writes_no_rollback_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = subprocess.run

    def fail_restore(command: list[str], **kwargs: Any) -> Any:
        if len(command) > 1 and command[1] == "restore":
            return SimpleNamespace(returncode=1, stdout="", stderr="restore failed")
        return run(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", fail_restore)
    receipt = _run(
        tmp_path,
        monkeypatch,
        ROLLBACK_YAML,
        release=_release(tmp_path),
        candidate=_candidate(tmp_path),
    )
    assert receipt["steps"][3:] == [False, False]
    assert not (tmp_path / "evidence" / "rollback.json").exists()
    assert (
        "the rollback restore failed: restore failed"
        in (tmp_path / "evidence" / "log.txt").read_text()
    )


@pytest.mark.usefixtures("loopback_only")
def test_an_unproven_candidate_writes_no_rollback_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(
        tmp_path,
        monkeypatch,
        ROLLBACK_YAML,
        release=_release(tmp_path),
        candidate=_candidate(tmp_path, version=STABLE_VERSION),
    )
    assert not (tmp_path / "evidence" / "rollback.json").exists()


@pytest.mark.usefixtures("loopback_only")
def test_a_restore_timeout_is_a_failed_attempt_with_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = subprocess.run

    def timeout_restore(command: list[str], **kwargs: Any) -> Any:
        if len(command) > 1 and command[1] == "restore":
            raise subprocess.TimeoutExpired(command, 300)
        return run(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", timeout_restore)
    receipt = _run(
        tmp_path,
        monkeypatch,
        ROLLBACK_YAML,
        release=_release(tmp_path),
        candidate=_candidate(tmp_path),
    )
    assert receipt["steps"][3:] == [False, False]
    assert not (tmp_path / "evidence" / "rollback.json").exists()
    assert "the rollback restore failed:" in (tmp_path / "evidence" / "log.txt").read_text()


@pytest.mark.usefixtures("loopback_only")
def test_the_upgrade_drill_passes_on_the_stub_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    receipt = _run(
        tmp_path,
        monkeypatch,
        UPGRADE_YAML,
        release=_release(tmp_path),
        candidate=_candidate(tmp_path),
    )
    assert receipt == {
        "steps": [True, True, True, True],
        "predicates": [True, True, True, True],
        "hard_invariants": True,
        "calls_used": 0,
    }
    evidence = tmp_path / "evidence"
    for name in ("ledger.json", "feed.json", "status.json", "log.txt"):
        assert (evidence / name).is_file(), name
    assert not (evidence / "rollback.json").exists(), "the upgrade case never rolls back"
    log = (evidence / "log.txt").read_text()
    assert log.splitlines()[-1] == "unsettled: 0"
    verdicts = case_checks.assess(evidence)
    assert verdicts.decided["settles"] is True
    assert verdicts.decided["no_errors"] is True
    # The candidate went through its own installer with the hand-over, runner secrets withheld.
    seen = dict(
        line.split("=", 1)
        for line in (tmp_path / "candidate" / "install-env.txt").read_text().splitlines()
        if "=" in line
    )
    assert seen["PPMA_HANDOVER_CHANNEL"] == "nightly"
    assert seen["PPMA_HANDOVER_REF"] == SHA
    assert seen["PPMA_HANDED_OVER"] == "1"
    assert "OPENAI_API_KEY" not in seen


@pytest.mark.usefixtures("loopback_only")
def test_the_rollback_drill_passes_and_writes_the_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    receipt = _run(
        tmp_path,
        monkeypatch,
        ROLLBACK_YAML,
        release=_release(tmp_path),
        candidate=_candidate(tmp_path),
    )
    assert receipt == {
        "steps": [True, True, True, True, True],
        "predicates": [True, True, True, True, True],
        "hard_invariants": True,
        "calls_used": 0,
    }
    evidence = tmp_path / "evidence"
    log = (evidence / "log.txt").read_text()
    assert log.splitlines()[-1] == "unsettled: 0"
    written = json.loads((evidence / "rollback.json").read_text())
    assert written["rollback_version"] == STABLE_VERSION
    assert written["stable"] == {"version": STABLE_VERSION, "ref": TAG, "sha": SHA}
    assert written["candidate"] == {"version": CANDIDATE_VERSION, "channel": "nightly", "ref": SHA}
    assert written["recovery_point"]
    assert written["checkpoint"].startswith("copy-")
    assert len(written["database_sha256"]) == 64
    assert written["supported_rows"] == [
        {
            "platform": "linux",
            "backend": "openai-compat",
            "agent": "openai",
            "model": "pinned-model",
        }
    ]
    assert written["not_promised"] == ["post-backup data changes", "untested platforms"]
    assert "rollback" not in written, "temporary rollback paths are not durable receipt evidence"
    assert any("ppma restore" in step for step in written["recovery_instructions"])
    assert case_checks.assess(evidence).decided["settles"] is True
    stable_seen = dict(
        line.split("=", 1)
        for line in (tmp_path / "release" / "src" / "install-env.txt").read_text().splitlines()
        if "=" in line
    )
    candidate_seen = dict(
        line.split("=", 1)
        for line in (tmp_path / "candidate" / "install-env.txt").read_text().splitlines()
        if "=" in line
    )
    assert stable_seen["UV_CACHE_DIR"] == candidate_seen["UV_CACHE_DIR"]


@pytest.mark.usefixtures("loopback_only")
@pytest.mark.parametrize(
    ("marker", "refusal"),
    [
        ("corrupt-checkpoint", "the checkpoint database does not match its manifest's digest"),
        ("incompatible-checkpoint", "storage schema 999"),
        ("foreign-checkpoint", "the checkpoint was made by PPMA '9.9.9'"),
    ],
)
def test_a_sabotaged_checkpoint_refuses_the_rollback_before_any_restore(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    marker: str,
    refusal: str,
) -> None:
    """Corrupt, incompatible and foreign checkpoints never reach a restore (#2049)."""
    copytree = shutil.copytree

    def sabotage(source: Path, destination: Path, *args: Any, **kwargs: Any) -> Any:
        destination = Path(destination)
        result = copytree(source, destination, *args, **kwargs)
        if destination.name != "stable-checkpoint":
            return result
        if marker == "corrupt-checkpoint":
            with (destination / "ppma.sqlite").open("ab") as handle:
                handle.write(b"junk")
        else:
            path = destination / "manifest.json"
            manifest = json.loads(path.read_text())
            if marker == "incompatible-checkpoint":
                manifest["schema"] = 999
            if marker == "foreign-checkpoint":
                manifest["ppma_version"] = "9.9.9"
            path.write_text(json.dumps(manifest))
        return result

    monkeypatch.setattr(shutil, "copytree", sabotage)
    receipt = _run(
        tmp_path,
        monkeypatch,
        ROLLBACK_YAML,
        release=_release(tmp_path),
        candidate=_candidate(tmp_path),
    )
    assert receipt["steps"][:3] == [True, True, True]
    assert receipt["steps"][3:] == [False, False]
    assert receipt["predicates"][2] is False
    assert receipt["predicates"][4] is False
    log = (tmp_path / "evidence" / "log.txt").read_text()
    assert f"rollback refused: {refusal}" in log
    assert not (tmp_path / "evidence" / "rollback.json").exists(), (
        "a refused rollback has no receipt"
    )


@pytest.mark.usefixtures("loopback_only")
def test_a_candidate_that_does_not_supersede_the_stable_cannot_substitute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Old-stable-only confidence proves nothing: the candidate must be strictly newer (#2049)."""
    receipt = _run(
        tmp_path,
        monkeypatch,
        UPGRADE_YAML,
        release=_release(tmp_path),
        candidate=_candidate(tmp_path, version=STABLE_VERSION),
    )
    assert receipt["steps"] == [True, True, False, False]
    assert receipt["predicates"] == [True, False, False, False]
    log = (tmp_path / "evidence" / "log.txt").read_text()
    assert f"candidate version {STABLE_VERSION} does not supersede stable {STABLE_VERSION}" in log


@pytest.mark.usefixtures("loopback_only")
def test_a_candidate_that_loses_state_on_migration_fails_the_predicate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A partial migration is a failed predicate, never a pass on a port that opened."""
    receipt = _run(
        tmp_path,
        monkeypatch,
        UPGRADE_YAML,
        release=_release(tmp_path),
        candidate=_candidate(tmp_path, markers=("lose-state",)),
    )
    assert receipt["steps"] == [True, True, True, True], "the candidate ran and accepted work"
    assert receipt["predicates"] == [True, False, True, True]
    log = (tmp_path / "evidence" / "log.txt").read_text()
    assert "the candidate lost in me:" in log


@pytest.mark.usefixtures("loopback_only")
@pytest.mark.parametrize(
    ("marker", "problem"),
    [
        ("lose-credentials", "the candidate lost credentials"),
        ("lose-money", "the candidate lost monetary liabilities"),
        ("lose-work", "open work items"),
    ],
)
def test_a_candidate_that_loses_liabilities_fails_preservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, marker: str, problem: str
) -> None:
    receipt = _run(
        tmp_path,
        monkeypatch,
        UPGRADE_YAML,
        release=_release(tmp_path),
        candidate=_candidate(tmp_path, markers=(marker,)),
    )
    assert receipt["predicates"] == [True, False, True, True]
    assert problem in (tmp_path / "evidence" / "log.txt").read_text()


@pytest.mark.usefixtures("loopback_only")
def test_an_evidence_read_failure_cannot_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    receipt = _run(
        tmp_path,
        monkeypatch,
        UPGRADE_YAML,
        release=_release(tmp_path),
        candidate=_candidate(tmp_path, markers=("break-ledger",)),
    )
    assert receipt["predicates"] == [True, True, True, False]
    evidence = tmp_path / "evidence"
    assert not (evidence / "status.json").exists()
    assert not (evidence / "ledger.json").exists()
    assert not (evidence / "feed.json").exists()


def test_an_empty_status_is_not_usable_evidence() -> None:
    assert not install_entrypoint._evidence_ok(
        {"status.json": {}, "ledger.json": {"head": 0}, "feed.json": []}
    )
    assert install_entrypoint._evidence_ok(
        {"status.json": {"state": "idle"}, "ledger.json": {"head": 0}, "feed.json": []}
    )


@pytest.mark.usefixtures("loopback_only")
def test_a_failed_candidate_step_writes_no_rollback_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(install_entrypoint, "_settings_kept", lambda home: False)
    receipt = _run(
        tmp_path,
        monkeypatch,
        ROLLBACK_YAML,
        release=_release(tmp_path),
        candidate=_candidate(tmp_path),
    )
    assert receipt["steps"][2] is False
    assert not (tmp_path / "evidence" / "rollback.json").exists()
    for name in ("status.json", "ledger.json", "feed.json"):
        assert not (tmp_path / "evidence" / name).exists(), (
            "candidate evidence leaked into a skipped rollback"
        )


@pytest.mark.usefixtures("loopback_only")
def test_a_failed_stable_skips_every_later_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    channels: list[str] = []

    def fail_install(
        src: Path,
        ref: str,
        env: dict[str, str],
        log: Path,
        window: float,
        *,
        channel: str = "stable",
    ) -> bool:
        channels.append(channel)
        return False

    monkeypatch.setattr(install_entrypoint, "_install", fail_install)
    receipt = _run(
        tmp_path,
        monkeypatch,
        ROLLBACK_YAML,
        release=_release(tmp_path),
        candidate=_candidate(tmp_path),
    )
    assert channels == ["stable"]
    assert receipt["steps"] == [False] * 5
    assert "install.sh failed" in (tmp_path / "evidence" / "log.txt").read_text()


@pytest.mark.usefixtures("loopback_only")
def test_a_failed_candidate_skips_the_rollback_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install = install_entrypoint._install
    channels: list[str] = []

    def fail_candidate(
        src: Path,
        ref: str,
        env: dict[str, str],
        log: Path,
        window: float,
        *,
        channel: str = "stable",
    ) -> bool:
        channels.append(channel)
        if channel == "nightly":
            return False
        return install(src, ref, env, log, window, channel=channel)

    monkeypatch.setattr(install_entrypoint, "_install", fail_candidate)
    receipt = _run(
        tmp_path,
        monkeypatch,
        ROLLBACK_YAML,
        release=_release(tmp_path),
        candidate=_candidate(tmp_path),
    )
    assert channels == ["stable", "nightly"]
    assert receipt["steps"] == [True, True, False, False, False]
    assert not (tmp_path / "evidence" / "rollback.json").exists()


@pytest.mark.usefixtures("loopback_only")
def test_a_candidate_cleanup_failure_fails_the_drill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stop = Server.stop
    calls = 0

    def fail_candidate_stop(server: Any) -> None:
        nonlocal calls
        calls += 1
        stop(server)
        if calls == 2:
            raise UpgradeError("the candidate did not stop cleanly")

    monkeypatch.setattr(Server, "stop", fail_candidate_stop)
    receipt = _run(
        tmp_path,
        monkeypatch,
        UPGRADE_YAML,
        release=_release(tmp_path),
        candidate=_candidate(tmp_path),
    )
    assert all(receipt["predicates"])
    assert receipt["hard_invariants"] is False
    assert "the candidate did not stop cleanly" in (tmp_path / "evidence" / "log.txt").read_text()


@pytest.mark.usefixtures("loopback_only")
def test_an_export_error_does_not_claim_preservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    receipt = _run(
        tmp_path,
        monkeypatch,
        UPGRADE_YAML,
        release=_release(tmp_path),
        candidate=_candidate(tmp_path, markers=("break-export",)),
    )
    assert receipt["steps"] == [True, True, True, False]
    assert receipt["predicates"] == [True, False, True, False]


@pytest.mark.usefixtures("loopback_only")
def test_an_install_record_problem_fails_the_stable_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed = install_entrypoint._installed

    def mismatch(home: Path, ref: str) -> tuple[Path | None, list[str]]:
        ppma, _ = installed(home, ref)
        return ppma, ["wrong install record"]

    monkeypatch.setattr(install_entrypoint, "_installed", mismatch)
    receipt = _run(
        tmp_path,
        monkeypatch,
        UPGRADE_YAML,
        release=_release(tmp_path),
        candidate=_candidate(tmp_path),
    )
    assert receipt["steps"][0] is False
    assert receipt["predicates"][0] is False


@pytest.mark.usefixtures("loopback_only")
def test_a_settings_merge_failure_is_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(install_entrypoint, "_merge_settings", lambda home: False)
    receipt = _run(
        tmp_path,
        monkeypatch,
        UPGRADE_YAML,
        release=_release(tmp_path),
        candidate=_candidate(tmp_path),
    )
    assert receipt["steps"][1] is False
    assert (
        "the settings marker could not be written"
        in (tmp_path / "evidence" / "log.txt").read_text()
    )


@pytest.mark.usefixtures("loopback_only")
def test_a_money_probe_timeout_is_an_evidenced_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    call = Server.call

    def no_money_route(
        server: Any,
        method: str,
        path: str,
        body: bytes | None = None,
        ctype: str = "application/json",
        *,
        timeout: float = 150.0,
    ) -> tuple[int, bytes]:
        if path.startswith("/_local/money"):
            return 404, b"{}"
        return call(server, method, path, body, ctype, timeout=timeout)

    run = subprocess.run

    def timeout_probe(command: list[str], **kwargs: Any) -> Any:
        if len(command) > 2 and command[1] == "-c" and "monetary_budget" in command[2]:
            raise subprocess.TimeoutExpired(command, 60)
        return run(command, **kwargs)

    monkeypatch.setattr(Server, "call", no_money_route)
    monkeypatch.setattr(subprocess, "run", timeout_probe)
    monkeypatch.setattr(ci_upgrade, "installed_python", lambda ppma: Path(sys.executable))
    receipt = _run(
        tmp_path,
        monkeypatch,
        UPGRADE_YAML,
        release=_release(tmp_path),
        candidate=_candidate(tmp_path),
    )
    assert receipt["steps"][1] is False
    assert receipt["hard_invariants"] is False
    assert "the money probe failed:" in (tmp_path / "evidence" / "log.txt").read_text()


@pytest.mark.usefixtures("loopback_only")
def test_rollback_restores_the_private_checkpoint_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = subprocess.run
    restores: list[str] = []

    def observe(command: list[str], **kwargs: Any) -> Any:
        if len(command) > 1 and command[1] == "restore":
            restores.append(command[2])
        return run(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", observe)
    receipt = _run(
        tmp_path,
        monkeypatch,
        ROLLBACK_YAML,
        release=_release(tmp_path),
        candidate=_candidate(tmp_path),
    )
    assert all(receipt["predicates"])
    assert len(restores) == 1
    assert restores[0].endswith("/stable-checkpoint")


@pytest.mark.usefixtures("loopback_only")
def test_a_missing_candidate_installer_is_a_blocked_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The decline happens before any install: nothing is proven, nothing is spent (#2049)."""
    bare = tmp_path / "bare-candidate"
    bare.mkdir()
    receipt = _run(
        tmp_path,
        monkeypatch,
        UPGRADE_YAML,
        release=_release(tmp_path),
        candidate=bare,
    )
    assert receipt["calls_used"] == 0
    assert receipt["blocked"].startswith("the candidate tree has no scripts/install.sh")
    assert (tmp_path / "evidence" / "blocked.txt").is_file()
    assert not (tmp_path / "evidence" / "status.json").exists()


@pytest.mark.usefixtures("loopback_only")
def test_a_missing_prefetch_is_a_blocked_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    receipt = _run(
        tmp_path,
        monkeypatch,
        UPGRADE_YAML,
        release=None,
        candidate=_candidate(tmp_path),
    )
    assert receipt["calls_used"] == 0
    assert receipt["blocked"].startswith("PPMA_SCENARIO_STABLE_RELEASE")


@pytest.mark.usefixtures("loopback_only")
def test_an_unresolved_candidate_version_is_blocked_before_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(install_entrypoint.RELEASE_ENV, str(_release(tmp_path)))
    monkeypatch.setattr(install_entrypoint, "CANDIDATE_ROOT", _candidate(tmp_path))
    monkeypatch.delenv(install_entrypoint.CANDIDATE_VERSION_ENV, raising=False)
    case = Case.model_validate(_read_yaml(UPGRADE_YAML)).model_dump(mode="json")
    receipt = install_entrypoint.run_upgrade_case(case, _context(tmp_path))
    assert receipt["calls_used"] == 0
    assert receipt["blocked"].startswith("PPMA_SCENARIO_CANDIDATE_VERSION")
    assert (tmp_path / "evidence" / "blocked.txt").is_file()


@pytest.mark.usefixtures("loopback_only")
def test_a_malformed_candidate_sha_is_blocked_before_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(install_entrypoint.RELEASE_ENV, str(_release(tmp_path)))
    monkeypatch.setattr(install_entrypoint, "CANDIDATE_ROOT", _candidate(tmp_path))
    monkeypatch.setenv(install_entrypoint.CANDIDATE_VERSION_ENV, CANDIDATE_VERSION)
    monkeypatch.setenv(install_entrypoint.CANDIDATE_ENV, "not-a-commit")
    case = Case.model_validate(_read_yaml(UPGRADE_YAML)).model_dump(mode="json")
    receipt = install_entrypoint.run_upgrade_case(case, _context(tmp_path))
    assert receipt["calls_used"] == 0
    assert receipt["blocked"].startswith("PPMA_SCENARIO_CANDIDATE_SHA is not a 40-hex commit")


@pytest.mark.usefixtures("loopback_only")
def test_a_slow_candidate_installer_is_stopped_at_the_budgets_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(install_entrypoint, "START_RESERVE_S", 10_000.0)
    monkeypatch.setattr(install_entrypoint, "INSTALL_FLOOR_S", 1.0)
    install = install_entrypoint._install

    def bound_candidate_only(
        src: Path,
        ref: str,
        env: dict[str, str],
        log: Path,
        window: float,
        *,
        channel: str = "stable",
    ) -> bool:
        return install(src, ref, env, log, 30.0 if channel == "stable" else window, channel=channel)

    monkeypatch.setattr(install_entrypoint, "_install", bound_candidate_only)
    receipt = _run(
        tmp_path,
        monkeypatch,
        UPGRADE_YAML,
        release=_release(tmp_path),
        candidate=_candidate(tmp_path, markers=("slow-install",)),
    )
    assert receipt["steps"] == [True, True, False, False]
    log = (tmp_path / "evidence" / "log.txt").read_text()
    assert "install.sh did not finish within 1 s" in log


def test_other_case_shapes_are_refused(tmp_path: Path) -> None:
    case = Case.model_validate(_read_yaml(UPGRADE_YAML)).model_dump(mode="json")
    case["steps"] = [{"install": {"platform": "linux", "action": "upgrade", "channel": "stable"}}]
    with pytest.raises(ValueError, match="unsupported upgrade/rollback case contract"):
        install_entrypoint.run_upgrade_case(case, _context(tmp_path))


def test_the_drill_cases_are_automated_through_this_entrypoint() -> None:
    for path, case_id in ((UPGRADE_YAML, "linux-upgrade"), (ROLLBACK_YAML, "linux-rollback")):
        case = Case.model_validate(_read_yaml(path))
        assert case.implementation == "automated", case_id
        assert case.status == "probation", case_id
        assert case.entrypoint == "tests/scenarios/install_entrypoint.py::run_upgrade_case"
        assert case.backends == ["any"]  # never selected on the fake row
        assert case.platforms == ["linux"]
        assert case.budget.minutes <= 20, "three repeats of both drills must leave Weekly headroom"


def _through_runner(tmp_path: Path, yaml_path: Path) -> dict[str, Any]:
    case = Case.model_validate(_read_yaml(yaml_path))
    scenario = SimpleNamespace(id="install-clean", hard_invariants="default")
    return runner._case_result(
        REPO, scenario, case, "a" * 64,  # type: ignore[arg-type]  # a stand-in scenario
        agent="openai", model="pinned", backend="openai-compat", platform="linux",
        evidence_dir=tmp_path / "attempt",
    )  # fmt: skip


@LINUX_ONLY
def test_the_runner_records_a_missing_prefetch_as_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The weekly worker wiring declines before any install and accounts the zero spend."""
    monkeypatch.delenv(install_entrypoint.RELEASE_ENV, raising=False)
    result = _through_runner(tmp_path, ROLLBACK_YAML)
    assert result["state"] == "BLOCKED"
    assert result["reason"].startswith("entrypoint blocked: ")
    assert result["calls_used"] == 0
