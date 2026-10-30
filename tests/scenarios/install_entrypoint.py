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

:func:`run_upgrade_case` runs the weekly candidate-upgrade and rollback drill (#2049):
``install-clean/cases/linux-upgrade`` (previous stable → exact candidate) and
``install-clean/cases/linux-rollback`` (stop the candidate, restore the checkpoint backup into
an isolated rollback installation, do useful work again). Both install the pre-fetched previous
stable into a fresh home, populate it through the installed server's HTTP API and its own storage
adapter (events in two spaces, a synthetic app credential, an unfinished import as pending work,
unknown/pending/settled/unsent monetary obligations, an import and a settings marker), take its
automatic checkpoint backup and preserve a private copy, then hand the
*candidate* — this entrypoint's own tree at the lane-pinned SHA — to the candidate's installer.
The drill declines before any install when the pre-fetch is unusable or the candidate tree has no
installer, and refuses the rollback before any restore on a corrupt or incompatible checkpoint,
or when the candidate does not strictly supersede the stable it replaces. The rollback attempt
also writes ``rollback.json``: the checkpoint and candidate/stable digests, the recovery point,
the row the rollback is supported on and the recovery instructions; post-backup changes and
untested platforms stay outside the promise.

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
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts.ci_upgrade import (
    Server,
    SpaceSnapshot,
    UpgradeError,
    database_sha256,
    installed_python,
    missing,
    read_copy_manifest,
    rollback_receipt,
    rollback_refusals,
    seeded_enough,
    supersedes,
)
from scripts.ci_upgrade import (
    event as _ci_event,
)

RELEASE_ENV = "PPMA_SCENARIO_STABLE_RELEASE"
"""The pre-fetched release directory; a path, never a credential."""
CANDIDATE_ENV = "PPMA_SCENARIO_CANDIDATE_SHA"
"""The lane-pinned candidate commit the workflow hands the drill (40 hex, not a credential)."""
CANDIDATE_VERSION_ENV = "PPMA_SCENARIO_CANDIDATE_VERSION"
"""The candidate build version the trusted lane resolves with its GitHub credential."""
CANDIDATE_CHANNEL = "nightly"
"""The channel a SHA-pinned candidate install records: a nightly build of ``main``."""
STABLE_TAG = re.compile(r"ppma-v(\d+\.\d+\.0)\Z")
SHA = re.compile(r"[0-9a-f]{40}\Z")
CANDIDATE_ROOT = Path(__file__).resolve().parents[2]
"""The candidate tree: this file's own checkout, which the runner pins to the candidate SHA."""
DRILL_SPACES = ("me", "study")
"""The populated spaces: the PPMA app's own and a second one."""
DRILL_APP = "weeklydrill"
SETTINGS_MARKER = {"preferences": {"theme": "dark"}}
"""What the drill writes into ``desktop.json`` after the stable install, to prove the candidate's
installer preserved the app's settings through the in-place upgrade (#344)."""
UPGRADE_SETUP = {"profile": "populated-upgrade", "channel": "stable", "candidate": "nightly"}
UPGRADE_STEPS = [
    {"install": {"platform": "linux", "action": "install", "channel": "stable"}},
    {"install": {"platform": "linux", "action": "populate", "checkpoint": "backup"}},
    {"install": {"platform": "linux", "action": "upgrade", "channel": "nightly"}},
    {"install": {"platform": "linux", "action": "work", "after": "upgrade"}},
]
UPGRADE_PREDICATES = [
    {"install": {"channel": "stable", "startup": "succeeds"}},
    {"install": {"action": "upgrade", "prior_state": "preserved"}},
    {"install": {"channel": "nightly", "startup": "succeeds"}},
    {"install": {"action": "work", "effect": "recorded"}},
]
ROLLBACK_SETUP = {"profile": "rollback-drill", "channel": "stable", "candidate": "nightly"}
ROLLBACK_STEPS = [
    {"install": {"platform": "linux", "action": "install", "channel": "stable"}},
    {"install": {"platform": "linux", "action": "populate", "checkpoint": "backup"}},
    {"install": {"platform": "linux", "action": "upgrade", "channel": "nightly"}},
    {"install": {"platform": "linux", "action": "rollback", "into": "clean-stable"}},
    {"install": {"platform": "linux", "action": "work", "after": "rollback"}},
]
ROLLBACK_PREDICATES = [
    {"install": {"channel": "stable", "startup": "succeeds"}},
    {"install": {"action": "upgrade", "prior_state": "preserved"}},
    {"install": {"action": "rollback", "checkpoint": "restored"}},
    {"install": {"channel": "stable", "rollback": "starts"}},
    {"install": {"action": "work", "effect": "recorded"}},
]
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

    def __init__(
        self,
        ppma: Path,
        *,
        data: Path,
        backup: Path,
        home: Path,
        log: Path,
        env: dict[str, str],
    ) -> None:
        super().__init__(ppma, data, backup, home, log)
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


def _install(
    src: Path, ref: str, env: dict[str, str], log: Path, window: float, *, channel: str = "stable"
) -> bool:
    """Run the release's own installer through its hand-over; whether it exited 0."""
    handed = {
        **env,
        "PPMA_HANDED_OVER": "1",
        "PPMA_HANDOVER_SRC": str(src),
        "PPMA_HANDOVER_CHANNEL": channel,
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


def _evidence_ok(files: dict[str, Any]) -> bool:
    """Whether all required §7.3 reads returned usable evidence (an empty feed is valid)."""
    return (
        isinstance(files.get("status.json"), dict)
        and bool(files["status.json"])
        and isinstance(files.get("ledger.json"), dict)
        and isinstance(files.get("feed.json"), list)
    )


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


def _with_flow(server: Server, files: dict[str, Any], until: float) -> dict[str, Any]:
    """Attach the optional flow policy to evidence that already holds its three required reads.

    The policy is optional evidence, and the reads it follows are not: a flow read that fails or
    times out may never discard them (#1908 F1).
    """
    try:
        if (policy := _flow(server, until)) is not None:
            files["flow.json"] = policy
    except (UpgradeError, OSError, ValueError):
        pass
    return files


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


def _within(until: float, cap: float) -> float:
    """A subprocess/read timeout capped by the attempt's remaining deadline, never zero."""
    return min(cap, max(1.0, until - time.monotonic()))


def _drill_install_window(until: float, remaining_installs: int) -> float:
    """One install's fair share of the drill budget, with later installs still reserved."""
    return max(
        INSTALL_FLOOR_S,
        (until - time.monotonic() - START_RESERVE_S) / remaining_installs,
    )


def _settle(
    server: Server, stalls: list[dict[str, Any]], until: float, *, phase: str = "startup"
) -> bool:
    """Wait for the installed server's engine to reach ``idle``; the stalls it saw on the way.

    ``Server.start`` returns when the server answers, which proves a port, not a working PPMA: a
    fresh install whose state never becomes ``idle`` has not finished starting, and the case's
    ``startup: succeeds`` is unproven. A stretch in which the state does not change while the
    server is not idle is a stall; it stays recorded even if the state later moves, because §8.1's
    ``settles`` fails on any stall (#1287). ``stalls`` belongs to the caller so a read that raises
    after a stall still leaves that stall in the attempt's evidence, ``phase`` names the barrier's
    stage in that record, and ``until`` is the latest moment the case's budget allows. The first
    read always happens: a server already idle settles even when the install used the whole budget.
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
                    "phase": phase,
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
            server = _Installed(
                ppma,
                data=work / "data",
                backup=work / "backup",
                home=work / "home",
                log=work / "serve.log",
                env=env,
            )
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
                    files = _with_flow(server, files, until)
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


# ---------------------------------------------------------------- the weekly drill (#2049)


def _drill_contract(case: dict[str, Any]) -> str:
    """Which checked-in drill the case declares — ``"upgrade"`` or ``"rollback"``.

    The shapes are pinned exactly, the way the clean-install case pins its contract: an edited
    case that no longer says what this entrypoint executes is refused before any install rather
    than run against the wrong expectations.
    """
    shape = (case.get("setup"), case.get("steps"), case.get("predicates"))
    if shape == (UPGRADE_SETUP, UPGRADE_STEPS, UPGRADE_PREDICATES):
        return "upgrade"
    if shape == (ROLLBACK_SETUP, ROLLBACK_STEPS, ROLLBACK_PREDICATES):
        return "rollback"
    raise ValueError("unsupported upgrade/rollback case contract")


def _candidate(root: Path) -> Path:
    """The exact candidate tree — this entrypoint's own checkout at the lane-pinned SHA."""
    if not (root / "scripts" / "install.sh").is_file():
        raise Blocked("the candidate tree has no scripts/install.sh: a missing installer")
    return root


def _checkout_sha(root: Path) -> str | None:
    """The candidate checkout's commit when it is a git worktree (local rehearsals)."""
    if not (root / ".git").exists():
        return None
    try:
        done = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    sha = done.stdout.strip()
    return sha if done.returncode == 0 and SHA.fullmatch(sha) else None


def _drill_event(space: str, kind: str) -> dict[str, Any]:
    """One drill event whose id the caller knows, to check it was recorded (useful work)."""
    message = _ci_event(space, kind, 0)
    message["source"] = {"app": DRILL_APP, "app_version": "1.0.0"}
    message["type"] = f"{DRILL_APP}.{kind}"
    message["payload"] = {"note": f"weekly drill {kind} in {space}"}
    return message


def _post_known(server: Server, space: str, message: dict[str, Any]) -> None:
    """Post one event the caller built; the server must accept it."""
    server.expect(
        202, "POST", f"/v0/spaces/{space}/messages", json.dumps({"messages": [message]}).encode()
    )


def _merge_settings(home: Path) -> bool:
    """Write the drill's settings marker into ``desktop.json`` as the app would.

    Returns whether the marker is there afterwards: the candidate's installer must preserve
    app-written settings across the in-place upgrade (#344).
    """
    config = home / ".config" / "ppma" / "desktop.json"
    try:
        record = json.loads(config.read_text(encoding="utf-8"))
        record.update(SETTINGS_MARKER)
        config.write_text(json.dumps(record, indent=2, sort_keys=True), encoding="utf-8")
    except (OSError, UnicodeError, ValueError):
        return False
    return True


def _settings_kept(home: Path) -> bool:
    try:
        text = (home / ".config" / "ppma" / "desktop.json").read_text(encoding="utf-8")
        record = json.loads(text)
    except (OSError, UnicodeError, ValueError):
        return False
    if not isinstance(record, dict):
        return False
    return bool(record.get("preferences") == SETTINGS_MARKER["preferences"])


def _installed_candidate(
    home: Path, ref: str, stable_version: str, expected_version: str | None
) -> tuple[Path | None, str | None]:
    """The installed candidate ``ppma`` and its version, or the problems with the install record.

    The candidate install must record the hand-over (channel ``nightly``, the exact ref), name a
    ``ppma`` inside the same home, and — the check old-stable-only confidence cannot substitute —
    carry a version that strictly supersedes the stable it replaces (#2049). A source tarball has
    no git history and the child has no GitHub credential, so its installer records the floor
    ``+unknown``; the trusted lane's independently resolved version supplies the build identity.
    """
    try:
        text = (home / ".config" / "ppma" / "desktop.json").read_text(encoding="utf-8")
        config = json.loads(text)
    except (OSError, UnicodeError, ValueError):
        return None, "no readable ~/.config/ppma/desktop.json after the candidate install"
    record = config.get("install") if isinstance(config, dict) else None
    record = record if isinstance(record, dict) else {}
    if record.get("channel") != CANDIDATE_CHANNEL:
        return None, f"the candidate install recorded channel {record.get('channel')!r}"
    if record.get("ref") != ref:
        return None, f"the candidate install recorded ref {record.get('ref')!r}, not {ref!r}"
    recorded = record.get("version")
    if not isinstance(recorded, str) or not recorded:
        return None, f"the candidate install recorded no version: {recorded!r}"
    unknown = recorded.endswith("+unknown")
    version = expected_version if unknown and expected_version else recorded
    if expected_version is not None and not unknown and recorded != expected_version:
        return None, f"the candidate install recorded version {recorded}, not {expected_version}"
    if not supersedes(version, stable_version):
        return (
            None,
            f"candidate version {version} does not supersede stable {stable_version}",
        )
    named = config.get("ppma") if isinstance(config, dict) else None
    ppma = Path(named) if isinstance(named, str) else None
    if ppma is None or not ppma.is_relative_to(home) or not os.access(ppma, os.X_OK):
        return None, f"desktop.json names no candidate ppma installed in the home: {named!r}"
    return ppma, version


def _schema_of(ppma: Path, env: dict[str, str], until: float | None = None) -> int | None:
    """The storage schema the installed ``ppma`` reads, bounded by the attempt deadline."""
    timeout = _within(until, 60.0) if until is not None else 60.0
    try:
        done = subprocess.run(
            [str(ppma), "schema"], capture_output=True, text=True, timeout=timeout, env=env
        )
        if done.returncode == 0 and done.stdout.strip().isdigit():
            return int(done.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        python = installed_python(ppma)
        done = subprocess.run(
            [
                str(python),
                "-c",
                "from ppma.storage.adapters.sqlite import SCHEMA_VERSION; print(SCHEMA_VERSION)",
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
        if done.returncode == 0 and done.stdout.strip().isdigit():
            return int(done.stdout.strip())
    except (OSError, subprocess.SubprocessError, UpgradeError):
        pass
    return None


def _settled_count(phases: list[_Phase]) -> int:
    """How many entered phases never reached idle, for the log's final marker."""
    return sum(phase.unsettled for phase in phases if phase.entered)


class _Phase:
    """What one drill phase proved, for the receipt and the step/predicate booleans."""

    def __init__(self) -> None:
        self.entered = False
        self.started = False
        self.unsettled = False
        self.before: dict[str, Any] = {}
        self.credentials: SpaceSnapshot | None = None
        self.money: dict[str, Any] | None = None
        self.checkpoint: dict[str, Any] | None = None
        self.checkpoint_copy: Path | None = None
        self.preserved = False
        self.work_posted = False
        self.work_recorded = False
        self.evidence = False

    def hold(self, server: Server, stalls: list[dict[str, Any]], until: float, phase: str) -> None:
        """Run the engine-idle barrier and count it; called while the server is still up."""
        if not _settle(server, stalls, until, phase=phase):
            self.unsettled = True


def run_upgrade_case(case: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """The weekly candidate-upgrade and rollback drill on the pre-fetched previous stable.

    Both checked-in cases share one body: install the previous stable into a fresh home, populate
    it (events, a synthetic credential, an unfinished import as pending work, monetary obligations,
    an import and a settings marker) and take its checkpoint backup, hand
    the candidate tree to the candidate's installer, and continue useful work on the migrated
    data. The rollback case then stops the candidate, reinstalls the previous stable into an
    isolated rollback home, restores the checkpoint into a fresh data directory and does useful
    work again — refusing the rollback before any restore on a corrupt, incompatible or foreign
    checkpoint. Every decline happens before any install; every refusal before any restore.
    """
    contract = _drill_contract(case)
    steps_declared = UPGRADE_STEPS if contract == "upgrade" else ROLLBACK_STEPS
    predicates_declared = UPGRADE_PREDICATES if contract == "upgrade" else ROLLBACK_PREDICATES
    if context.get("platform") != "linux" or not ON_LINUX:
        raise ValueError("the upgrade/rollback drill runs on Linux only")
    artifact_dir = context.get("artifact_dir")
    if not isinstance(artifact_dir, str) or not artifact_dir:
        raise ValueError("the drill needs an artifact directory")
    output = Path(artifact_dir)
    declined = {
        "steps": [False] * len(steps_declared),
        "predicates": [False] * len(predicates_declared),
        "hard_invariants": False,
    }
    # Both inputs are validated before anything is installed or started: an unusable pre-fetch
    # or a candidate with no installer proves nothing, so the attempt declines with a known zero
    # spend and the runner records BLOCKED, never a pass (#1284).
    try:
        directory, ref, sha = _release()
        candidate = _candidate(CANDIDATE_ROOT)
        expected_candidate_version = os.environ.get(CANDIDATE_VERSION_ENV)
        if not expected_candidate_version:
            raise Blocked(
                f"{CANDIDATE_VERSION_ENV} is not set: the candidate version is unresolved"
            )
        named_candidate = os.environ.get(CANDIDATE_ENV)
        if named_candidate is not None and not SHA.fullmatch(named_candidate):
            raise Blocked(f"{CANDIDATE_ENV} is not a 40-hex commit")
        candidate_ref = named_candidate or _checkout_sha(candidate)
        if candidate_ref is None:
            raise Blocked("no exact 40-hex candidate commit is available")
    except Blocked as exc:
        output.mkdir(parents=True, exist_ok=True)
        (output / "blocked.txt").write_text(f"{exc}\n", encoding="utf-8")
        return {"blocked": str(exc), "calls_used": 0}
    match = STABLE_TAG.fullmatch(ref)
    assert match is not None  # _release() matched the tag already
    stable_version = match.group(1)

    until = _deadline(case)
    work = Path(tempfile.mkdtemp(prefix="ppma-weekly-drill-"))
    try:
        problems: list[str] = []
        stalls: list[dict[str, Any]] = []
        files: dict[str, Any] = {}
        steps: list[bool] = []
        receipt: dict[str, Any] | None = None
        stable = _Phase()
        candidate_phase = _Phase()
        rollback = _Phase()

        home = work / "home"
        (home / "tmp").mkdir(parents=True)
        src = work / "src-stable"
        shutil.copytree(directory / "src", src, symlinks=True)
        cache = home / ".cache" / "ppma"
        cache.mkdir(parents=True)
        for archive in sorted((directory / "electron").glob("electron-v*.zip")):
            shutil.copy2(archive, cache / archive.name)
        env = {
            **_environment(home),
            "UV_CACHE_DIR": str(work / "uv-cache"),
        }
        (work / "uv-cache").mkdir()
        install_log = work / "stable-install.log"
        install_log.write_text(f"installing {ref} ({sha}) from the pre-fetched tree\n")
        ran = _install(
            src,
            ref,
            env,
            install_log,
            _drill_install_window(until, 3 if contract == "rollback" else 2),
        )
        ppma, record_problems = _installed(home, ref) if ran else (None, ["install.sh failed"])
        problems += record_problems
        steps.append(ran and ppma is not None and not record_problems)

        # Phase 2 — populate the previous stable and take its checkpoint backup.
        stable_problem_count = len(problems)
        settings_merged = ppma is not None and _merge_settings(home)
        if ppma is not None and not settings_merged:
            problems.append("the settings marker could not be written")
        if ppma is not None and settings_merged:
            server = _Installed(
                ppma,
                data=work / "data",
                backup=work / "backup",
                home=home,
                log=work / "stable-serve.log",
                env=env,
            )
            try:
                server.start()
                stable.entered = True
                stable.started = True
                server.mint_credential()
                for space in DRILL_SPACES:
                    server.post_events(space, "seeded", 3)
                server.post_pending(DRILL_SPACES[0])
                server.import_file(DRILL_SPACES[0])
                server.money(seed=True, until=until)
                # The checkpoint must capture everything committed so far: take the cutoff only
                # after every space has reached its quiesce point, or an earlier automatic backup
                # can satisfy the wait while the last settles are still committing entries.
                for space in DRILL_SPACES:
                    server.settle(space)
                marked = datetime.now(UTC)
                stable.before = {space: server.export(space) for space in DRILL_SPACES}
                stable.credentials = server.export("_ppma")
                stable.money = server.money(until=until)
                for space, snap in stable.before.items():
                    if reasons := seeded_enough(
                        snap, imported=space == DRILL_SPACES[0], full=space == DRILL_SPACES[0]
                    ):
                        problems.append(f"seeding {space} on the stable: {', '.join(reasons)}")
                if stable.credentials.credentials < 1:
                    problems.append("seeding credentials on the stable failed")
                stable.checkpoint = server.backed_up_after(marked)
                stable.checkpoint_copy = work / "stable-checkpoint"
                shutil.copytree(
                    work / "backup" / str(stable.checkpoint.get("copy")),
                    stable.checkpoint_copy,
                )
                stable.hold(server, stalls, until, "stable")
            except (UpgradeError, OSError, ValueError) as exc:
                problems.append(f"the stable ppma failed: {exc}")
            finally:
                try:
                    server.stop()
                except UpgradeError as exc:
                    problems.append(str(exc))
        populated = (
            stable.started
            and not record_problems
            and stable.checkpoint is not None
            and stable.checkpoint_copy is not None
            and stable.credentials is not None
            and stable.money is not None
            and len(problems) == stable_problem_count
            and not any(problem.startswith("seeding") for problem in problems)
        )
        steps.append(populated)

        # Phase 3 — hand the exact candidate tree to the candidate's installer, over the same
        # home: the installer a user runs, not a second mechanism. A failed stable phase cannot
        # support an upgrade proof, so do not spend the remaining budget on further installs.
        cran = False
        candidate_ppma = None
        candidate_version = None
        cinstall_log = work / "candidate-install.log"
        cinstall_log.write_text(f"installing the candidate ({candidate_ref}) over {ref}\n")
        if populated:
            csrc = work / "src-candidate"
            shutil.copytree(
                candidate,
                csrc,
                symlinks=True,
                ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__", ".claude", "output"),
            )
            cran = _install(
                csrc,
                candidate_ref,
                env,
                cinstall_log,
                _drill_install_window(until, 2 if contract == "rollback" else 1),
                channel=CANDIDATE_CHANNEL,
            )
            if cran:
                candidate_ppma, candidate_version = _installed_candidate(
                    home, candidate_ref, stable_version, expected_candidate_version
                )
                if candidate_ppma is None:
                    problems.append(str(candidate_version))
                    candidate_version = None
            if not _settings_kept(home):
                problems.append("the candidate installer did not keep the app's settings")
        steps.append(populated and cran and candidate_ppma is not None and _settings_kept(home))

        # Phase 4 — the migrated candidate must hold every seeded space and record new work.
        if candidate_ppma is not None and populated:
            cserver = _Installed(
                candidate_ppma,
                data=work / "data",
                backup=work / "backup",
                home=home,
                log=work / "candidate-serve.log",
                env=env,
            )
            try:
                cserver.start()
                candidate_phase.entered = True
                candidate_phase.started = True
                preserved = True
                for space in DRILL_SPACES:
                    if lost := missing(stable.before[space], cserver.export(space)):
                        problems.append(f"the candidate lost in {space}: {', '.join(lost)}")
                        preserved = False
                if stable.credentials is not None and (
                    lost := missing(stable.credentials, cserver.export("_ppma"))
                ):
                    problems.append(f"the candidate lost credentials: {', '.join(lost)}")
                    preserved = False
                if cserver.money(until=until) != stable.money:
                    problems.append("the candidate lost monetary liabilities")
                    preserved = False
                candidate_phase.preserved = preserved
                marker = _drill_event(DRILL_SPACES[0], "after_upgrade")
                _post_known(cserver, DRILL_SPACES[0], marker)
                candidate_phase.work_posted = True
                cserver.settle(DRILL_SPACES[0])
                candidate_phase.work_recorded = (
                    str(marker["id"]) in cserver.export(DRILL_SPACES[0]).events
                )
                if not candidate_phase.work_recorded:
                    problems.append("the candidate did not record new work")
                candidate_phase.hold(cserver, stalls, until, "candidate")
                read = _evidence(cserver, until)
                candidate_phase.evidence = _evidence_ok(read)
                if candidate_phase.evidence:
                    files = _with_flow(cserver, read, until)
                else:
                    problems.append("candidate required status evidence missing")
            except (UpgradeError, OSError, ValueError) as exc:
                problems.append(f"the candidate ppma failed: {exc}")
            finally:
                try:
                    cserver.stop()
                except UpgradeError as exc:
                    problems.append(str(exc))
        if contract == "upgrade":
            steps.append(candidate_phase.work_posted)

        # Phase 5 (rollback case) — stop the candidate, restore the checkpoint into an isolated
        # rollback installation, start it and do useful work again. A failed candidate install
        # cannot support a rollback proof and gets no third install.
        rinstall_log = work / "rollback-install.log"
        restore_ok = False
        rproblems: list[str] = []
        if contract == "rollback":
            # A rollback attempt is judged on restored-binary evidence only, including when the
            # rollback phase is skipped after a candidate failure.
            files = {}
        if contract == "rollback" and populated and steps[2]:
            rhome = work / "rollback-home"
            (rhome / "tmp").mkdir(parents=True)
            rcache = rhome / ".cache" / "ppma"
            rcache.mkdir(parents=True)
            for archive in sorted((directory / "electron").glob("electron-v*.zip")):
                shutil.copy2(archive, rcache / archive.name)
            renv = {**_environment(rhome), "UV_CACHE_DIR": str(work / "uv-cache")}
            rsrc = work / "src-rollback"
            shutil.copytree(directory / "src", rsrc, symlinks=True)
            rinstall_log.write_text(f"installing the rollback {ref} ({sha}) into a clean home\n")
            rran = _install(rsrc, ref, renv, rinstall_log, _drill_install_window(until, 1))
            rppma, rproblems = _installed(rhome, ref) if rran else (None, ["install.sh failed"])
            problems += rproblems
            restore_ok = False
            manifest: dict[str, Any] | None = None
            rollback_problems: list[str] = ["the checkpoint backup was never taken"]
            if rppma is not None and stable.checkpoint_copy is not None:
                checkpoint_copy = stable.checkpoint_copy
                manifest = read_copy_manifest(checkpoint_copy)
                digest = database_sha256(checkpoint_copy, manifest)
                max_schema = _schema_of(rppma, renv, until)
                if max_schema is None:
                    rollback_problems = ["the rollback binary's readable schema is unknown"]
                else:
                    rollback_problems = rollback_refusals(
                        manifest,
                        database_sha256=digest,
                        rollback_version=stable_version,
                        max_schema=max_schema,
                    )
                if rollback_problems:
                    problems.append("rollback refused: " + "; ".join(rollback_problems))
                else:
                    rdata = work / "rollback-data"
                    try:
                        done = subprocess.run(
                            [str(rppma), "restore", str(checkpoint_copy), "--data-dir", str(rdata)],
                            capture_output=True,
                            text=True,
                            timeout=_within(until, 300.0),
                            env=renv,
                        )
                    except (OSError, subprocess.SubprocessError) as exc:
                        problems.append(f"the rollback restore failed: {exc}")
                    else:
                        if done.returncode != 0:
                            problems.append(f"the rollback restore failed: {done.stderr[:300]}")
                        else:
                            restore_ok = True
                            rserver = _Installed(
                                rppma,
                                data=rdata,
                                backup=work / "rollback-backup",
                                home=rhome,
                                log=work / "rollback-serve.log",
                                env=renv,
                            )
                            try:
                                rserver.start()
                                rollback.entered = True
                                rollback.started = True
                                preserved = True
                                for space in DRILL_SPACES:
                                    if lost := missing(stable.before[space], rserver.export(space)):
                                        problems.append(
                                            f"the rollback lost in {space}: {', '.join(lost)}"
                                        )
                                        preserved = False
                                if stable.credentials is not None and (
                                    lost := missing(stable.credentials, rserver.export("_ppma"))
                                ):
                                    problems.append(
                                        f"the rollback lost credentials: {', '.join(lost)}"
                                    )
                                    preserved = False
                                if rserver.money(until=until) != stable.money:
                                    problems.append("the rollback lost monetary liabilities")
                                    preserved = False
                                rollback.preserved = preserved
                                marker = _drill_event(DRILL_SPACES[0], "after_rollback")
                                _post_known(rserver, DRILL_SPACES[0], marker)
                                rollback.work_posted = True
                                rserver.settle(DRILL_SPACES[0])
                                rollback.work_recorded = (
                                    str(marker["id"]) in rserver.export(DRILL_SPACES[0]).events
                                )
                                if not rollback.work_recorded:
                                    problems.append("the rollback did not record new work")
                                rollback.hold(rserver, stalls, until, "rollback")
                                read = _evidence(rserver, until)
                                rollback.evidence = _evidence_ok(read)
                                if rollback.evidence:
                                    files = _with_flow(rserver, read, until)
                                else:
                                    problems.append("rollback required status evidence missing")
                            except (UpgradeError, OSError, ValueError) as exc:
                                problems.append(f"the rollback ppma failed: {exc}")
                            finally:
                                try:
                                    rserver.stop()
                                except UpgradeError as exc:
                                    problems.append(str(exc))
            steps.append(rran and rppma is not None and restore_ok and not rproblems)
            steps.append(rollback.work_posted)
            recovery_proved = (
                populated
                and candidate_phase.preserved
                and candidate_phase.work_recorded
                and candidate_phase.evidence
                and rollback.evidence
                and restore_ok
                and not rproblems
                and rollback.preserved
                and rollback.started
                and rollback.work_recorded
                and rollback.evidence
            )
            if (
                manifest is not None
                and not rollback_problems
                and recovery_proved
                and not problems
                and not stalls
                and _settled_count([stable, candidate_phase, rollback]) == 0
                and steps[2]
            ):
                receipt = rollback_receipt(
                    rollback_version=stable_version,
                    checkpoint=str(stable.checkpoint.get("copy")) if stable.checkpoint else "",
                    manifest=manifest,
                    platform=str(context.get("platform", "")),
                    backend=str(context.get("backend", "")),
                    agent=str(context.get("agent", "")),
                    model=str(context.get("model", "")),
                )
                receipt["stable"] = {"version": stable_version, "ref": ref, "sha": sha}
                receipt["candidate"] = {
                    "version": candidate_version,
                    "channel": CANDIDATE_CHANNEL,
                    "ref": candidate_ref,
                }
            if receipt is not None:
                files["rollback.json"] = receipt
        elif contract == "rollback":
            steps.extend((False, False))

        log = _read(install_log) + _read(cinstall_log)
        if contract == "rollback":
            log += _read(rinstall_log)
        for name in (
            "stable-serve.log",
            "candidate-serve.log",
            "rollback-serve.log",
        ):
            text = _read(work / name)
            if text:
                log += f"\n--- {name} ---\n{text}"
        log += "".join(f"\nproblem: {problem}" for problem in problems)
        log += "".join(f"\nstall: {json.dumps(stall, sort_keys=True)}" for stall in stalls)
        phases = (stable, candidate_phase, rollback)
        if any(phase.entered for phase in phases):
            # Last line on purpose: case_checks only reads the outcome at the end (#1287).
            log += f"\nunsettled: {_settled_count(list(phases))}"
        try:
            _write(output, files, log)
        except OSError:
            return declined
        # Required §7.3 reads must complete on the installed candidate and, for a rollback,
        # on the restored binary. Successful work alone cannot make absent evidence PASS.
        hard = (
            not problems
            and not stalls
            and _settled_count(list(phases)) == 0
            and candidate_phase.evidence
            and (contract != "rollback" or rollback.evidence)
        )
        if contract == "upgrade":
            predicates = [
                stable.started and not record_problems,
                populated and candidate_phase.preserved,
                candidate_phase.started,
                candidate_phase.work_recorded and candidate_phase.evidence,
            ]
        else:
            predicates = [
                stable.started and not record_problems,
                populated and candidate_phase.preserved,
                restore_ok and not rproblems and rollback.preserved,
                rollback.started and not rproblems,
                rollback.work_recorded and rollback.evidence,
            ]
        return {
            "steps": steps,
            "predicates": predicates,
            "hard_invariants": hard,
            "calls_used": 0,
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)
