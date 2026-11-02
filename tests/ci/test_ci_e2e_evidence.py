"""Stage-B evidence validates the real lane output without turning gaps into PASS (#988)."""

from __future__ import annotations

import argparse
import http.client
import json
import os
import signal
import urllib.error
import urllib.request
from email.message import Message
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import ci_e2e_evidence as evidence
from scripts.ci_e2e_evidence import (
    INPUT_FILES,
    INPUT_ROOTS,
    SCHEMA,
    _capabilities,
    _drain_tail,
    _new_soak_reports,
    _redact_json,
    _signal_process_group,
    _soak_assertions,
    _write_receipt,
    gateway_problem,
    redact,
    route_problem,
    source_digest,
    verify_current,
)
from tests.soak.checks import CHECKS
from tests.soak.driver import REQUIRED_PHASES

SHA = "a" * 40
FINGERPRINT = "f" * 64


def _source(root: Path) -> None:
    for name in INPUT_FILES:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("input\n", encoding="utf-8")
    for name in INPUT_ROOTS:
        path = root / name / "sentinel.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("VALUE = 1\n", encoding="utf-8")


def _report() -> dict[str, object]:
    return {
        "format": 1,
        "passed": True,
        "run": {
            "git_head": SHA,
            "max_calls": 60,
            "inference": "record",
            "phases": dict.fromkeys(REQUIRED_PHASES, 1.0),
        },
        "checks": [
            {"name": check.__name__, "group": "existing", "ok": True, "details": []}
            for check in CHECKS
        ],
        "metrics": {"model_calls": 12},
    }


def test_source_digest_is_stable_and_changes_with_relevant_input(tmp_path: Path) -> None:
    _source(tmp_path)
    first, missing = source_digest(tmp_path)
    assert first is not None
    assert missing == []
    assert source_digest(tmp_path)[0] == first
    (tmp_path / "tests/soak/sentinel.py").write_text("VALUE = 2\n", encoding="utf-8")
    assert source_digest(tmp_path)[0] != first


def test_missing_locked_source_is_blocked_input(tmp_path: Path) -> None:
    _source(tmp_path)
    (tmp_path / "uv.lock").unlink()
    digest, missing = source_digest(tmp_path)
    assert digest is None
    assert missing == ["uv.lock"]


def test_source_digest_ignores_generated_local_files(tmp_path: Path) -> None:
    """The same commit digests identically in a fresh tarball and a warmed checkout (#988 F32)."""
    _source(tmp_path)
    first, _ = source_digest(tmp_path)
    cache = tmp_path / "src/__pycache__"
    cache.mkdir()
    (cache / "sentinel.cpython-313.pyc").write_bytes(b"compiled")
    (tmp_path / "connectors/leftover.pyc").write_bytes(b"compiled")
    assert source_digest(tmp_path)[0] == first


def test_gateway_probe_turns_a_malformed_reply_into_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``BadStatusLine``/``IncompleteRead`` are ``HTTPException``, not ``OSError`` (#988 F33)."""
    opener = Mock()
    opener.open.side_effect = http.client.BadStatusLine("junk")
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_args: opener)

    problem = gateway_problem("https://gateway.example/v1", api_key="secret", probe=True)

    assert problem == "model gateway probe failed (BadStatusLine)"


def test_plaintext_remote_gateway_is_refused_but_executor_local_relay_is_allowed() -> None:
    assert "must use HTTPS" in (
        gateway_problem("http://gateway.example/v1", api_key="x", probe=False) or ""
    )
    assert gateway_problem("http://127.0.0.1:18081/v1", api_key=None, probe=False) is None
    assert gateway_problem("https://gateway.example/v1", api_key="x", probe=False) is None


def test_remote_gateway_needs_executor_credentials() -> None:
    assert "credentials" in (
        gateway_problem("https://gateway.example/v1", api_key=None, probe=False) or ""
    )


