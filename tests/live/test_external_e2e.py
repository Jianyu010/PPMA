"""Opt-in real HTTP service -> real model -> Core commit -> SSE -> outcome smoke take.

Synthetic data only. This is not the health suite's full S1/S2 acceptance, nor a production
mail/calendar connector test. Missing configuration fails when explicitly selected.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest

from ppma_contracts.ids import new_ulid
from scripts.quality_evidence import source_identity

pytestmark = pytest.mark.live


def _setting(name: str) -> str:
    value = os.environ.get(name, "")
    assert value, f"Live E2E requires {name}; unavailable is not a pass"
    return value


def test_real_service_model_and_command_outcome(tmp_path: Path) -> None:
    """Use a disposable backend, actual network calls and a synthetic app-owned outcome."""
    out = Path(".data/ci/live-e2e.json")
    out.unlink(missing_ok=True)  # A failed rerun must not upload an older successful receipt.
    _setting("PPMA_LLM_BASE_URL")
    _setting("PPMA_LLM_API_KEY")
    _setting("PPMA_LLM_MODEL")
    service = _setting("PPMA_LIVE_SERVICE_URL")
    expected_key = _setting("PPMA_LIVE_SERVICE_JSON_KEY")
    parsed = urlsplit(service)
    assert parsed.scheme == "https"
    assert parsed.hostname
    assert not parsed.query
    assert not parsed.username
    deadline = time.monotonic() + 240
    started = time.perf_counter()
    auth = {"Authorization": "Bearer synthetic-e2e-app"}
    nonce = "live-e2e-" + new_ulid()
    with httpx.Client(timeout=15) as remote:
        response = remote.get(service, headers={"User-Agent": "PPMA-live-E2E"})
        assert response.status_code == 200, "Third-party service unavailable"
        assert len(response.content) <= 1_000_000, "Third-party response exceeded budget"
        assert expected_key in response.json(), "Third-party contract changed"
    # Only the synthetic success fact is sent to the model, never the service body.
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    cassette = tmp_path / "cassette.json"
    # Synthetic app policy prior, explicitly declared; never raw model confidence.
    calibration = tmp_path / "calibration.toml"
    calibration.write_text("default = 0.95\n")
    guide = tmp_path / "suite-guide.md"
    guide.write_text(
        "The registered megaentrance app is the user's notification inbox. Answer user "
        "requests about completed service checks with ui.notify targeted at that app. "
        "Use committed service facts; do not invent results or contact other people.\n"
    )
    env = {**os.environ, "PPMA_LLM_TIMEOUT": "60", "NO_PROXY": "127.0.0.1,localhost"}
    command = [
        sys.executable,
        "-m",
        "ppma.cli",
        "serve",
        "--profile",
        "demo",
        "--inference",
        "record",
        "--cassette",
        str(cassette),
        "--port",
        str(port),
        "--settle-timeout",
        "120",
        "--calibration",
        str(calibration),
        "--suite-guide",
        str(guide),
    ]
    with (tmp_path / "backend.log").open("w") as log:
        process = subprocess.Popen(command, env=env, stdout=log, stderr=log)
    entries: list[dict[str, Any]] = []
    try:
        with httpx.Client(base_url=base, headers=auth, timeout=130, trust_env=False) as client:
            while True:
                assert process.poll() is None, "Live backend exited during startup"
                assert time.monotonic() < deadline, "Live E2E wall budget exceeded"
                try:
                    if client.get("/_demo/status", timeout=1).status_code == 200:
                        break
                except httpx.TransportError:
                    time.sleep(0.1)
            response = client.put(
                "/v0/apps/megaentrance/manifest",
                json={
                    "app": "megaentrance",
                    "version": "1.0.0",
                    "display_name": "Synthetic E2E",
                },
            )
            assert response.status_code == 200

            def drain() -> None:
                remaining = deadline - time.monotonic()
                assert remaining > 0, "Live E2E wall budget exhausted before drain"
                # Share one total budget across stages instead of imposing an unrelated
                # 120-second per-stage cutoff that can preempt a still-in-budget take.
                response = client.post(
                    "/_demo/drain",
                    json={"timeout": remaining},
                    timeout=remaining + 1,
                )
                assert response.status_code == 200, (
                    "Live take did not settle within its wall budget"
                )

            def post(type_: str, payload: dict[str, Any], cause: str | None = None) -> None:
                message = {
                    "id": new_ulid(),
                    "kind": "event",
                    "type": type_,
                    "space": "demo",
                    "source": {"app": "megaentrance", "app_version": "1.0.0"},
                    "occurred_at": datetime.now(UTC).isoformat(),
                    "payload": payload,
                }
                if cause:
                    message["causation_id"] = cause
                assert (
                    client.post(
                        "/v0/spaces/demo/messages",
                        json={
                            "messages": [message],
                        },
                    ).status_code
                    == 202
                )

            post(
                "user.correction",
                {"text": f"The external service check succeeded. Marker {nonce}."},
            )
            # Ask about a committed observation, not two racing interactive turns.
            drain()
            post(
                "user.request",
                {"text": "Please notify me whether the external service check succeeded."},
            )
            drain()
            entries = client.get("/_demo/ledger?limit=10000").json()["entries"]
            (tmp_path / "ledger.json").write_text(json.dumps(entries))
            assert not any(e["kind"] == "failure" for e in entries), "Real inference failed"
            assert any(e["kind"] == "memory" and nonce in e.get("text", "") for e in entries)
            issued = [
                e for e in entries if e["kind"] == "command" and e["target"] == "megaentrance"
            ]
            assert issued, "No user-facing command committed"
            seen: set[str] = set()
            with client.stream(
                "GET", "/v0/spaces/demo/stream?app=megaentrance", timeout=10
            ) as stream:
                assert stream.status_code == 200
                for line in stream.iter_lines():
                    if line.startswith("data:"):
                        message = json.loads(line[5:])
                        if message.get("kind") == "command":
                            seen.add(message["id"])
                    if {e["command_id"] for e in issued} <= seen:
                        break
            for item in issued:
                assert item["command_id"] in seen, "Committed command was not delivered over SSE"
                post(
                    "command.outcome",
                    {"status": "executed", "path": "auto", "result": {}},
                    item["command_id"],
                )
            drain()
            entries = client.get("/_demo/ledger?limit=10000").json()["entries"]
            for item in issued:
                assert (
                    sum(
                        e["kind"] == "outcome" and e["command_id"] == item["command_id"]
                        for e in entries
                    )
                    == 1
                ), "Missing or duplicated outcome"
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    records = json.loads(cassette.read_text())["records"]
    assert records
    assert any(r["task"] == "memory.interpret" for r in records)
    assert all(r["response"]["provenance"]["adapter"] == "llm" for r in records)
    tokens = sum(
        r["response"].get("usage", {}).get("input_tokens", 0)
        + r["response"].get("usage", {}).get("output_tokens", 0)
        for r in records
    )
    elapsed = time.perf_counter() - started
    assert elapsed <= 240, "Live E2E wall budget exceeded"
    assert len(records) <= 24, "Live E2E call budget exceeded"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(
            {
                **source_identity(),
                "passed": True,
                "calls": len(records),
                "reported_total_tokens": tokens,
                "elapsed_seconds": elapsed,
                "third_party": parsed.hostname,
                "scope": "synthetic app; read-only real service; real LLM; Core; SSE; outcome",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
