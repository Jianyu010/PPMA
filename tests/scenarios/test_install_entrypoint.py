"""Offline checks of the stable clean-install entrypoint (#1785).

A stub release stands in for the pre-fetched ``ppma-vX.Y.0`` tree: its ``install.sh`` writes the
``desktop.json`` and ``ppma`` command the real installer writes, and that ``ppma`` serves the
three ``/_local`` reads on loopback. No model, no GitHub and no connection off loopback.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.scenarios import case_checks, install_entrypoint, runner
from tests.scenarios.schema import Case, _read_yaml

REPO = Path(__file__).resolve().parents[2]
CASE_YAML = Path(__file__).parent / "install-clean/cases/linux-stable/case.yaml"
TAG = "ppma-v0.4.0"
SHA = "c" * 40
POLICY = {
    "space": "me",
    "clearances": [{"label": "health", "target": "diet", "level": "limited"}],
    "labels": ["health", "financial", "personal"],
    "pending": [],
}
LINUX_ONLY = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the worker runs the Linux-only case for real"
)

SERVE = """#!/usr/bin/env python3
import http.server, json, sys, time
if sys.argv[1:2] != ["serve"] or {fail!r}:
    sys.exit(3)
port = int(sys.argv[sys.argv.index("--port") + 1])
STATES = {states!r}
FLOW = {flow!r}
FLOW_DELAY = {flow_delay!r}
NULL_AFTER = {null_after!r}
seen = [0]
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        text = None
        if path == "/_local/status":
            if NULL_AFTER is not None and seen[0] >= NULL_AFTER:
                text = "null"
            else:
                text = json.dumps({{"state": STATES[min(seen[0], len(STATES) - 1)]}})
                seen[0] += 1
        elif path == "/_local/ledger":
            text = json.dumps({{"entries": [], "head": 0}})
        elif path == "/_local/feed":
            text = json.dumps({{"items": []}})
        elif path == "/v0/spaces/me/flow" and FLOW is not None:
            time.sleep(FLOW_DELAY)
            text = json.dumps(FLOW)
        self.send_response(200 if text is not None else 404)
        self.end_headers()
        self.wfile.write((text or "{{}}").encode())
    def log_message(self, *args):
        pass
http.server.HTTPServer(("127.0.0.1", port), Handler).serve_forever()
"""

INSTALL = """#!/bin/sh
set -eu
env > "{dump}"
sleep {pause}
[ "{fail}" = no ] || exit 1
mkdir -p "$HOME/.config/ppma" "$HOME/.local/bin"
cp "$PPMA_HANDOVER_SRC/ppma" "$HOME/.local/bin/ppma"
chmod +x "$HOME/.local/bin/ppma"
cat > "$HOME/.config/ppma/desktop.json" <<EOF
{{"ppma": "$HOME/.local/bin/ppma", "install": {{"channel": "{channel}",
  "ref": "$PPMA_HANDOVER_REF", "version": "0.4.0"}}}}
EOF
"""


def _case() -> dict[str, Any]:
    return Case.model_validate(_read_yaml(CASE_YAML)).model_dump(mode="json")


def _release(
    tmp_path: Path,
    *,
    serve_fails: bool = False,
    install_fails: bool = False,
    channel: str = "stable",
    record: dict[str, Any] | None = None,
    states: tuple[str, ...] = ("idle",),
    flow: dict[str, Any] | None = None,
    flow_delay: float = 0.0,
    null_after: int | None = None,
    pause: int = 0,
) -> Path:
    release = tmp_path / "release"
    (release / "src" / "scripts").mkdir(parents=True)
    (release / "src" / "scripts" / "install.sh").write_text(
        INSTALL.format(
            dump=tmp_path / "install-env.txt",
            pause=pause,
            fail="yes" if install_fails else "no",
            channel=channel,
        )
    )
    (release / "src" / "ppma").write_text(
        SERVE.format(
            fail=serve_fails,
            states=list(states),
            flow=flow,
            flow_delay=flow_delay,
            null_after=null_after,
        )
    )
    (release / "release.json").write_text(
        json.dumps(record or {"channel": "stable", "ref": TAG, "sha": SHA})
    )
    return release


@pytest.fixture
def loopback_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any connection off loopback fails the test (the stub server is on 127.0.0.1)."""
    connect = socket.socket.connect

    def guarded(self: socket.socket, address: Any) -> Any:
        if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError(f"the install entrypoint tried to reach {address!r}")
        return connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", guarded)
    monkeypatch.setattr(install_entrypoint, "ON_LINUX", True)
    return


