"""``take_open``: may PPMA claim work nobody holds in an app (docs/contract.md §8, ADR-0039)."""

from ppma_conformance.builders import manifest_for, new_space
from ppma_conformance.client import ConformanceClient
from ppma_contracts.errors import VALIDATION, ErrorResponse
from ppma_contracts.holding import HoldingPolicy, TakeOpenSetting


def test_a_registered_app_is_a_teammate_until_the_owner_pins_it(
    client: ConformanceClient,
) -> None:
    space = new_space()
    app = "takeopen"
    assert client.put_manifest(app, manifest_for(app)).status_code == 200
    policy = HoldingPolicy.model_validate_json(client.get_holding_policy(space).text)
    assert (policy.space, policy.default_take_open) == (space, True)
    (setting,) = [s for s in policy.apps if s.app == app]
    assert (setting.take_open, setting.pinned) == (True, False)

    response = client.set_take_open(space, app, False)
    assert response.status_code == 200
    pinned = TakeOpenSetting.model_validate_json(response.text)
    assert (pinned.app, pinned.take_open, pinned.pinned) == (app, False, True)
    policy = HoldingPolicy.model_validate_json(client.get_holding_policy(space).text)
    (setting,) = [s for s in policy.apps if s.app == app]
    assert (setting.take_open, setting.pinned) == (False, True)


def test_a_bad_app_id_or_body_is_rejected(client: ConformanceClient) -> None:
    space = new_space()
    for response in (
        client.set_take_open(space, "Not-An-App", True),
        client._client.put(f"/v0/spaces/{space}/holding/notes", json={"take_open": "maybe"}),
    ):
        assert response.status_code == 422, response.text
        assert ErrorResponse.model_validate_json(response.text).error == VALIDATION