def test_gateway_probe_refuses_redirects_without_forwarding_the_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = Message()
    headers["Location"] = "https://evil.example/capture"
    opener = Mock()
    opener.open.side_effect = urllib.error.HTTPError("api", 302, "Found", headers, None)
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_args: opener)

    problem = gateway_problem("https://gateway.example/v1", api_key="secret", probe=True)

    assert problem == "model gateway probe returned HTTP 302"
    request = opener.open.call_args.args[0]
    assert request.get_header("Authorization") == "Bearer secret"
    assert opener.open.call_count == 1
    assert "must not contain credentials" in (
        gateway_problem("https://user:secret@gateway.example/v1", api_key="x", probe=False) or ""
    )


def test_unavailable_lanes_are_blocked_not_simulated() -> None:
    assert "aggregate" in (route_problem("live-suite", "Linux") or "")
    assert "health-suite" in (route_problem("health-live-smoke", "Linux") or "")
    assert "native Windows" in (route_problem("windows-native", "Linux") or "")
    assert route_problem("synthetic-soak", "Linux") is None
    assert "Linux process-group" in (route_problem("synthetic-soak", "Windows") or "")


def test_a_complete_genuine_soak_report_is_pass_evidence() -> None:
    assertions, problems = _soak_assertions(_report(), sha=SHA, max_calls=60)
    assert problems == []
    assert len(assertions) == len(CHECKS)
    assert all(item["passed"] for item in assertions)


def test_absent_phase_and_incomplete_or_duplicate_checks_are_not_pass() -> None:
    report = _report()
    run = report["run"]
    assert isinstance(run, dict)
    run["phases"] = {REQUIRED_PHASES[0]: 1.0}
    checks = report["checks"]
    assert isinstance(checks, list)
    checks[-1] = checks[0]
    _, problems = _soak_assertions(report, sha=SHA, max_calls=60)
    assert "soak report contains duplicate check IDs" in problems
    assert "soak report has an incomplete or unknown check set" in problems
    assert "soak report has absent or unknown test phases" in problems


def test_malformed_check_name_is_a_validation_problem_not_an_exception() -> None:
    report = _report()
    checks = report["checks"]
    assert isinstance(checks, list)
    assert isinstance(checks[0], dict)
    checks[0]["name"] = []
    _, problems = _soak_assertions(report, sha=SHA, max_calls=60)
    assert "soak report contains malformed check entries" in problems
    assert "soak report has an incomplete or unknown check set" in problems


def test_forged_sha_budget_or_zero_calls_are_not_pass() -> None:
    report = _report()
    run = report["run"]
    metrics = report["metrics"]
    assert isinstance(run, dict)
    assert isinstance(metrics, dict)
    run["git_head"] = "b" * 40
    run["max_calls"] = 61
    metrics["model_calls"] = 0
    _, problems = _soak_assertions(report, sha=SHA, max_calls=60)
    assert "soak report is not bound to the tested commit" in problems
    assert "soak report does not match the authorized call budget" in problems
    assert "soak report has no positive model-call count within the global budget" in problems


