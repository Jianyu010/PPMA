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
calls), through ``scripts/ci_upgrade.py``'s ``Server``, waits for its engine to settle to ``idle``
and writes the four evidence files plus, when the installed server answers that route, the flow
policy as ``flow.json``; an attempt whose server never answered writes only ``log.txt``.

The attempt records that settle outcome the way ``tests/scenarios/case_checks.py`` reads it
(#1287): one ``stall: {…}`` line per stretch the server spent not idle without changing state, and
``unsettled: <n>`` last. A server that answered but never reached idle is not a started PPMA, so it
fails the predicate and the hard invariants instead of passing on a port that opened.

A missing or incomplete pre-fetch is BLOCKED (a declined receipt with a known zero spend),
never a PASS.

How long the installer may run is the case's own ``budget.minutes`` less what the start and the
evidence need (:func:`_install_window`): a cold ``uv tool install`` of PPMA's dependency tree is
minutes of download, and a fixed window expired under it on the gate box (#1284).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from scripts.ci_upgrade import Server, UpgradeError

RELEASE_ENV = "PPMA_SCENARIO_STABLE_RELEASE"
"""The pre-fetched release directory; a path, never a credential."""
STABLE_TAG = re.compile(r"ppma-v(\d+\.\d+\.0)\Z")
SHA = re.compile(r"[0-9a-f]{40}\Z")
SETTLE_TIMEOUT_S = 60.0
"""How long the installed server has to reach ``idle`` once it answers: ``Server.start`` already
waited for its HTTP surface, so what is left is the engine's own settling, not a slow boot."""
POLL_SECONDS = 0.5
FLOW_READ_S = 10.0
"""How long the optional flow-policy read may take, itself capped by the case's deadline: an
optional read that hangs must not spend the evidence's reserve or the case's budget (#1908 F1)."""
EVIDENCE_RESERVE_S = 15.0
"""Held back from the case's own budget for the three reads, the receipt and the server's stop:
the barrier must not spend the evidence's share and be killed before it writes what it saw."""
START_RESERVE_S = SETTLE_TIMEOUT_S + FLOW_READ_S + 20.0
"""Held back for what follows the installer: the settle barrier, the optional policy read and the
stop. ``budget.minutes`` is the one place that says how long a cold install may take, so the
installer's window is what that budget leaves after this share and the evidence's (#1284): a fixed
240 s window expired under a real cold ``uv tool install``, and the attempt read as a failed
install."""
INSTALL_FLOOR_S = 20.0
"""The least window a live installer gets: a budget already spent must still let ``install.sh``
fail at once rather than leave the attempt to the worker's own kill."""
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


def _descendants(root: int) -> list[int]:
    """Every pid below ``root`` that ``/proc`` reports now, shallowest first.

    ``/proc`` is Linux's, and this case runs only on Linux; elsewhere there is no tree to walk and
    the caller falls back to signalling the installer alone.
    """
    parents: dict[int, int] = {}
    try:
        entries = list(Path("/proc").iterdir())
    except OSError:
        return []
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            # `pid (comm) state ppid …`: the command name may contain spaces and parentheses, so
            # the fields after it are what can be split safely.
            fields = (entry / "stat").read_text("utf-8", "replace").rsplit(")", 1)[1].split()
            parents[int(entry.name)] = int(fields[1])
        except (OSError, IndexError, ValueError):
            continue
    found: list[int] = []
    frontier = [root]
    while frontier:
        pid = frontier.pop()
        children = [child for child, parent in parents.items() if parent == pid]
        found.extend(children)
        frontier.extend(children)
    return found


def _stop_installer(process: subprocess.Popen[bytes]) -> None:
    """Kill the installer and everything it started, deepest first.

    ``install.sh`` is a shell around ``uv tool install``, so signalling only the direct child of a
    stopped attempt leaves ``uv`` and its build children downloading against a home this attempt is
    about to delete, and they stack on the gate box across this case's repeats (#1284).

    The installer is *not* given its own session: the worker starts the entrypoint in one of its
    own, and the runner ends a timed-out case by killing that group (`runner.py`), so a detached
    installer would outlive the very kill this must not survive (#1284 F1). It stays in the
    worker's group, and the tree below it is walked and killed here while the pids are still
    children of the installer — before ``process.kill()`` orphans them to init.
    """
    for pid in reversed(_descendants(process.pid)):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError, PermissionError):
        process.kill()
    process.wait()


def _install(src: Path, ref: str, env: dict[str, str], log: Path, window: float) -> bool:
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
        process = subprocess.Popen(
            ["sh", str(src / "scripts" / "install.sh")],
            env=handed,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
        )
        try:
            return process.wait(timeout=window) == 0
        except subprocess.TimeoutExpired:
            _stop_installer(process)
            out.write(f"\ninstall.sh did not finish within {window:.0f} s\n".encode())
            return False
        except BaseException:
            # Every other way out of the wait — an interrupt, a closed log — must not leave the
            # installer running against a work tree the caller is about to delete (#1284 F2).
            _stop_installer(process)
            raise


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


def _window(until: float) -> float:
    """How long one read may take: what is left of the deadline, but never a hang.

    A read left on the client's default timeout can still be waiting when the worker kills the
    child, which throws away the evidence the attempt already holds; a short window turns a stuck
    route into "this read said nothing". The floor keeps the first read of a spent budget alive,
    since the barrier always reads once (#1908 F1).
    """
    return max(POLL_SECONDS, until - time.monotonic())


def _object(server: Server, path: str, *, timeout: float) -> dict[str, Any] | None:
    """The object ``GET path`` answered within ``timeout``, or ``None`` for anything else.

    ``Server.get`` is the strict form: a non-200 or a body that is not an object is an
    :class:`UpgradeError`. A poll or an optional read uses this instead, because a body it cannot
    use is "that read said nothing", not a crash that loses the attempt (#1902 F1).
    """
    code, body = server.call("GET", path, timeout=timeout)
    if code != 200:
        return None
    try:
        value = json.loads(body)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _evidence(server: Server, until: float) -> dict[str, Any]:
    """The three reads every attempt keeps (spec §7.3), from the installed server.

    Each is bounded by what is left of the barrier's deadline, so a route that stops answering
    fails one read rather than the whole reserve (#1908 F1).
    """
    feed = server.get(f"/_local/feed?space={SPACE}", timeout=_window(until))
    return {
        "status.json": server.get(f"/_local/status?space={SPACE}", timeout=_window(until)),
        "ledger.json": server.get(f"/_local/ledger?space={SPACE}", timeout=_window(until)),
        "feed.json": feed.get("items", []) if isinstance(feed, dict) else [],
    }


def _flow(server: Server, until: float) -> dict[str, Any] | None:
    """The flow policy the installed server publishes, or ``None`` when it answers none (#1287).

    Optional evidence: §8.1's ``flow_policy`` needs this policy and the rule-13 holds
    ``status.json`` carries, so a stable release that predates the route leaves that name
    unverified instead of failing an install that otherwise started (ADR-0033). ``until`` is the
    barrier's own deadline: the read may not spend the evidence's reserve, so a route that hangs
    is skipped rather than run past the case's budget (#1908 F1).
    """
    left = until - time.monotonic()
    if left <= 0:
        return None
    return _object(server, f"/v0/spaces/{SPACE}/flow", timeout=min(FLOW_READ_S, left)) or None


def _deadline(case: dict[str, Any]) -> float:
    """The case's own ``budget.minutes``, when it runs out, less the evidence's share.

    The worker kills the child at that budget (#1287), so the barrier may only use what the
    install and the start left over: an install that spent its installer window must still get
    its three reads and its receipt written.
    """
    budget = case.get("budget")
    minutes = budget.get("minutes") if isinstance(budget, dict) else None
    seconds = float(minutes) * 60 if isinstance(minutes, (int, float)) and minutes > 0 else 300.0
    return time.monotonic() + seconds - EVIDENCE_RESERVE_S


def _install_window(until: float) -> float:
    """How long the release's installer may run: the case's budget less the start's share.

    The installer is the one step whose length the case cannot bound: a cold ``uv tool install``
    of PPMA's dependency tree is minutes of download, and it is the *real* install a user runs.
    The case's ``budget.minutes`` therefore decides the window (the worker kills the child at
    that budget), never a constant: a fixed 240 s window expired mid-install on the weekly gate
    box three times in a row at 240.29 s with 1.35 s of CPU, and the row read as a failed
    installer (#1284). What is left after this share is the start's, the barrier's and the
    evidence's.

    The floor is not clamped to the worker's own kill (``until + EVIDENCE_RESERVE_S``, #1284 F2):
    the two can only disagree once the budget is already spent, and there the kill has effectively
    arrived — a window shorter than the floor would not save the receipt, it would only turn an
    installer that had no time to run into a timeout, which is what
    ``test_the_settle_wait_never_spends_the_evidence_budget`` forbids.
    """
    return max(INSTALL_FLOOR_S, until - time.monotonic() - START_RESERVE_S)


def _settle(server: Server, stalls: list[dict[str, Any]], until: float) -> bool:
    """Wait for the installed server's engine to reach ``idle``; the stalls it saw on the way.

    ``Server.start`` returns when the server answers, which proves a port, not a working PPMA: a
    fresh install whose state never becomes ``idle`` has not finished starting, and the case's
    ``startup: succeeds`` is unproven. A stretch in which the state does not change while the
    server is not idle is a stall; it stays recorded even if the state later moves, because §8.1's
    ``settles`` fails on any stall (#1287). ``stalls`` belongs to the caller so a read that raises
    after a stall still leaves that stall in the attempt's evidence, and ``until`` is the latest
    moment the case's budget allows. The first read always happens: a server already idle settles
    even when the install used the whole budget.
    """
    deadline = min(time.monotonic() + SETTLE_TIMEOUT_S, until)
    # Fixed when a no-progress stretch starts: a window recomputed each poll would shrink under
    # the wait and trip it early (#1287 F2).
    window = max(POLL_SECONDS, SETTLE_TIMEOUT_S / 2)
    state: Any = None
    since = time.monotonic()
    recorded = False
    while True:
        # A status read that answered no object is "no state", not a crashed barrier: the stall
        # window judges it, and the attempt still writes what it saw (#1902 F1).
        status: dict[str, Any] = (
            _object(server, f"/_local/status?space={SPACE}", timeout=_window(deadline)) or {}
        )
        moved = status.get("state")
        now = time.monotonic()
        if moved == "idle":
            return True
        if moved != state:
            state, since, recorded = moved, now, False
        elif not recorded and now - since >= window:
            recorded = True
            stalls.append(
                {
                    "phase": "startup",
                    "state": moved,
                    "waiting_for": status.get("waiting_for"),
                    "current": status.get("current"),
                    "seconds": round(now - since, 1),
                }
            )
        if now >= deadline:
            return False
        time.sleep(POLL_SECONDS)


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
        # Nothing was installed or started, so the attempt spent no model call and says so:
        # the runner records BLOCKED with a known zero instead of an unaccounted spend (#1284),
        # and no evidence file claims a run.
        output.mkdir(parents=True, exist_ok=True)
        (output / "blocked.txt").write_text(f"{exc}\n", encoding="utf-8")
        return {"blocked": str(exc), "calls_used": 0}

    until = _deadline(case)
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
        ran = _install(src, ref, env, install_log, _install_window(until))
        ppma, problems = _installed(home, ref) if ran else (None, ["install.sh failed"])
        # Only reads the installed server answered become evidence: an attempt that never
        # observed PPMA writes no status/ledger/feed, so its D9 stays NOT_VERIFIED (#1508).
        files: dict[str, Any] = {}
        started = False
        settled = False
        entered = False
        stalls: list[dict[str, Any]] = []
        server: Server | None = None
        if ppma is not None:
            server = _Installed(ppma, work, env)
            try:
                server.start()
                # From here the barrier ran: a read that raises before it returns is an unsettled
                # barrier, never a settlement it cannot show.
                entered = True
                settled = _settle(server, stalls, until)
                read = _evidence(server, until)
                started = isinstance(read["status.json"], dict) and bool(read["status.json"])
                files = read if started else {}
                if files:
                    # The policy is optional evidence, and the three reads it follows are not:
                    # a flow read that fails or times out may never discard them (#1908 F1).
                    try:
                        if (policy := _flow(server, until)) is not None:
                            files["flow.json"] = policy
                    except (UpgradeError, OSError, ValueError):
                        pass
                if not settled:
                    problems.append("the installed ppma did not settle to idle")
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
        log += "".join(f"\nstall: {json.dumps(stall, sort_keys=True)}" for stall in stalls)
        if entered:
            # Last line on purpose: case_checks only reads the outcome at the end (#1287).
            log += f"\nunsettled: {0 if settled else 1}"
        try:
            _write(output, files, log)
        except OSError:
            return blocked
        installed = ran and ppma is not None
        return {
            "steps": [installed],
            "predicates": [installed and started and settled and not problems],
            # Only what this attempt could see: a barrier that ran settled, and none of its waits
            # stalled. A barrier that never ran observed nothing, so it fails nothing here — the
            # predicate and the log's missing marker carry that (#1287).
            "hard_invariants": installed and not stalls and (settled or not entered),
            "calls_used": 0,
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)
