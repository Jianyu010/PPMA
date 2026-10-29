"""The link step's entrypoint links a real native App and proves its fact (#1785), offline."""

import json
import logging
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
import yaml  # type: ignore[import-untyped]  # PyYAML has no type stubs.

from scripts import conformance_linking
from tests.scenarios import case_checks, link_entrypoint, runner
from tests.scenarios.schema import Case, Scenario

CASE = Path(__file__).parent / "linking-native-app" / "cases" / "native-sender" / "case.yaml"
FAKE_ROW = {"backend": "fake", "agent": "fake", "model": "fake", "platform": "linux"}


def _case() -> dict[str, Any]:
    loaded = yaml.safe_load(CASE.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _through_runner(tmp_path: Path, receipt: dict[str, Any]) -> dict[str, Any]:
    """What the runner records for ``receipt``, as the isolated worker would hand it back."""

    class Reaped:
        pid = 4321

        def wait(self, timeout: int | None = None) -> int:
            return 0

        def poll(self) -> int:
            return 0

    def launch(*args: Any, **kwargs: Any) -> Reaped:
        Path(args[0][-1]).write_text(json.dumps(receipt), encoding="utf-8")
        return Reaped()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(subprocess, "Popen", launch)
        return runner._case_result(
            tmp_path,
            cast(Scenario, SimpleNamespace(id="linking-native-app")),
            Case.model_validate(_case()),
            "a" * 64,
            agent="openai",
            model="synthetic-model",
            backend="openai-compat",
            platform="linux",
        )


def test_a_linked_native_app_note_lands_in_the_ledger(tmp_path: Path) -> None:
    """The real flow on the fake row: link, connected, the App's note in the ledger, evidence."""
    evidence = tmp_path / "attempt"
    receipt = link_entrypoint.run_case(_case(), {**FAKE_ROW, "artifact_dir": str(evidence)})
    assert receipt == {
        "steps": [True, True],
        "predicates": [True],
        "hard_invariants": True,
        "calls_used": 0,
    }
    ledger = json.loads((evidence / "ledger.json").read_text(encoding="utf-8"))["entries"]
    assert any(
        entry.get("kind") == "event"
        and entry.get("type") == "fake.note"
        and entry.get("source_app") == "fake"
        for entry in ledger
    )
    assert "link: connected" in (evidence / "log.txt").read_text(encoding="utf-8")
    policy = json.loads((evidence / "flow.json").read_text(encoding="utf-8"))
    assert policy["space"] == "me", "the flow policy the attempt's own PPMA published (#1287)"
    d9, _ = runner._d9_attempt(
        cast(Scenario, SimpleNamespace(id="linking-native-app")), evidence, secrets=()
    )
    assert "missing" not in d9, "all four spec §7.3 files are written"


def test_a_refused_link_fails_the_attempt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PPMA refuses an address no App advertised; the step and the predicate fail, not pass."""
    linked = link_entrypoint._link

    def elsewhere(owner: httpx.Client, address: str, app_id: str, deadline: float) -> bool:
        return linked(owner, "http://127.0.0.1:9", app_id, deadline)

    monkeypatch.setattr(link_entrypoint, "_link", elsewhere)
    evidence = tmp_path / "attempt"
    receipt = link_entrypoint.run_case(_case(), {**FAKE_ROW, "artifact_dir": str(evidence)})
    assert receipt["steps"] == [False, False]
    assert receipt["predicates"] == [False]
    assert "refused or never connected" in (evidence / "log.txt").read_text(encoding="utf-8")
    result = _through_runner(tmp_path / "runner", receipt)
    assert (result["state"], result["reason"]) == ("FAIL", "declared step failed")


@pytest.mark.parametrize(
    "evidence",
    [
        None,
        # A live row whose status carries no engine call count: the cost is unknown.
        {"ledger.json": {"head": 0, "entries": []}, "status.json": {}, "feed.json": []},
    ],
    ids=["unreadable-reads", "no-call-count"],
)
def test_missing_evidence_blocks_the_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, evidence: dict[str, Any] | None
) -> None:
    """Without the reads or the call count nothing was proven either way: BLOCKED, not a verdict."""

    def attempt(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"steps": [True, True], "evidence": evidence, "live": True, "budget": 8}

    monkeypatch.setattr(link_entrypoint, "_attempt", attempt)
    receipt = link_entrypoint.run_case(
        _case(), {**FAKE_ROW, "backend": "openai-compat", "artifact_dir": str(tmp_path / "a")}
    )
    assert "calls_used" not in receipt
    result = _through_runner(tmp_path / "runner", receipt)
    assert result["state"] == "BLOCKED"
    assert result["reason"] == (
        f"{runner.REFUSED}: the reviewed form has four or five fields; this receipt names 3"
    )


def test_a_live_row_over_its_call_budget_costs_its_sample(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cap refused an ask: the case's own budget ended the attempt, not a §7.2 invariant."""
    status = {"inference": {"cap": {"max_calls": 8, "sent": 8, "refused": 1}}}

    def attempt(*args: Any, **kwargs: Any) -> dict[str, Any]:
        evidence = {"ledger.json": {"entries": []}, "status.json": status, "feed.json": []}
        return {
            "steps": [True, True],
            "evidence": evidence,
            "live": True,
            "budget": 8,
            "settle": {"settled": True, "stalls": []},
        }

    monkeypatch.setattr(link_entrypoint, "_attempt", attempt)
    receipt = link_entrypoint.run_case(
        _case(), {**FAKE_ROW, "backend": "openai-compat", "artifact_dir": str(tmp_path / "a")}
    )
    assert receipt["calls_used"] == 8
    assert receipt["hard_invariants"] is True
    assert receipt["failure_code"] == "model_call_refused"
    result = _through_runner(tmp_path / "runner", receipt)
    assert (result["state"], result["reason"]) == ("FAIL", "declared call budget exhausted")
    assert "hard_invariant_failed" not in result


@pytest.mark.parametrize(
    "change",
    [
        {
            "steps": [
                {"event": {"app": "native_app", "type": "fake.note", "payload": {"text": "x"}}}
            ]
        },
        {"setup": {"apps": [{"id": "native_app", "native": False}]}},
        {
            "steps": [
                {"link": {"app": "native_app"}},
                {"event": {"app": "native_app", "type": "fake.weight", "payload": {"text": "x"}}},
            ]
        },
    ],
    ids=["no-link-first", "not-native", "not-a-note"],
)
def test_an_unsupported_case_shape_is_refused(change: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"link case|native stand-in"):
        link_entrypoint._contract({**_case(), **change})


def test_an_app_that_never_serves_fails_with_its_evidence_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A step cut short by an error is a FAIL with evidence and log, not a crashed worker."""

    def silent(env: dict[str, str], root: Path, log: Any, flags: int, app_id: str) -> None:
        log.write(b"The native test App did not serve on any free port.\n")

    monkeypatch.setattr(conformance_linking, "start_native_app", silent)
    evidence = tmp_path / "attempt"
    receipt = link_entrypoint.run_case(_case(), {**FAKE_ROW, "artifact_dir": str(evidence)})
    assert receipt["steps"] == [False, False]
    assert receipt["predicates"] == [False]
    log = (evidence / "log.txt").read_text(encoding="utf-8")
    assert "did not serve on any free port" in log
    assert "attempt stopped: RuntimeError" in log
    assert all((evidence / name).is_file() for name in ("ledger.json", "status.json", "feed.json"))
    result = _through_runner(tmp_path / "runner", receipt)
    assert (result["state"], result["reason"]) == ("FAIL", "declared step failed")


def test_a_settle_cut_short_is_never_a_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every step answered, then a transport error during the settle: the attempt fails."""

    def broken(*args: Any, **kwargs: Any) -> None:
        raise httpx.ReadTimeout("settle")

    monkeypatch.setattr(link_entrypoint, "_settle", broken)
    evidence = tmp_path / "attempt"
    receipt = link_entrypoint.run_case(_case(), {**FAKE_ROW, "artifact_dir": str(evidence)})
    assert receipt["steps"] == [True, False]
    assert "attempt stopped: ReadTimeout" in (evidence / "log.txt").read_text(encoding="utf-8")


def test_a_settled_attempt_records_its_barrier(tmp_path: Path) -> None:
    """The fake row settles: the log's last line is the outcome case_checks reads (§8.1, #1287)."""
    evidence = tmp_path / "attempt"
    receipt = link_entrypoint.run_case(_case(), {**FAKE_ROW, "artifact_dir": str(evidence)})
    log = (evidence / "log.txt").read_text(encoding="utf-8")
    assert log.splitlines()[-1] == "unsettled: 0"
    assert "link: settle reached" in log
    verdicts = case_checks.assess(evidence)
    assert verdicts.decided["settles"] is True
    assert verdicts.decided["no_errors"] is True
    assert (evidence / "flow.json").is_file(), "the link attempt recorded its own policy"
    assert verdicts.decided["flow_policy"] is True
    # Losing optional policy evidence must not silently become a green invariant (#1287).
    (evidence / "flow.json").unlink()
    assert "flow_policy" in case_checks.assess(evidence).unverified
    assert receipt["hard_invariants"] is True


def test_a_barrier_that_gives_up_is_recorded_never_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deadline that runs out with PPMA never idle is an unsettled barrier, not a settlement."""

    def stalled(*args: Any, **kwargs: Any) -> tuple[bool, list[dict[str, Any]]]:
        return False, [{"phase": "fake.note", "state": "working", "seconds": 140.0}]

    monkeypatch.setattr(link_entrypoint, "_settle", stalled)
    evidence = tmp_path / "attempt"
    receipt = link_entrypoint.run_case(_case(), {**FAKE_ROW, "artifact_dir": str(evidence)})
    log = (evidence / "log.txt").read_text(encoding="utf-8")
    assert "stall: " in log
    assert log.splitlines()[-1] == "unsettled: 1"
    assert receipt["hard_invariants"] is False
    assert case_checks.assess(evidence).decided["settles"] is False


def test_a_stall_that_recovered_is_still_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Progress after a stall does not undo it: `checks.no_stall` fails `settles` on any stall."""

    def recovered(*args: Any, **kwargs: Any) -> tuple[bool, list[dict[str, Any]]]:
        return True, [{"phase": "fake.note", "state": "working", "seconds": 140.0}]

    monkeypatch.setattr(link_entrypoint, "_settle", recovered)
    evidence = tmp_path / "attempt"
    receipt = link_entrypoint.run_case(_case(), {**FAKE_ROW, "artifact_dir": str(evidence)})
    log = (evidence / "log.txt").read_text(encoding="utf-8")
    assert "stall: " in log
    assert log.splitlines()[-1] == "unsettled: 0"
    # The receipt and the artifact agree: neither calls a barrier that stalled settled (#1287 F6).
    assert receipt["hard_invariants"] is False
    verdicts = case_checks.assess(evidence)
    assert verdicts.decided["settles"] is False, "a stall is never a settled barrier"


def test_an_attempt_that_never_reached_its_barrier_claims_no_settlement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed step means no barrier ran: the log ends without an outcome, so nothing decides."""
    monkeypatch.setattr(link_entrypoint, "_link", lambda *args, **kwargs: False)
    evidence = tmp_path / "attempt"
    link_entrypoint.run_case(_case(), {**FAKE_ROW, "artifact_dir": str(evidence)})
    log = (evidence / "log.txt").read_text(encoding="utf-8")
    assert not any(line.startswith("unsettled: ") for line in log.splitlines())
    assert "settles" in case_checks.assess(evidence).unverified


def test_an_error_line_from_the_attempt_fails_no_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PPMA's own ERROR record is evidence, not noise the entrypoint drops (#1287)."""
    logger = logging.getLogger("ppma.runtime.synthetic")
    original = link_entrypoint._settle

    def with_error(*args: Any, **kwargs: Any) -> tuple[bool, list[dict[str, Any]]]:
        logger.error("synthetic failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(link_entrypoint, "_settle", with_error)
    evidence = tmp_path / "attempt"
    receipt = link_entrypoint.run_case(_case(), {**FAKE_ROW, "artifact_dir": str(evidence)})
    log = (evidence / "log.txt").read_text(encoding="utf-8")
    assert "error: ppma.runtime.synthetic ERROR: synthetic failure" in log
    verdicts = case_checks.assess(evidence)
    assert verdicts.decided["no_errors"] is False
    assert verdicts.decided["settles"] is True
    assert receipt["hard_invariants"] is True