def test_changed_sha_or_inputs_make_an_old_pass_stale() -> None:
    receipt = {
        "schema": SCHEMA,
        "result": "PASS",
        "tested_sha": SHA,
        "source_digest": "one",
        "acceptance_fingerprint": FINGERPRINT,
        "issue": 988,
        "route": "offline-check",
    }
    assert verify_current(receipt, sha=SHA, source="one", fingerprint=FINGERPRINT) == "PASS"
    assert verify_current(receipt, sha="b" * 40, source="one", fingerprint=FINGERPRINT) == "STALE"
    assert verify_current(receipt, sha=SHA, source="two", fingerprint=FINGERPRINT) == "STALE"
    assert verify_current(receipt, sha=SHA, source="one", fingerprint="e" * 64) == "STALE"
    assert (
        verify_current(receipt, sha=SHA, source="one", fingerprint=FINGERPRINT, issue=988) == "PASS"
    )
    assert (
        verify_current(
            receipt, sha=SHA, source="one", fingerprint=FINGERPRINT, route="offline-check"
        )
        == "PASS"
    )
    assert (
        verify_current(receipt, sha=SHA, source="one", fingerprint=FINGERPRINT, issue=989)
        == "STALE"
    )
    assert (
        verify_current(
            receipt, sha=SHA, source="one", fingerprint=FINGERPRINT, route="synthetic-soak"
        )
        == "STALE"
    )
    assert (
        verify_current(
            {"schema": "forged", "result": "PASS"},
            sha=SHA,
            source="one",
            fingerprint=FINGERPRINT,
        )
        == "BLOCKED"
    )
    assert (
        verify_current(
            {"schema": SCHEMA, "result": []},
            sha=SHA,
            source="one",
            fingerprint=FINGERPRINT,
        )
        == "BLOCKED"
    )


def test_posix_cancellation_escalates_after_the_direct_child_exits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = Mock()
    process.pid = 123
    process.poll.side_effect = [None, 0]
    process.wait.return_value = 0
    killpg = Mock()
    monkeypatch.setattr(os, "name", "posix")
    monkeypatch.setattr(os, "killpg", killpg, raising=False)
    monkeypatch.setattr(evidence, "KILL_SIGNAL", 9)

    evidence._terminate_process_group(process, signal.SIGTERM)

    assert killpg.call_args_list == [((123, signal.SIGTERM),), ((123, 9),)]
    process.wait.assert_called_once_with(timeout=10)


def test_signal_handler_helper_never_waits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = Mock()
    process.pid = 123
    killpg = Mock()
    monkeypatch.setattr(os, "name", "posix")
    monkeypatch.setattr(os, "killpg", killpg, raising=False)

    _signal_process_group(process, signal.SIGTERM)

    killpg.assert_called_once_with(123, signal.SIGTERM)
    process.wait.assert_not_called()
    process.poll.assert_not_called()


def test_log_drain_retains_only_a_bounded_tail() -> None:
    tail = bytearray()
    errors: list[str] = []
    source = BytesIO(b"a" * 100_000 + b"\n" + b"b" * 100_000 + b"\n" + b"c" * 100_000)

    _drain_tail(source, tail, errors)

    assert errors == []
    assert tail == b"b" * 100_000 + b"\n" + b"c" * 100_000


def test_log_drain_holds_the_lock_while_it_extends_the_tail() -> None:
    """An abandoned drain thread still writes while the main thread snapshots (#988 F25)."""
    tail = bytearray()
    errors: list[str] = []
    entered: list[bool] = []

    class RecordingLock:
        def __enter__(self) -> None:
            entered.append(True)

        def __exit__(self, *_exc: object) -> None:
            return None

    _drain_tail(BytesIO(b"kept\n"), tail, errors, RecordingLock())  # type: ignore[arg-type]

    assert entered  # every write to the tail happens inside the caller's lock
    assert tail == b"kept\n"
    assert errors == []


def test_log_drain_discards_an_oversized_partial_line() -> None:
    tail = bytearray()
    errors: list[str] = []
    source = BytesIO(b"Authorization: Bearer " + b"secret" * 50_000 + b"\nkept\n")

    _drain_tail(source, tail, errors)

    assert errors == []
    assert tail == b"kept\n"


def test_soak_report_selection_excludes_cassette_and_partial_files(tmp_path: Path) -> None:
    report = tmp_path / "soak-20261021.json"
    cassette = tmp_path / "soak-20261021.cassette.json"
    partial = tmp_path / "soak-20261021.json.partial"
    redacted = tmp_path / "soak-report.redacted.json"
    for path in (report, cassette, partial, redacted):
        path.write_text("{}", encoding="utf-8")
    assert _new_soak_reports(tmp_path, set()) == [report]