def _context(tmp_path: Path) -> dict[str, Any]:
    return {"platform": "linux", "artifact_dir": str(tmp_path / "evidence")}


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    release: Path | None,
    case: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if release is None:
        monkeypatch.delenv(install_entrypoint.RELEASE_ENV, raising=False)
    else:
        monkeypatch.setenv(install_entrypoint.RELEASE_ENV, str(release))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-live-row-key")
    return install_entrypoint.run_case(case or _case(), _context(tmp_path))


@pytest.mark.usefixtures("loopback_only")
def test_clean_stable_install_that_starts_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    receipt = _run(tmp_path, monkeypatch, _release(tmp_path))
    assert receipt == {"steps": [True], "predicates": [True], "hard_invariants": True,
                       "calls_used": 0}  # fmt: skip
    evidence = tmp_path / "evidence"
    for name in ("ledger.json", "feed.json", "status.json", "log.txt"):
        assert (evidence / name).is_file(), name
    assert json.loads((evidence / "status.json").read_text()) == {"state": "idle"}
    log = (evidence / "log.txt").read_text()
    assert TAG in log
    # The settle outcome case_checks reads (§8.1, #1287) is the log's last line.
    assert log.splitlines()[-1] == "unsettled: 0"
    verdicts = case_checks.assess(evidence)
    assert verdicts.decided["settles"] is True
    assert verdicts.decided["no_errors"] is True


