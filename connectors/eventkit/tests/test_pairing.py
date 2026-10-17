"""Relinking to another PPMA install starts that install from scratch."""

from pathlib import Path

import pytest

from ppma_eventkit.connector import Connector
from ppma_eventkit.pairing import Connection, Pairing
from ppma_eventkit.state import StateFile
from ppma_eventkit.store import FakeStore


@pytest.mark.anyio
async def test_another_install_gets_history_again_and_no_old_command_ids(tmp_path: Path) -> None:
    connector = Connector(FakeStore(), StateFile(tmp_path / "state.json"), poll_seconds=3600)
    state = connector.state
    state.linked_to, state.imported, state.cursor = "http://127.0.0.1:8765", True, "9"
    state.created_by, state.outcomes = {"p1": "CMD"}, {"CMD": {"id": "x"}}
    pairing = Pairing(connector, tmp_path, "http://127.0.0.1:8790")
    other = Connection(ppma_url="http://127.0.0.1:9999", space="me", token="t")
    await pairing.connect(other, validate=False, persist=False)
    try:
        assert state.linked_to == "http://127.0.0.1:9999"
        assert not state.imported
        assert state.cursor is None
        assert not state.created_by
        assert not state.outcomes
    finally:
        await pairing.disconnect()
