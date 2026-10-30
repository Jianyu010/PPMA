"""Strictly offline schema-probe decisions for the Weekly CAS preflight (#1284)."""

from __future__ import annotations

import json
from email.message import Message
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import pytest

from scripts.ci_cadence_pointer_probe import QUERY, _query, assess, main

REPO = "Jianyu010/PPMA"


def good() -> dict[str, object]:
    return {
        "data": {
            "repository": {"id": "R_kgDONeWJbw", "nameWithOwner": REPO},
            "__schema": {
                "mutationType": {"fields": [{"name": "updateRefs"}, {"name": "updateRef"}]}
            },
            "updateRefsInput": {
                "kind": "INPUT_OBJECT",
                "inputFields": [{"name": "repositoryId"}, {"name": "refUpdates"}],
            },
            "refUpdate": {
                "kind": "INPUT_OBJECT",
                "inputFields": [
                    {"name": "name"},
                    {"name": "beforeOid"},
                    {"name": "afterOid"},
                    {"name": "force"},
                ],
            },
        }
    }


def test_valid_shape_is_only_observed_not_authorized() -> None:
    with patch("urllib.request.urlopen", side_effect=AssertionError("network forbidden")):
        report = assess(good(), repo=REPO)
    assert report["state"] == "SCHEMA_OBSERVED"
    assert report["write_permission"] == "NOT_PROBED"
    assert report["pointer_cas"] == "NOT_AUTHORIZED"
    assert report["stable_release"] == "NOT_AUTHORIZED"
    assert "mutation(" not in QUERY


@pytest.mark.parametrize("broken", ["errors", "repository", "mutation", "input", "ref"])
def test_missing_or_mismatched_schema_blocks(broken: str) -> None:
    response = good()
    data = response["data"]
    assert isinstance(data, dict)
    if broken == "errors":
        response["errors"] = [{"message": "sensitive remote error"}]
    elif broken == "repository":
        data["repository"] = {"id": "R_wrong", "nameWithOwner": "other/repo"}
    elif broken == "mutation":
        data["__schema"] = {"mutationType": {"fields": [{"name": "updateRef"}]}}
    elif broken == "input":
        data["updateRefsInput"] = {"kind": "INPUT_OBJECT", "inputFields": []}
    else:
        data["refUpdate"] = {"kind": "INPUT_OBJECT", "inputFields": []}
    report = assess(response, repo=REPO)
    assert report["state"] == "BLOCKED"
    assert report["write_permission"] == "NOT_PROBED"
    assert report["pointer_cas"] == "NOT_AUTHORIZED"
    assert "sensitive remote error" not in json.dumps(report)


@pytest.mark.parametrize("bad", [None, {}, {"data": None}, {"data": {"repository": []}}])
def test_malformed_or_partial_response_blocks(bad: object) -> None:
    assert assess(bad, repo=REPO)["state"] == "BLOCKED"


def test_cli_transport_failure_writes_redacted_blocked_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "probe.json"
    monkeypatch.setenv("GITHUB_TOKEN", "secret-must-not-appear")
    monkeypatch.setattr("sys.argv", ["probe", "--repo", REPO, "--out", str(out)])
    with patch(
        "scripts.ci_cadence_pointer_probe._query",
        side_effect=OSError("secret-must-not-appear"),
    ):
        assert main() == 1
    body = out.read_text(encoding="utf-8")
    assert "secret-must-not-appear" not in body
    assert json.loads(body)["state"] == "BLOCKED"


def test_query_uses_runner_graphql_endpoint_without_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_GRAPHQL_URL", "https://github.example.com/api/graphql")
    with patch("urllib.request.urlopen") as urlopen:
        urlopen.return_value.__enter__.return_value.read.return_value = json.dumps(good()).encode(
            "utf-8"
        )
        assert _query("synthetic-token", REPO) == good()
        request = urlopen.call_args.args[0]
        assert request.full_url == "https://github.example.com/api/graphql"
        assert request.get_method() == "POST"


def test_http_error_closes_response_and_redacts_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = tmp_path / "http-error.json"
    body = BytesIO(b"secret-must-not-appear")
    error = HTTPError("https://api.github.com/graphql", 403, "denied", Message(), body)
    monkeypatch.setenv("GITHUB_TOKEN", "secret-must-not-appear")
    monkeypatch.setattr("sys.argv", ["probe", "--repo", REPO, "--out", str(out)])
    with patch("scripts.ci_cadence_pointer_probe._query", side_effect=error):
        assert main() == 1
    assert body.closed
    receipt = out.read_text(encoding="utf-8")
    assert "secret-must-not-appear" not in receipt
    assert json.loads(receipt)["state"] == "BLOCKED"
