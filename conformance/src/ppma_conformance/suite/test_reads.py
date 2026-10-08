"""Read endpoints: memory views, jobs, explanations (docs/contract.md §8)."""

from ppma_conformance.client import ConformanceClient
from ppma_contracts.errors import NOT_FOUND, ErrorResponse
from ppma_contracts.ids import new_ulid
from ppma_contracts.jobs import JobList
from ppma_contracts.memory import MemoryViewList


def test_list_memory_views(client: ConformanceClient, space: str) -> None:
    response = client.list_memory_views(space)
    assert response.status_code == 200
    MemoryViewList.model_validate_json(response.text)


def test_list_jobs(client: ConformanceClient, space: str) -> None:
    response = client.list_jobs(space)
    assert response.status_code == 200
    JobList.model_validate_json(response.text)


def test_unknown_job_is_not_found(client: ConformanceClient, space: str) -> None:
    response = client.get_job(space, new_ulid())
    assert response.status_code == 404
    error = ErrorResponse.model_validate_json(response.text)
    assert error.error == NOT_FOUND


def test_unknown_decision_is_not_found(client: ConformanceClient, space: str) -> None:
    response = client.explain_decision(space, new_ulid())
    assert response.status_code == 404
    error = ErrorResponse.model_validate_json(response.text)
    assert error.error == NOT_FOUND


def test_unknown_memory_view_is_not_found(client: ConformanceClient, space: str) -> None:
    response = client.get_memory_view(space, "conf-no-such-view")
    assert response.status_code == 404
    error = ErrorResponse.model_validate_json(response.text)
    assert error.error == NOT_FOUND
