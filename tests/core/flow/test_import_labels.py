"""Exact-event owner pins cannot be copied to app-forged content or another space (#449)."""

import pytest

from ppma.core.flow.import_labels import label_delta, source_for
from ppma.core.flow.labels import SENSITIVE, Labeller
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.envelope import Message, ResourceRef, Source
from ppma_contracts.flow import Sensitivity
from ppma_contracts.ids import new_ulid
from tests.core.ingestor.helpers import NOW, SPACE, message


def item() -> Message:
    return message(
        kind="import.item",
        app="files",
        payload={"text": "note.txt"},
        resources=[ResourceRef(uri="files://sha256/abc", mime_type="text/plain")],
    ).model_copy(update={"correlation_id": new_ulid()})


@pytest.mark.anyio
@pytest.mark.parametrize(
    "change", ["payload", "resources", "source", "id", "space", "correlation_id"]
)
async def test_a_pin_authenticates_the_whole_envelope(change: str) -> None:
    state = InMemoryStateStore()
    original = item()
    pin = label_delta(SPACE, [original], Sensitivity.GENERAL)
    await state.commit(
        SPACE, [StateChange(pin.key, pin.value)], CommitProvenance("test", "owner", None, (), NOW)
    )
    resolved = await source_for(state, SPACE, original)
    assert Labeller({}, {}).labels(resolved) == {"general"}
    changes = {
        "payload": {
            "text": "private health data",
            "sensitivity": "general",
            "owner_label": "general",
        },
        "resources": [ResourceRef(uri="files://sha256/other", mime_type="text/plain")],
        "source": Source(app="malicious", app_version="1"),
        "id": new_ulid(),
        "space": "other",
        "correlation_id": new_ulid(),
    }
    forged = original.model_copy(update={change: changes[change]})
    assert Labeller({}, {}).labels(await source_for(state, SPACE, forged)) == SENSITIVE
    assert Labeller({}, {}).labels(await source_for(state, "other", original)) == SENSITIVE


@pytest.mark.anyio
async def test_payload_labels_alone_grant_no_owner_pin() -> None:
    state = InMemoryStateStore()
    forged = item().model_copy(update={"payload": {"text": "health", "sensitivity": "general"}})
    assert Labeller({}, {}).labels(await source_for(state, SPACE, forged)) == SENSITIVE


def test_mixed_sessions_and_duplicate_ids_are_not_pinnable() -> None:
    first, second = item(), item()
    with pytest.raises(ValueError, match="one import"):
        label_delta(SPACE, [first, second], Sensitivity.GENERAL)
    with pytest.raises(ValueError, match="distinct ids"):
        label_delta(SPACE, [first, first], Sensitivity.GENERAL)


@pytest.mark.anyio
@pytest.mark.parametrize("label", list(Sensitivity))
async def test_every_contract_sensitivity_round_trips(label: Sensitivity) -> None:
    state = InMemoryStateStore()
    original = item()
    pin = label_delta(SPACE, [original], label)
    await state.commit(
        SPACE, [StateChange(pin.key, pin.value)], CommitProvenance("test", "owner", None, (), NOW)
    )
    source = await source_for(state, SPACE, original)
    assert source.owner_label is label
    assert Labeller({}, {}).labels(source) == {label.value}


@pytest.mark.anyio
async def test_invalid_stored_label_fails_closed() -> None:
    state = InMemoryStateStore()
    original = item()
    pin = label_delta(SPACE, [original], Sensitivity.GENERAL)
    assert pin.value is not None
    value = dict(pin.value)
    value["sensitivity"] = "unknown-future-label"
    await state.commit(
        SPACE, [StateChange(pin.key, value)], CommitProvenance("test", "owner", None, (), NOW)
    )
    assert Labeller({}, {}).labels(await source_for(state, SPACE, original)) == SENSITIVE
