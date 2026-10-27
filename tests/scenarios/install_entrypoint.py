"""Clean install of the stable channel on Linux, then prove the installed PPMA starts (#1785).

The case runs the stable release's own ``scripts/install.sh``, the installer a user runs, into a
fresh ``HOME``; nothing here is a second installer. The case's child gets no GitHub token
(``runner.py`` forwards none), so the Weekly workflow resolves the newest ``ppma-vX.Y.0`` with the
installer's own rule (``install.sh --print-ref``), downloads that tag's API tarball with the job
token and names the directory in :data:`RELEASE_ENV`:

    release.json   {"channel": "stable", "ref": "ppma-vX.Y.0", "sha": "<40 hex>"}, written last
    src/           the tag's source tree
    electron/      optional: the checksum-verified Electron zip the installer would download

The entrypoint hands the copied tree to its installer through the installer's own hand-over
(``PPMA_HANDOVER_SRC``/``CHANNEL``/``REF``, #659), exactly as an installer that fetched the source
itself does, so the install records ``channel: stable`` and the tag. Then it starts the installed
``ppma`` that ``desktop.json`` names, on a fresh data directory with the fake agent (no model
calls), through ``scripts/ci_upgrade.py``'s ``Server``, and writes the four evidence files; an
attempt whose server never answered writes only ``log.txt``.

A missing or incomplete pre-fetch is BLOCKED (a receipt without ``calls_used``), never a PASS.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from scripts.ci_upgrade import Server, UpgradeError

RELEASE_ENV = "PPMA_SCENARIO_STABLE_RELEASE"
"""The pre-fetched release directory; a path, never a credential."""
STABLE_TAG = re.compile(r"ppma-v(\d+\.\d+\.0)\Z")
SHA = re.compile(r"[0-9a-f]{40}\Z")
INSTALL_TIMEOUT_S = 240
"""Inside the case's five-minute budget, leaving the start and the evidence a minute."""
STEPS = [{"install": {"platform": "linux", "channel": "stable"}}]
PREDICATES = [{"install": {"channel": "stable", "startup": "succeeds"}}]
SETUP = {"profile": "clean-install", "channel": "stable"}
SPACE = "me"
ON_LINUX = sys.platform.startswith("linux")


class Blocked(RuntimeError):
    """The attempt has no release to install; it proves nothing either way."""


