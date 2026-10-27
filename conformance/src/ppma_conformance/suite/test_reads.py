"""Read endpoints: memory views, dispatches, explanations (docs/contract.md §8)."""

from ppma_conformance.client import ConformanceClient
from ppma_contracts.dispatches import DispatchList
from ppma_contracts.errors import NOT_FOUND, ErrorResponse
from ppma_contracts.held_missions import HeldMissionsResponse
from ppma_contracts.ids import new_ulid
from ppma_contracts.memory import MemoryViewList
from ppma_contracts.plans import PlansResponse


def test_list_memory_views(client: ConformanceClient, space: str) -> None:
    response = client.list_memory_views(space)
    assert response.status_code == 200
    MemoryViewList.model_validate_json(response.text)


def test_list_dispatches(client: ConformanceClient, space: str) -> None:
    response = client.list_dispatches(space)
    assert response.status_code == 200
    DispatchList.model_validate_json(response.text)


def test_list_plans(client: ConformanceClient, space: str) -> None:
    response = client.list_plans(space)
    assert response.status_code == 200
    PlansResponse.model_validate_json(response.text)


def test_list_held_missions(client: ConformanceClient, space: str) -> None:
    response = client.list_held_missions(space)
    assert response.status_code == 200
    HeldMissionsResponse.model_validate_json(response.text)


def test_unknown_dispatch_is_not_found(client: ConformanceClient, space: str) -> None:
    response = client.get_dispatch(space, new_ulid())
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