def test_redacted_log_removes_common_credentials_and_is_bounded() -> None:
    clean = redact(
        "x" * 210_000
        + "\nAuthorization: Bearer topsecret\napi_key=abc\n"
        + "Authorization: token legacyscheme\n"
        + "Authorization: Digest digestsecret remains\n"
        + "{'Authorization': 'Bearer quotedsecret', \"api_key\": \"jsonsecret\"}\n"
        + "https://example.test/v1?token=querysecret&safe=yes\n"
        + "https://name:password@example.test/v1\n"
        + "PRIVATE_KEY=privatekeysecret\nAWS_SECRET_ACCESS_KEY=awssecretvalue\n"
        + "postgres://user:pgpassword@db.test/app\n"
        + 'password="space secret here"\n'
        + 'env="API_KEY=innerapikey"\n'
        + "detail='password=innerpassword'\n"
        + 'note="https://host.test/v1?token=innerquery"\n'
        + "env=OPENAI_API_KEY=nestedapikey\n"
        + "url=https://host.test/v1?token=nestedquery\n"
        + "detail='password=\"nestedpassword\"'\n"
        + 'json={"env": "API_KEY=\\"escapedapikey\\""}\n'
        + 'doc={"headers": "{\\"Authorization\\": \\"Bearer escapedheader\\"}"}\n'
        + 'doc={"headers": "{\\"api_key\\": \\"escapedjsonkey\\"}"}\n'
        + repr('{"headers": "{\\"Authorization\\": \\"Bearer reprsecret\\"}"}')
        + "\n"
        + repr('{"headers": "{\\"api_key\\": \\"reprjsonkey\\"}"}')
        + "\n"
        + "tokenizer=kept monkey=banana label='two words'\n"
    )
    assert "reprsecret" not in clean
    assert "reprjsonkey" not in clean
    assert "escapedheader" not in clean
    assert "escapedjsonkey" not in clean
    assert "nestedapikey" not in clean
    assert "nestedquery" not in clean
    assert "nestedpassword" not in clean
    assert "escapedapikey" not in clean
    assert "innerapikey" not in clean
    assert "innerpassword" not in clean
    assert "innerquery" not in clean
    assert "label='two words'" in clean  # a non-sensitive quoted value is left readable
    assert "space secret" not in clean
    assert "privatekeysecret" not in clean
    assert "awssecretvalue" not in clean
    assert "pgpassword" not in clean
    assert "tokenizer=kept" in clean
    assert "monkey=banana" in clean
    assert "topsecret" not in clean
    assert "legacyscheme" not in clean
    assert "digestsecret" not in clean
    assert "api_key=abc" not in clean
    assert "quotedsecret" not in clean
    assert "jsonsecret" not in clean
    assert "querysecret" not in clean
    assert "name:password" not in clean
    assert len(clean) == 200_000


def test_quoted_values_ending_in_an_escaped_backslash_are_redacted() -> None:
    clean = redact('password="abc\\\\"\napi_key="tail\\\\"\n')
    assert "abc" not in clean
    assert "tail" not in clean
    assert clean.count("[REDACTED]") == 2


def test_an_early_non_sensitive_pair_does_not_swallow_a_later_credential() -> None:
    """A greedy value ran to the last quote on the line and hid the later pair (#988 F34)."""
    clean = redact(
        '{"model": "gpt", "api_key": "swallowed"}\n'
        'host="x" password="hunter2"\n'
        "{'host': 'localhost', 'password': 'hunter3'}\n"
        'note="hello" password="hunter4"\n'
    )
    assert "swallowed" not in clean
    assert "hunter2" not in clean
    assert "hunter3" not in clean
    assert "hunter4" not in clean
    assert '"model": "gpt"' in clean


def test_a_credential_after_three_other_pairs_is_still_redacted() -> None:
    """The recursion cap must not decide whether a later credential is published (#988 F34)."""
    clean = redact('{"timestamp":"t","level":"info","service":"x","api_key":"sk-live"}')
    assert "sk-live" not in clean
    assert '"timestamp":"t"' in clean