def _release() -> tuple[Path, str, str]:
    """The pre-fetched tree, its tag and commit, or :class:`Blocked`."""
    named = os.environ.get(RELEASE_ENV, "")
    if not named:
        raise Blocked(f"{RELEASE_ENV} is not set: the stable release was not pre-fetched")
    directory = Path(named)
    try:
        record = json.loads((directory / "release.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise Blocked(f"no readable release.json in the pre-fetch: {type(exc).__name__}") from None
    if not isinstance(record, dict) or record.get("channel") != "stable":
        raise Blocked("the pre-fetch is not the stable channel")
    ref, sha = record.get("ref"), record.get("sha")
    if not isinstance(ref, str) or not STABLE_TAG.fullmatch(ref):
        raise Blocked("the pre-fetch names no ppma-vX.Y.0 tag")
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise Blocked("the pre-fetch names no commit")
    src = directory / "src"
    if not (src / "scripts" / "install.sh").is_file():
        raise Blocked("the pre-fetched tree has no scripts/install.sh")
    return directory, ref, sha


def _environment(home: Path) -> dict[str, str]:
    """What the installer and the installed server see: no runner variable beyond ``PATH``.

    The child's own environment may hold the live row's model key; neither process needs it.
    The interpreter running this child (the runner's managed Python 3.12) goes first on ``PATH``,
    so ``uv --python 3.12`` finds it in a home that has no managed Pythons, and downloads stay off
    so a missing interpreter fails at once instead of spending the budget on a download.
    """
    base = Path(sys.base_prefix) / "bin"
    env = {
        "PATH": os.pathsep.join([str(base), os.environ.get("PATH", "/usr/bin:/bin")]),
        "HOME": str(home),
        "TMPDIR": str(home / "tmp"),
        "LANG": "C.UTF-8",
        "UV_PYTHON_DOWNLOADS": "never",
    }
    if cert := os.environ.get("SSL_CERT_FILE"):
        env["SSL_CERT_FILE"] = cert
    return env


class _Installed(Server):
    """``ci_upgrade.Server`` with the installer's clean environment, not the child's."""

    def __init__(self, ppma: Path, work: Path, env: dict[str, str]) -> None:
        super().__init__(ppma, work / "data", work / "backup", work / "home", work / "serve.log")
        self._clean = env

    def _env(self) -> dict[str, str]:
        return dict(self._clean)


def _install(src: Path, ref: str, env: dict[str, str], log: Path) -> bool:
    """Run the release's own installer through its hand-over; whether it exited 0."""
    handed = {
        **env,
        "PPMA_HANDED_OVER": "1",
        "PPMA_HANDOVER_SRC": str(src),
        "PPMA_HANDOVER_CHANNEL": "stable",
        "PPMA_HANDOVER_REF": ref,
        "PPMA_NO_OPEN": "1",
    }
    with log.open("ab") as out:
        try:
            done = subprocess.run(
                ["sh", str(src / "scripts" / "install.sh")],
                env=handed,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                timeout=INSTALL_TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired:
            out.write(f"\ninstall.sh did not finish within {INSTALL_TIMEOUT_S} s\n".encode())
            return False
    return done.returncode == 0


def _installed(home: Path, ref: str) -> tuple[Path | None, list[str]]:
    """The ``ppma`` that ``desktop.json`` names, and what is wrong with the install record."""
    try:
        config = json.loads((home / ".config" / "ppma" / "desktop.json").read_text("utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None, ["no readable ~/.config/ppma/desktop.json"]
    record = config.get("install") if isinstance(config, dict) else None
    record = record if isinstance(record, dict) else {}
    match = STABLE_TAG.fullmatch(ref)
    problems = [
        f"desktop.json install.{key} is {record.get(key)!r}, not {want!r}"
        for key, want in (
            ("channel", "stable"),
            ("ref", ref),
            ("version", match.group(1) if match else None),
        )
        if record.get(key) != want
    ]
    named = config.get("ppma") if isinstance(config, dict) else None
    ppma = Path(named) if isinstance(named, str) else None
    if ppma is None or not ppma.is_relative_to(home) or not os.access(ppma, os.X_OK):
        problems.append(f"desktop.json names no ppma installed in the clean home: {named!r}")
        ppma = None
    return ppma, problems


def _evidence(server: Server) -> dict[str, Any]:
    """The three reads every attempt keeps (spec §7.3), from the installed server."""
    feed = server.get(f"/_local/feed?space={SPACE}")
    return {
        "status.json": server.get(f"/_local/status?space={SPACE}"),
        "ledger.json": server.get(f"/_local/ledger?space={SPACE}"),
        "feed.json": feed.get("items", []) if isinstance(feed, dict) else [],
    }


def _write(output: Path, files: dict[str, Any], log: str) -> None:
    output.mkdir(parents=True, exist_ok=True)
    for name, value in files.items():
        (output / name).write_text(json.dumps(value, indent=2, sort_keys=True), encoding="utf-8")
    (output / "log.txt").write_text(log, encoding="utf-8")


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def run_case(case: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Install the pre-fetched stable release into a fresh home and start it."""
    if (
        case.get("setup") != SETUP
        or case.get("steps") != STEPS
        or case.get("predicates") != PREDICATES
    ):
        raise ValueError("unsupported install case contract")
    if context.get("platform") != "linux" or not ON_LINUX:
        raise ValueError("the stable install case runs on Linux only")
    artifact_dir = context.get("artifact_dir")
    if not isinstance(artifact_dir, str) or not artifact_dir:
        raise ValueError("the install case needs an artifact directory")
    output = Path(artifact_dir)
    blocked = {"steps": [False], "predicates": [False], "hard_invariants": False}
    try:
        directory, ref, sha = _release()
    except Blocked as exc:
        # No ``calls_used``: the runner records BLOCKED, and no evidence file claims a run.
        output.mkdir(parents=True, exist_ok=True)
        (output / "blocked.txt").write_text(f"{exc}\n", encoding="utf-8")
        return blocked

    work = Path(tempfile.mkdtemp(prefix="ppma-install-"))
    try:
        home = work / "home"
        (home / "tmp").mkdir(parents=True)
        # The installer may write beside its source (wheel builds); every attempt gets its own.
        src = work / "src"
        shutil.copytree(directory / "src", src, symlinks=True)
        cache = home / ".cache" / "ppma"
        cache.mkdir(parents=True)
        for archive in sorted((directory / "electron").glob("electron-v*.zip")):
            shutil.copy2(archive, cache / archive.name)
        env = _environment(home)
        install_log = work / "install.log"
        install_log.write_text(f"installing {ref} ({sha}) from the pre-fetched tree\n")
        ran = _install(src, ref, env, install_log)
        ppma, problems = _installed(home, ref) if ran else (None, ["install.sh failed"])
        # Only reads the installed server answered become evidence: an attempt that never
        # observed PPMA writes no status/ledger/feed, so its D9 stays NOT_VERIFIED (#1508).
        files: dict[str, Any] = {}
        started = False
        server: Server | None = None
        if ppma is not None:
            server = _Installed(ppma, work, env)
            try:
                server.start()
                read = _evidence(server)
                started = isinstance(read["status.json"], dict) and bool(read["status.json"])
                files = read if started else {}
            except (UpgradeError, OSError, ValueError) as exc:
                problems.append(f"the installed ppma did not start: {exc}")
            finally:
                try:
                    server.stop()
                except UpgradeError as exc:
                    problems.append(str(exc))
        log = _read(install_log)
        if server is not None:
            log += "\n--- ppma serve ---\n" + _read(server.log)
        log += "".join(f"\nproblem: {problem}" for problem in problems)
        try:
            _write(output, files, log)
        except OSError:
            return blocked
        return {
            "steps": [ran and ppma is not None],
            "predicates": [ran and started and not problems],
            # The fake agent made no model call and nothing outlived the attempt.
            "hard_invariants": True,
            "calls_used": 0,
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)
