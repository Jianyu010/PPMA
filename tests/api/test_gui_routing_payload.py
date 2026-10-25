"""The card's own keys: every field the routing card reads is a field this server serves.

`src/ppma/api/gui_assets/js/local.js` renders the engine-preference card from ``GET
/_local/routing``, and the install row from the job the install endpoints return. Both halves are a
seam between Python and JavaScript that no test crossed: the JavaScript tests render against a
hand-written stub, and the Python tests assert the model. A field renamed on one side and not the
other renders ``undefined`` on the card and passes both suites - a silently blank row rather than a
failure, which is the expensive kind, because nothing tells the owner the sentence is missing.

So these two tests take the key list from the consumer rather than from the model. The JavaScript
is parsed for the properties it reads off ``view``, ``settings``, ``local`` and ``job``, and each
test asks a served answer for those keys: the first the composed app's ``GET /_local/routing``, the
second the install endpoints' own record, walked to its settled state by a stand-in runtime so the
gate still touches no daemon and no network. Asking a response rather than the model is the
stronger question - an endpoint that returned some other shape, or dropped a field on the way out,
would pass a model-level check and blank the row.

A rename on either side fails here. A new read added to the card fails here until the payload
carries it, which is the point: the card cannot ask for a field the server does not send.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ppma.bootstrap import build
from ppma.bootstrap.engine_runtime import EngineManager
from ppma.hyper_agent.ports.settings import EngineUpdate
from tests.hyper_agent.test_engine_routing_settings import (
    _client_for,
    _FakeRuntime,
    _wait,
)
from tests.hyper_agent.test_engine_runtime import MemorySecrets

ASSETS = Path(__file__).resolve().parents[2] / "src/ppma/api/gui_assets/js"

# The floors are the reads that exist today; they are here so a refactor of the card that defeats
# the parse below fails loudly instead of passing with nothing checked.
_READ_FLOOR = {"view": 5, "settings": 2, "local": 7, "job": 10}


def _reads(alias: str) -> set[str]:
    """The properties the card reads off one payload object, with comments stripped.

    Comments are removed first because a mention in prose is not a read: a comment naming a field
    the payload does not carry would otherwise fail this test for no reason.
    """
    source = (ASSETS / "local.js").read_text(encoding="utf-8")
    source = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    source = re.sub(r"//[^\n]*", "", source)
    found = set(re.findall(rf"\b{alias}\.([a-z_][a-z0-9_]*)", source))
    assert len(found) >= _READ_FLOOR[alias], (
        f"the card's `{alias}` reads no longer parse: {len(found)} found, "
        f"{_READ_FLOOR[alias]} expected. Fix the parse before trusting this test."
    )
    return found


@pytest.fixture
def routing_client(tmp_path: Path) -> Iterator[TestClient]:
    """A composed app whose engine-settings router is mounted, as the shipped one mounts it.

    ``agent="configured"`` is not incidental: `bootstrap` builds the engine manager only for a
    configured agent, and `api/app.py` mounts this router only when that manager exists. That is
    also where the card exists - an install with no engine configured has no preference to show -
    so asking a fake-profile app for this payload would test a page nobody can reach.
    """
    path = tmp_path / "engine-settings.json"
    manager = EngineManager(path=path, secrets=MemorySecrets())
    manager.update("main", EngineUpdate(kind="claude-code"))
    app = build(
        "default",
        agent="configured",
        data_dir=tmp_path / "data",
        engine_secrets=MemorySecrets(),
        engine_settings_path=path,
    )
    token = (tmp_path / "setup-token").read_text(encoding="ascii").strip()
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": token})
        yield client


def test_the_payload_carries_every_key_the_card_reads(routing_client: TestClient) -> None:
    """§16: the card shows what routing did, and every word it needs is in that answer."""
    response = routing_client.get("/_local/routing")
    assert response.status_code == 200, "the card's own endpoint answers in a composed app"
    body = response.json()

    missing_view = _reads("view") - set(body)
    assert not missing_view, (
        f"the card reads view fields the payload does not carry: {missing_view}"
    )
    missing_settings = _reads("settings") - set(body["settings"])
    assert not missing_settings, (
        f"the card reads settings fields the payload does not carry: {missing_settings}"
    )
    missing_local = _reads("local") - set(body["local"])
    assert not missing_local, (
        f"the card reads local-engine fields the payload does not carry: {missing_local}"
    )


@pytest.fixture
def install_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, _FakeRuntime]]:
    """A settings client whose install runtime is a stand-in, so no walk touches a daemon."""
    yield from _client_for(tmp_path, monkeypatch, _FakeRuntime())


def test_the_install_row_reads_only_fields_the_job_response_carries(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    """D06: the row that shows a download in flight reads a record the server actually sends.

    Both answers the card can hold are asked for: the 202 that opens the job, and the settled
    record the poll lands on. A key missing from the first would blank the row for as long as the
    download runs, which is the whole time the owner is watching it.
    """
    client, _ = install_client
    started = client.post(
        "/_local/routing/local/install",
        json={"catalog_id": "qwen3-8b", "snapshot_id": "snap-fixed", "idempotency_key": "click-1"},
    )
    assert started.status_code == 202
    opened = started.json()
    done = _wait(client, opened["job_id"])

    missing_opened = _reads("job") - set(opened)
    assert not missing_opened, (
        f"the install row reads fields the job's first answer does not carry: {missing_opened}"
    )
    missing_done = _reads("job") - set(done)
    assert not missing_done, (
        f"the install row reads fields the settled job does not carry: {missing_done}"
    )