def test_unquoted_and_pem_sensitive_values_are_redacted_whole() -> None:
    """An unquoted value with spaces and a private-key body are not one token (#988 F35)."""
    # Built at run time: a literal marker would be read as a real key by the secrets scanner.
    begin = "-----BEGIN " + "RSA PRIVATE KEY-----"
    end = "-----END " + "RSA PRIVATE KEY-----"
    clean = redact(
        "DB_PASSWORD=correct horse battery staple\n"
        "kept=line\n"
        "before\n"
        f"{begin}\nMIIEbodyline\n{end}\nafter\n"
    )
    for leaked in ("horse", "battery", "MIIEbodyline", begin):
        assert leaked not in clean
    assert "kept=line" in clean
    assert "before" in clean
    assert "after" in clean


def test_an_unterminated_private_key_block_is_redacted_to_the_end() -> None:
    begin = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"
    clean = redact(f"{begin}\nbodysecret\n")
    assert "bodysecret" not in clean
    assert begin not in clean


def test_a_sensitive_key_with_no_value_does_not_swallow_the_next_line() -> None:
    """A blank line separates the pair from unrelated output (#988 F36)."""
    clean = redact("token:\n\nINFO ledger opened\nkept=line\n")
    assert "INFO ledger opened" in clean
    assert "kept=line" in clean
    assert clean.count("\n") == 4


def test_a_sensitive_value_on_the_next_line_is_redacted() -> None:
    """A value that starts on the following line must not be published (#988 F37)."""
    clean = redact('password:\n"hunter2"\napi_key:\n  hunter3\ntoken:\nhunter4\n')
    assert "hunter2" not in clean
    assert "hunter3" not in clean
    assert "hunter4" not in clean


def test_run_together_and_environment_credential_names_are_redacted() -> None:
    clean = redact(
        "DB_PASS=dbsecret PGPASSWORD=pgsecret PASSWD=passwdsecret MYSQL_PWD=mysqlsecret "
        "PASSPHRASE=phrasesecret AWS_ACCESS_KEY_ID=akiasecret accessKeyId=camelsecret\n"
        "monkey=banana tokenizer=kept\n"
    )
    for secret in (
        "dbsecret",
        "pgsecret",
        "passwdsecret",
        "mysqlsecret",
        "phrasesecret",
        "akiasecret",
        "camelsecret",
    ):
        assert secret not in clean
    assert "monkey=banana" in clean
    assert "tokenizer=kept" in clean


def test_tuple_list_and_bare_bearer_credentials_are_redacted() -> None:
    clean = redact(
        "('Authorization', 'Bearer tuplesecret')\n"
        "['api_key', 'listsecret']\n"
        "sent Bearer baresecret123 to host\n"
    )
    assert "tuplesecret" not in clean
    assert "listsecret" not in clean
    assert "baresecret123" not in clean


def test_structured_environment_credential_keys_are_redacted() -> None:
    clean = _redact_json(
        {
            "DB_PASS": "dbsecret",
            "PGPASSWORD": "pgsecret",
            "AWS_ACCESS_KEY_ID": "akiasecret",
            "accessKeyId": "camelsecret",
            "host_id": "kept",
        }
    )
    assert clean == {
        "DB_PASS": "[REDACTED]",
        "PGPASSWORD": "[REDACTED]",
        "AWS_ACCESS_KEY_ID": "[REDACTED]",
        "accessKeyId": "[REDACTED]",
        "host_id": "kept",
    }


