"""Flow policy routes: the owner's clearances and labels (docs/contract.md §6a, ADR-0033)."""

from ppma_conformance.builders import new_space
from ppma_conformance.client import ConformanceClient
from ppma_contracts.errors import VALIDATION, ErrorResponse
from ppma_contracts.flow import Clearance, FlowPolicy, LabelSetting


def test_a_new_space_has_an_empty_flow_policy(client: ConformanceClient) -> None:
    space = new_space()
    response = client.get_flow_policy(space)
    assert response.status_code == 200
    policy = FlowPolicy.model_validate_json(response.text)
    assert (policy.space, policy.clearances, policy.labels, policy.pending) == (space, [], [], [])


def test_a_clearance_is_pinned_and_read_back(client: ConformanceClient) -> None:
    space = new_space()
    response = client.set_clearance(space, "health", "calendar", "full")
    assert response.status_code == 200
    clearance = Clearance.model_validate_json(response.text)
    assert (clearance.label, clearance.target, clearance.level) == ("health", "calendar", "full")

    policy = FlowPolicy.model_validate_json(client.get_flow_policy(space).text)
    assert [(c.label, c.target, c.level) for c in policy.clearances] == [
        ("health", "calendar", "full")
    ]

    assert client.set_clearance(space, "health", "calendar", "ask").status_code == 200
    policy = FlowPolicy.model_validate_json(client.get_flow_policy(space).text)
    assert policy.clearances == [], "ask unpins the pair"


def test_a_limited_clearance_is_pinned_and_read_back(client: ConformanceClient) -> None:
    """#446: ``limited`` is an additive level — it answers the pair, so it is not left pending."""
    space = new_space()
    response = client.set_clearance(space, "health", "calendar", "limited")
    assert response.status_code == 200
    clearance = Clearance.model_validate_json(response.text)
    assert (clearance.label, clearance.target, clearance.level) == (
        "health",
        "calendar",
        "limited",
    )

    policy = FlowPolicy.model_validate_json(client.get_flow_policy(space).text)
    assert [(c.label, c.target, c.level) for c in policy.clearances] == [
        ("health", "calendar", "limited")
    ]


def test_an_event_types_label_is_set_and_read_back(client: ConformanceClient) -> None:
    space = new_space()
    response = client.set_flow_label(space, "diet.meal_logged", "health")
    assert response.status_code == 200
    setting = LabelSetting.model_validate_json(response.text)
    assert (setting.type, setting.sensitivity) == ("diet.meal_logged", "health")
    policy = FlowPolicy.model_validate_json(client.get_flow_policy(space).text)
    assert [(s.type, s.sensitivity) for s in policy.labels] == [("diet.meal_logged", "health")]


def test_an_unknown_level_reads_as_ask(client: ConformanceClient) -> None:
    """ADR-0024's tolerant reader, docs/contract.md §3: a level this build does not know is read
    as ``ask`` — the strictest answer, so a newer client's value cannot widen a clearance."""
    space = new_space()
    response = client.set_clearance(space, "health", "calendar", "sometimes")
    assert response.status_code == 200, response.text
    assert Clearance.model_validate_json(response.text).level == "ask"
    assert FlowPolicy.model_validate_json(client.get_flow_policy(space).text).clearances == [], (
        "ask unpins the pair: the owner has not decided"
    )


def test_bad_labels_levels_targets_and_types_are_rejected(client: ConformanceClient) -> None:
    space = new_space()
    for response in (
        client.set_clearance(space, "secret", "calendar", "full"),
        client.set_clearance(space, "health", "calendar", "Sometimes"),
        client.set_clearance(space, "health", "Calendar", "full"),
        client.set_flow_label(space, "nodot", "health"),
        client.set_flow_label(space, "diet.meal_logged", "secret"),
    ):
        assert response.status_code == 422, response.text
        assert ErrorResponse.model_validate_json(response.text).error == VALIDATION
