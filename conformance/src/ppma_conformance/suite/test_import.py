"""Import sessions on the one ingestion path (docs/contract.md §4, "Import session").

Black-box only: a session is a batch of ordinary events grouped by ``correlation_id``; the
backend must accept it and must reject an ``import.started`` whose payload is invalid. Whether
the backend answers with ``ppma.import_*`` is not asserted here: a backend that records the
session but runs no batch intake still conforms to the ingress rules.
"""

from ppma_conformance.builders import make_event
from ppma_conformance.client import ConformanceClient
from ppma_contracts.errors import VALIDATION, ErrorResponse
from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import IngestResult, MessageBatch
from ppma_contracts.standard import IMPORT_FINISHED, IMPORT_STARTED


def test_import_session_batch_is_accepted(client: ConformanceClient, space: str) -> None:
    import_id = f"imp-{new_ulid().lower()}"
    session = [
        make_event(
            space,
            IMPORT_STARTED,
            payload={"import_id": import_id, "source": "conformance history", "expected": 1},
            correlation_id=import_id,
        ),
        make_event(
            space,
            "conformance.note_one",
            payload={"text": "a historical note"},
            correlation_id=import_id,
        ),
        make_event(
            space,
            IMPORT_FINISHED,
            payload={"import_id": import_id, "count": 1},
            correlation_id=import_id,
        ),
    ]
    response = client.post_messages(space, MessageBatch(messages=session))
    assert response.status_code == 202
    result = IngestResult.model_validate_json(response.text)
    assert set(result.accepted) == {message.id for message in session}
    assert result.duplicates == []


def test_import_started_without_import_id_is_rejected(
    client: ConformanceClient, space: str
) -> None:
    valid = make_event(space, "conformance.note_one")
    bad = make_event(space, IMPORT_STARTED, payload={"source": "conformance history"})
    response = client.post_messages(space, MessageBatch(messages=[valid, bad]))
    assert response.status_code == 422
    error = ErrorResponse.model_validate_json(response.text)
    assert error.error == VALIDATION
    assert bad.id in error.ids

    follow_up = client.post_messages(space, MessageBatch(messages=[valid]))
    assert follow_up.status_code == 202
    assert IngestResult.model_validate_json(follow_up.text).accepted == [valid.id]