def test_report_details_are_redacted_before_publication() -> None:
    report = {
        "checks": [{"details": ["Authorization: Bearer reportsecret"]}],
        "headers": {"Authorization": "Bearer structuredsecret"},
        "api_key": "jsonsecret",
        "nested": [
            {"password": "personal"},
            {"id_token": "idsecret"},
            {"auth-token": "authsecret"},
            {"sessionToken": "sessionsecret"},
            {"client_secret": "clientsecret"},
            {"private_key": "privatesecret"},
            {"cookie": "cookiesecret"},
            {"credentials": "credentialsecret"},
            {"apikey": "apikeysecret"},
            {"auth": "authvaluesecret"},
            {"proxy-authorization": "proxysecret"},
            {"auth_header": "authheadersecret"},
            {"token_value": "tokenvaluesecret"},
            {"password_hash": "passwordhashsecret"},
            {"secrets": "pluralsecret"},
            {"tokens": "tokenssecret"},
            {"tokenizer": "tokenizerkept"},
        ],
    }
    clean = _redact_json(report)
    published = json.dumps(clean)
    assert "reportsecret" not in published
    assert "structuredsecret" not in published
    assert "jsonsecret" not in published
    assert "personal" not in published
    assert "idsecret" not in published
    assert "authsecret" not in published
    assert "sessionsecret" not in published
    assert "clientsecret" not in published
    assert "privatesecret" not in published
    assert "cookiesecret" not in published
    assert "credentialsecret" not in published
    assert "apikeysecret" not in published
    assert "authvaluesecret" not in published
    assert "proxysecret" not in published
    assert "authheadersecret" not in published
    assert "tokenvaluesecret" not in published
    assert "passwordhashsecret" not in published
    assert "pluralsecret" not in published
    assert "tokenssecret" not in published
    assert "tokenizerkept" in published
    assert "[REDACTED]" in published


def test_receipt_shape_is_json_serializable() -> None:
    item = {"schema": SCHEMA, "result": "NOT_RUN", "tested_sha": SHA, "source_digest": None}
    assert json.loads(json.dumps(item))["result"] == "NOT_RUN"


PROBE = {
    "schema": "ppma-executor-capability-v1",
    "platform": "linux",
    "session": "headless",
    "display": False,
    "method": "no x11 or wayland session in the environment",
    "probed_at": "2026-11-02T09:00:00+00:00",
}


def receipt_args(tmp_path: Path, capabilities: Path | None) -> argparse.Namespace:
    return argparse.Namespace(
        root=tmp_path,
        artifact=tmp_path,
        receipt=tmp_path / "receipt.json",
        issue=1288,
        route="offline-check",
        sha=SHA,
        acceptance_fingerprint=FINGERPRINT,
        runner_name="ppma-gate",
        runner_os="linux",
        runner_arch="X64",
        runner_environment="self-hosted",
        workflow_url="https://example.invalid/ppma/actions/runs/0",
        max_calls=0,
        timeout_seconds=3600,
        # ``main`` projects the file into the record before the routed run starts (review F3).
        capabilities=_capabilities(capabilities),
    )


def write_receipt(tmp_path: Path, capabilities: Path | None) -> dict[str, Any]:
    return _write_receipt(
        receipt_args(tmp_path, capabilities),
        result="PASS",
        reason="make check passed",
        source=None,
        assertions=[],
        report=None,
        log=None,
        exit_code=0,
    )


def test_the_receipt_carries_the_executor_probe_projected_onto_its_known_keys(
    tmp_path: Path,
) -> None:
    """#1288: the row's session is proved by the executor's probe, not by the route's name."""
    probe = tmp_path / "capabilities.json"
    probe.write_text(json.dumps({**PROBE, "trusted": True, "notes": "x" * 500}), encoding="utf-8")
    receipt = write_receipt(tmp_path, probe)
    # Only the six known keys survive the projection; anything else never reaches the receipt.
    assert receipt["capabilities"] == PROBE
    on_disk = json.loads((tmp_path / "receipt.json").read_text(encoding="utf-8"))
    assert on_disk["capabilities"] == PROBE
    assert "trusted" not in json.dumps(on_disk["capabilities"])