@pytest.mark.usefixtures("loopback_only")
def test_the_flow_policy_the_installed_server_publishes_is_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``flow.json`` is read from the installed server itself, not assumed (#1287)."""
    receipt = _run(tmp_path, monkeypatch, _release(tmp_path, flow=POLICY))
    assert receipt["predicates"] == [True]
    written = json.loads((tmp_path / "evidence" / "flow.json").read_text())
    assert written == POLICY


@pytest.mark.usefixtures("loopback_only")
def test_a_release_without_the_flow_route_still_installs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An older stable release answers 404 there: optional evidence, never a failed install."""
    receipt = _run(tmp_path, monkeypatch, _release(tmp_path))
    assert receipt["predicates"] == [True]
    assert not (tmp_path / "evidence" / "flow.json").exists()


@pytest.mark.usefixtures("loopback_only")
def test_a_flow_read_that_hangs_never_costs_the_attempt_its_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The optional read is bounded, and its failure may not discard the reads that came before.

    A route that is slow to answer used to run on the client's default timeout, past the case's
    budget and the evidence's reserve: the worker killed the child and the attempt lost the three
    §7.3 files it already held (#1908 F1).
    """
    monkeypatch.setattr(install_entrypoint, "FLOW_READ_S", 0.2)
    release = _release(tmp_path, flow=POLICY, flow_delay=2.0)
    receipt = _run(tmp_path, monkeypatch, release)
    assert receipt["predicates"] == [True]
    evidence = tmp_path / "evidence"
    for name in ("ledger.json", "feed.json", "status.json", "log.txt"):
        assert (evidence / name).is_file(), name
    assert not (evidence / "flow.json").exists(), "a read that timed out recorded no policy"


@pytest.mark.usefixtures("loopback_only")
def test_a_status_read_that_answers_no_object_is_a_recorded_barrier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 200 whose body is JSON ``null`` must record an unsettled barrier, not crash (#1902 F1)."""
    monkeypatch.setattr(install_entrypoint, "SETTLE_TIMEOUT_S", 0.4)
    monkeypatch.setattr(install_entrypoint, "POLL_SECONDS", 0.05)
    receipt = _run(tmp_path, monkeypatch, _release(tmp_path, null_after=1))
    assert receipt["predicates"] == [False]
    log = (tmp_path / "evidence" / "log.txt").read_text()
    assert '"state": null' in log, "the stall records the state it could not read"
    assert log.splitlines()[-1] == "unsettled: 1"


@pytest.mark.usefixtures("loopback_only")
def test_a_server_that_never_reaches_idle_is_not_a_started_ppma(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An answered port is not a settled engine: the barrier gives up and the attempt fails."""
    monkeypatch.setattr(install_entrypoint, "SETTLE_TIMEOUT_S", 0.4)
    monkeypatch.setattr(install_entrypoint, "POLL_SECONDS", 0.05)
    receipt = _run(tmp_path, monkeypatch, _release(tmp_path, states=("working",)))
    assert receipt["steps"] == [True]
    assert receipt["predicates"] == [False]
    assert receipt["hard_invariants"] is False, "a server that never settled held nothing"
    evidence = tmp_path / "evidence"
    log = (evidence / "log.txt").read_text()
    assert "stall: " in log
    assert log.splitlines()[-1] == "unsettled: 1"
    assert case_checks.assess(evidence).decided["settles"] is False


@pytest.mark.usefixtures("loopback_only")
def test_a_server_that_settles_after_starting_slowly_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The barrier waits for idle instead of reading the first state and moving on."""
    receipt = _run(tmp_path, monkeypatch, _release(tmp_path, states=("working", "idle")))
    assert receipt["predicates"] == [True]
    log = (tmp_path / "evidence" / "log.txt").read_text()
    assert log.splitlines()[-1] == "unsettled: 0"


@pytest.mark.usefixtures("loopback_only")
def test_the_settle_wait_never_spends_the_evidence_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A case whose budget is spent still reads once: an idle server settles, a busy one is told."""
    spent = _case()
    spent["budget"]["minutes"] = 0.001
    idle = _run(tmp_path / "idle", monkeypatch, _release(tmp_path / "idle"), spent)
    assert idle["predicates"] == [True]
    busy = _case()
    busy["budget"]["minutes"] = 0.001
    release = _release(tmp_path / "busy", states=("working",))
    assert _run(tmp_path / "busy", monkeypatch, release, busy)["predicates"] == [False]
    log = (tmp_path / "busy" / "evidence" / "log.txt").read_text()
    assert log.splitlines()[-1] == "unsettled: 1"


def test_the_installer_window_is_what_the_case_budget_leaves() -> None:
    """``budget.minutes`` decides how long a cold install may take, never a fixed window (#1284)."""
    now = time.monotonic()
    assert install_entrypoint._install_window(now + 600) == pytest.approx(
        600 - install_entrypoint.START_RESERVE_S, abs=1.0
    )
    # A budget the install has already spent leaves the floor, never a negative window: the
    # installer still runs, so a spent budget cannot turn a broken install into a silent timeout.
    assert install_entrypoint._install_window(now) == install_entrypoint.INSTALL_FLOOR_S


@pytest.mark.usefixtures("loopback_only")
def test_a_short_budget_kills_the_installer_at_its_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The window is enforced where the budget leaves it, and the attempt still says so."""
    monkeypatch.setattr(install_entrypoint, "START_RESERVE_S", 10_000.0)
    monkeypatch.setattr(install_entrypoint, "INSTALL_FLOOR_S", 1.0)
    started = time.monotonic()
    receipt = _run(tmp_path, monkeypatch, _release(tmp_path, pause=10))
    assert time.monotonic() - started < 6.0, "the installer was not held to the floor"
    assert receipt == {"steps": [False], "predicates": [False], "hard_invariants": False,
                       "calls_used": 0}  # fmt: skip
    log = (tmp_path / "evidence" / "log.txt").read_text()
    assert "install.sh did not finish within 1 s" in log


def _wait_for_file(path: Path) -> str:
    """The text ``path`` holds, waiting out the shell's own startup rather than racing it."""
    deadline = time.monotonic() + 5.0
    while not path.exists():
        assert time.monotonic() < deadline, f"{path.name} was never written"
        time.sleep(0.05)
    return path.read_text()


def _running(pid: int) -> bool:
    """Whether ``pid`` is live; a zombie ``/proc`` still lists counts as gone (#1284 F3)."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return False
    return bool(fields) and fields[0] != "Z"


@LINUX_ONLY
def test_a_timed_out_installer_takes_its_children_with_it(tmp_path: Path) -> None:
    """The window stops the installer's whole tree, so no ``uv`` outlives it (#1284)."""
    src = tmp_path / "src"
    (src / "scripts").mkdir(parents=True)
    (src / "scripts" / "install.sh").write_text(
        '#!/bin/sh\nsleep 60 &\necho $! > "$CHILD_PID"\nwait\n'
    )
    pid_file = tmp_path / "child.pid"
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(tmp_path / "home"),
        "TMPDIR": str(tmp_path),
        "CHILD_PID": str(pid_file),
    }
    log = tmp_path / "install.log"
    assert install_entrypoint._install(src, TAG, env, log, 1.0) is False
    assert "did not finish within 1 s" in log.read_text()
    child = int(_wait_for_file(pid_file))
    deadline = time.monotonic() + 5.0
    while _running(child):
        assert time.monotonic() < deadline, "the installer's child outlived the window"
        time.sleep(0.05)


@LINUX_ONLY
def test_the_installer_is_not_detached_from_the_workers_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runner ends a timed-out case with ``killpg`` on the worker's group (#1284 F1).

    An installer in a session of its own would survive that kill, so the entrypoint must not ask
    for one; the tree below the installer is stopped by :func:`_stop_installer` instead.
    """
    spawned: dict[str, Any] = {}
    real = install_entrypoint.subprocess.Popen

    def spy(*args: Any, **kwargs: Any) -> Any:
        spawned.update(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(install_entrypoint.subprocess, "Popen", spy)
    src = tmp_path / "src"
    (src / "scripts").mkdir(parents=True)
    (src / "scripts" / "install.sh").write_text("#!/bin/sh\nexit 1\n")
    log = tmp_path / "install.log"
    assert install_entrypoint._install(src, TAG, {"PATH": "/usr/bin:/bin"}, log, 10.0) is False
    assert spawned.get("start_new_session") is not True
    assert spawned.get("process_group") is not True


@pytest.mark.usefixtures("loopback_only")
def test_a_server_that_never_answered_claims_no_settlement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No barrier ran, so the log carries no outcome and case_checks decides nothing from it."""
    receipt = _run(tmp_path, monkeypatch, _release(tmp_path, serve_fails=True))
    # Nothing contradicted the invariants: the barrier never ran, so it reports no outcome and
    # the receipt keeps its predicate-only failure (spec §7.2 keeps that failure retryable).
    assert receipt["hard_invariants"] is True
    log = (tmp_path / "evidence" / "log.txt").read_text()
    assert not any(line.startswith("unsettled: ") for line in log.splitlines())


@pytest.mark.usefixtures("loopback_only")
def test_installer_runs_through_its_hand_over_without_runner_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GH_TOKEN", "ghs_should_never_reach_the_installer")
    _run(tmp_path, monkeypatch, _release(tmp_path))
    seen = dict(
        line.split("=", 1) for line in (tmp_path / "install-env.txt").read_text().splitlines()
        if "=" in line
    )  # fmt: skip
    assert seen["PPMA_HANDOVER_CHANNEL"] == "stable"
    assert seen["PPMA_HANDOVER_REF"] == TAG
    assert seen["PPMA_HANDED_OVER"] == "1"
    assert seen["PPMA_NO_OPEN"] == "1"
    assert seen["HOME"] != os.environ.get("HOME")
    assert "OPENAI_API_KEY" not in seen
    assert "GH_TOKEN" not in seen
    assert not any(key.startswith("PPMA_SCENARIO") for key in seen)


@pytest.mark.usefixtures("loopback_only")
def test_installed_ppma_that_does_not_start_fails_the_predicate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    receipt = _run(tmp_path, monkeypatch, _release(tmp_path, serve_fails=True))
    assert receipt["steps"] == [True]
    assert receipt["predicates"] == [False]
    assert receipt["calls_used"] == 0
    log = (tmp_path / "evidence" / "log.txt").read_text()
    assert "did not start" in log
    # No placeholder observation: nothing the server never answered is written (#1797 F1).
    for name in ("status.json", "ledger.json", "feed.json"):
        assert not (tmp_path / "evidence" / name).exists(), name


@pytest.mark.usefixtures("loopback_only")
def test_failed_installer_fails_the_step(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    receipt = _run(tmp_path, monkeypatch, _release(tmp_path, install_fails=True))
    assert receipt["steps"] == [False]
    assert receipt["predicates"] == [False]
    assert receipt["hard_invariants"] is False
    assert "calls_used" in receipt  # a real failure, not a missing release
    assert (tmp_path / "evidence" / "log.txt").is_file()
    assert not (tmp_path / "evidence" / "status.json").exists()


@pytest.mark.usefixtures("loopback_only")
def test_install_recorded_on_another_channel_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    receipt = _run(tmp_path, monkeypatch, _release(tmp_path, channel="main"))
    assert receipt["predicates"] == [False]
    assert "install.channel is 'main'" in (tmp_path / "evidence" / "log.txt").read_text()


@pytest.mark.usefixtures("loopback_only")
@pytest.mark.parametrize(
    "record",
    [
        None,  # no pre-fetch at all
        {"channel": "nightly", "ref": TAG, "sha": SHA},
        {"channel": "stable", "ref": "ppma-v0.4.2", "sha": SHA},  # a nightly build, not stable
        {"channel": "stable", "ref": "main", "sha": SHA},
        {"channel": "stable", "ref": TAG, "sha": "abc"},
    ],
)
def test_missing_or_wrong_prefetch_is_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record: dict[str, Any] | None
) -> None:
    release = None if record is None else _release(tmp_path, record=record)
    receipt = _run(tmp_path, monkeypatch, release)
    # The decline is explicit and accounts the zero spend: the runner records BLOCKED (#1284).
    assert receipt["calls_used"] == 0
    assert receipt["blocked"].startswith(("PPMA_SCENARIO_STABLE_RELEASE", "no readable", "the pre"))
    assert not (tmp_path / "evidence" / "status.json").exists()


@pytest.mark.usefixtures("loopback_only")
def test_partial_prefetch_without_release_json_is_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = _release(tmp_path)
    (release / "release.json").unlink()
    receipt = _run(tmp_path, monkeypatch, release)
    assert receipt["calls_used"] == 0
    assert receipt["blocked"].startswith("no readable release.json")


def test_other_case_shapes_are_refused(tmp_path: Path) -> None:
    case = _case()
    case["steps"] = [{"install": {"platform": "linux", "channel": "main"}}]
    with pytest.raises(ValueError, match="unsupported install case"):
        install_entrypoint.run_case(case, _context(tmp_path))


def test_case_is_automated_through_this_entrypoint() -> None:
    case = Case.model_validate(_read_yaml(CASE_YAML))
    assert case.implementation == "automated"
    assert case.status == "probation"
    assert case.entrypoint == "tests/scenarios/install_entrypoint.py::run_case"
    assert case.backends == ["any"]  # never selected on the fake row


def _through_runner(tmp_path: Path) -> dict[str, Any]:
    case = Case.model_validate(_read_yaml(CASE_YAML))
    scenario = SimpleNamespace(id="install-clean", hard_invariants="default")
    return runner._case_result(
        REPO, scenario, case, "a" * 64,  # type: ignore[arg-type]  # a stand-in scenario
        agent="openai", model="pinned", backend="openai-compat", platform="linux",
        evidence_dir=tmp_path / "attempt",
    )  # fmt: skip


@LINUX_ONLY
def test_runner_records_missing_prefetch_as_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(install_entrypoint.RELEASE_ENV, raising=False)
    result = _through_runner(tmp_path)
    assert result["state"] == "BLOCKED"
    assert result["reason"].startswith("entrypoint blocked: ")
    assert result["calls_used"] == 0  # a known zero, so the lane's spend stays complete


@LINUX_ONLY
def test_runner_records_startup_failure_as_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(install_entrypoint.RELEASE_ENV, str(_release(tmp_path, serve_fails=True)))
    result = _through_runner(tmp_path)
    assert result["state"] == "FAIL"
    assert result["reason"] == "declared predicate failed"


@LINUX_ONLY
def test_runner_observes_a_pass_and_hands_the_child_no_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(install_entrypoint.RELEASE_ENV, str(_release(tmp_path)))
    monkeypatch.setenv("GH_TOKEN", "ghs_runner_token")
    result = _through_runner(tmp_path)
    assert result["state"] == "OBSERVED_PASS", result
    assert result["calls_used"] == 0
    assert "GH_TOKEN" not in (tmp_path / "install-env.txt").read_text()
