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

A third seam has the same shape one level up. A preference file written by an older PPMA is not
reinterpreted, it is shown (A09): the saved dial meant something else, so the answer carries
``migration_required`` and the card answers it with a note and a button. That conversation crosses
the wire twice - the state comes out of the file through the route, and the button's own body goes
back in through it - so it is asked as a loop, from the file on disk to the note on the card and
back to the file.

A rename on either side fails here. A new read added to the card fails here until the payload
carries it, which is the point: the card cannot ask for a field the server does not send.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from ppma.bootstrap import build
from ppma.bootstrap.engine_runtime import EngineManager
from ppma.hyper_agent.ports.settings import POLICY_VERSION, EngineUpdate
from tests.api.test_gui_preference import STUB, _run_node
from tests.hyper_agent.test_engine_routing_settings import (
    _client_for,
    _FakeRuntime,
    _wait,
)
from tests.hyper_agent.test_engine_runtime import MemorySecrets

ASSETS = Path(__file__).resolve().parents[2] / "src/ppma/api/gui_assets/js"

# The floors are the reads that exist today; they are here so a refactor of the card that defeats
# the parse below fails loudly instead of passing with nothing checked. `settings` is one because
# §8.3.1 left the switch as the only routing setting the card reads - the two floors it had were
# `enabled` and the removed `strictness`, and a floor of two would now fail on a correct card.
_READ_FLOOR = {"view": 5, "settings": 1, "local": 7, "job": 10}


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


@contextmanager
def _older_file_client(tmp_path: Path, strictness: int) -> Iterator[tuple[TestClient, Path]]:
    """A composed app whose saved preference was written by an older PPMA at one dial position.

    The file is the point: the migration state does not exist in a fresh install, so a client built
    the ordinary way can only ever serve ``migration_required: false``.
    """
    path = tmp_path / "engine-settings.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {"main": {"kind": "claude-code"}, "system1": {"kind": None}},
                "routing": {
                    "enabled": True,
                    "policy_version": "strict-two-end-v0",
                    "strictness": strictness,
                },
            }
        ),
        encoding="utf-8",
    )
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
        yield client, path


@pytest.fixture
def migrating_client(tmp_path: Path) -> Iterator[tuple[TestClient, Path]]:
    """A composed app whose saved preference was written by an older PPMA at the left end (A09)."""
    with _older_file_client(tmp_path, 0) as served:
        yield served


def _render_migration(served: dict[str, Any]) -> dict[str, Any]:
    """Render one served payload under node and report the note, the button and what it saves.

    The payload is the one the server sent, verbatim: nothing is hand-written into the view, which
    is the difference between asking what the card can do and asking what it does with this answer.
    """
    module = (ASSETS / "local.js").as_uri()
    script = f"""
      {STUB}
      const {{ localCard }} = await import({json.dumps(module)});
      const view = {json.dumps(served)};
      const changes = [];
      const nodes = walk(localCard(view, {{ onChange: (change) => changes.push(change) }}));
      const note = nodes.find((node) => "data-routing-migration" in node.attrs);
      const save = nodes.find((node) => "data-routing-save" in node.attrs);
      if (save) save.events.click[0]();
      console.log(JSON.stringify({{
        note: note ? text(note) : null,
        label: save ? text(save) : null,
        changes,
      }}));
    """
    return _run_node(script)


@pytest.mark.parametrize(
    ("strictness", "expected"),
    [
        (0, True),  # the left end: local-first (§8.3.2)
        (50, True),  # an old middle tier: local-first, and no tier left behind
        (100, False),  # the right end: API only
    ],
)
def test_an_older_preference_is_served_as_a_migration_and_saving_it_is_durable(
    tmp_path: Path, strictness: int, expected: bool
) -> None:
    """A09: an old preference is shown, mapped by §8.3.2, and made today's by an explicit save.

    The migration state exists in ``EngineManager`` and was proved there, but no test had carried it
    across the wire, and a ``response_model`` can drop a field the model holds. What must hold is
    narrower and more important than the flag being present: the old file's meaning must reach the
    owner as today's switch (§8.3.2: the left end and the old middle tiers become local-first, the
    right end and a disabled router become API-only), the removed graded value must not survive
    beside it - §8.3.2 refuses "hide the slider but keep the middle tiers in the background" - and
    the save must reach the disk, because a migration that lived only in this process would be asked
    again on the next start.

    The positions are asked separately because the right end is the case that tells a migrated
    answer from an untouched one: every old file here is saved with routing on, so only ``100``
    distinguishes "the mapping ran" from "the old value was served as if it were today's".
    """
    with _older_file_client(tmp_path, strictness) as (client, path):
        served = client.get("/_local/routing").json()
        assert served["migration_required"] is True, (
            "a preference written by an older PPMA is served as a migration, not reinterpreted"
        )
        assert served["legacy_policy_version"] == "strict-two-end-v0"
        assert served["settings"]["enabled"] is expected, (
            f"§8.3.2 maps the old position {strictness} to enabled={expected}"
        )
        assert "strictness" not in served["settings"], (
            "the graded value is gone, not hidden: the answer must not carry a tier for the card"
        )

        saved = client.put("/_local/routing", json={})
        assert saved.status_code == 200
        body = saved.json()
        assert (body["migration_required"], body["legacy_policy_version"]) == (False, None)
        assert body["settings"]["enabled"] is expected, "the save keeps the migrated meaning"
        on_disk = json.loads(path.read_text(encoding="utf-8"))["routing"]
        assert on_disk["policy_version"] == POLICY_VERSION, "the save is written, not just kept"
        assert "strictness" not in on_disk, "and the old tier does not outlive the save"
        reloaded = EngineManager(path=path, secrets=MemorySecrets()).routing()
        assert reloaded.migration_required is False, (
            "the next start does not ask the same question again"
        )
        assert reloaded.settings.enabled is expected, "and it starts as the owner's file said"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to render the card")
def test_the_note_the_served_payload_earns_goes_away_when_its_button_is_pressed(
    migrating_client: tuple[TestClient, Path],
) -> None:
    """§16: the card's note comes from the state the server sends, and its button clears that state.

    The loop is the claim. The note is rendered from a payload the route produced, the button's own
    body is posted back to the route, and the next answer is rendered again to see the note gone -
    gone because the state went, not because the card hid it. Round 120 proved the note renders from
    a fabricated flag and recorded that nothing produced the flag through the server's own
    migration; this is that joint, closed from the file on disk to the sentence on the card.
    """
    client, _ = migrating_client
    before = _render_migration(client.get("/_local/routing").json())
    assert before["note"] is not None, "the served state is a state the card has words for"
    assert "Saved by an older PPMA." in before["note"]
    assert before["label"] == "Save this preference"
    assert before["changes"] == [{}], "the card saves today's meaning and nothing else"

    saved = client.put("/_local/routing", json=before["changes"][0])
    assert saved.status_code == 200, "the server accepts the body the button actually sends"
    quiet = _render_migration(client.get("/_local/routing").json())
    assert quiet["note"] is None, "the note goes away because the state did"
    assert quiet["label"] is None, "and so does the button that was the only way to clear it"