@pytest.mark.parametrize(
    ("github_os", "expected"),
    [("Linux", "linux"), ("macOS", "macos"), ("Windows", "windows")],
)
def test_the_receipt_records_the_platform_the_matrix_compares(
    tmp_path: Path, github_os: str, expected: str
) -> None:
    """#1288: a real receipt said ``Linux`` while every row says ``linux``, so none proved a row."""
    probe = tmp_path / "capabilities.json"
    probe.write_text(json.dumps({**PROBE, "platform": expected}), encoding="utf-8")
    args = receipt_args(tmp_path, probe)
    args.runner_os = github_os
    receipt = _write_receipt(
        args,
        result="PASS",
        reason="make check passed",
        source=None,
        assertions=[],
        report=None,
        log=None,
        exit_code=0,
    )
    assert receipt["runner"]["os"] == expected
    # The probe beside it already speaks that vocabulary; one receipt cannot carry two spellings.
    assert receipt["runner"]["os"] == receipt["capabilities"]["platform"]
    assert evidence.platform_name(github_os) == expected


@pytest.mark.parametrize(
    ("github_os", "runtime_platform", "expected"),
    [("Linux", "linux", "linux"), ("macOS", "darwin", "macos"), ("Windows", "win32", "windows")],
)
def test_real_probe_platform_dispatch_agrees_with_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    github_os: str,
    runtime_platform: str,
    expected: str,
) -> None:
    """Exercise the actual capability probe dispatch, not a fabricated platform JSON (#1284 F2)."""
    from scripts import ci_capability_probe as probe_module

    # Substitute only the hardware-specific session check: inspect() must still
    # map sys.platform to the correct platform vocabulary on all three OSes.
    monkeypatch.setattr(probe_module.sys, "platform", runtime_platform)
    probe_name = {"linux": "_linux", "darwin": "_macos", "win32": "_windows"}[runtime_platform]
    monkeypatch.setattr(
        probe_module,
        probe_name,
        lambda: probe_module.Machine(expected, False, "test headless session"),
    )
    observed = probe_module.capability()
    assert observed["platform"] == expected

    path = tmp_path / "actual-probe.json"
    path.write_text(json.dumps(observed), encoding="utf-8")
    args = receipt_args(tmp_path, path)
    args.runner_os = github_os
    receipt = _write_receipt(
        args,
        result="PASS",
        reason="offline assertions passed",
        source=None,
        assertions=[],
        report=None,
        log=None,
        exit_code=0,
    )
    assert receipt["runner"]["os"] == receipt["capabilities"]["platform"] == expected


def test_an_absent_malformed_or_partial_probe_is_dropped_not_guessed(tmp_path: Path) -> None:
    assert _capabilities(None) is None
    assert _capabilities(tmp_path / "absent.json") is None
    listed = tmp_path / "list.json"
    listed.write_text("[1, 2, 3]", encoding="utf-8")
    assert _capabilities(listed) is None
    empty = tmp_path / "empty.json"
    empty.write_text("{}", encoding="utf-8")
    assert _capabilities(empty) is None
    partial = tmp_path / "partial.json"
    partial.write_text(json.dumps({k: v for k, v in PROBE.items() if k != "probed_at"}), "utf-8")
    assert _capabilities(partial) is None
    wrong_type = tmp_path / "wrong.json"
    wrong_type.write_text(json.dumps({**PROBE, "display": "false"}), encoding="utf-8")
    assert _capabilities(wrong_type) is None
    # A value past its documented bound is a forged or foreign record, not one to truncate.
    oversized = tmp_path / "oversized.json"
    oversized.write_text(json.dumps({**PROBE, "method": "a" * 5000}), encoding="utf-8")
    assert _capabilities(oversized) is None
    # The receipt still carries the key, so the matrix sees "no probe" instead of a missing field.
    assert write_receipt(tmp_path, None)["capabilities"] is None
