"""Write scope: what PPMA may change per app target (docs/contract.md §8, ADR-0037 Amendment 1).

Dev auth: one token is the owner and every app, so a test can report targets and pin them. The
binding rules (only the app reports, only the owner pins) are in ``test_strict_auth``.
"""

from ppma_conformance.builders import manifest_for, new_space
from ppma_conformance.client import ConformanceClient
from ppma_contracts.errors import NOT_FOUND, VALIDATION, ErrorResponse
from ppma_contracts.write_scope import WriteScope, WriteTarget

APP = "confwrite"


def _targets(scope: WriteScope, app: str) -> dict[str, WriteTarget]:
    (own,) = [entry for entry in scope.apps if entry.app == app]
    return {target.id: target for target in own.targets}


def test_reported_targets_are_off_until_the_owner_pins_one(client: ConformanceClient) -> None:
    space = new_space()
    assert client.put_manifest(APP, manifest_for(APP)).status_code == 200
    report = {
        "targets": [
            {"id": "work@example.com:cal-1", "title": "Work", "group": "work@example.com"},
            {"id": "home", "title": "Home"},
        ]
    }
    reported = client.report_write_targets(space, APP, report)
    assert reported.status_code == 200, reported.text
    targets = _targets(WriteScope.model_validate_json(reported.text), APP)
    assert set(targets) == {"work@example.com:cal-1", "home"}
    assert all(not t.allowed and not t.pinned for t in targets.values())
    assert targets["work@example.com:cal-1"].group == "work@example.com"

    pinned = client.set_write_target(space, APP, "home", True)
    assert pinned.status_code == 200, pinned.text
    target = WriteTarget.model_validate_json(pinned.text)
    assert (target.id, target.allowed, target.pinned) == ("home", True, True)
    assert target.set_at is not None

    read = client.get_write_scope(space)
    assert read.status_code == 200, read.text
    scope = WriteScope.model_validate_json(read.text)
    assert scope.space == space
    targets = _targets(scope, APP)
    assert (targets["home"].allowed, targets["home"].pinned) == (True, True)
    work = targets["work@example.com:cal-1"]
    assert (work.allowed, work.pinned) == (False, False)


def test_an_unreported_target_is_not_found(client: ConformanceClient) -> None:
    space = new_space()
    assert client.put_manifest(APP, manifest_for(APP)).status_code == 200
    reported = client.report_write_targets(space, APP, {"targets": [{"id": "a", "title": "A"}]})
    assert reported.status_code == 200, reported.text
    response = client.set_write_target(space, APP, "never-reported", True)
    assert response.status_code == 404, response.text
    assert ErrorResponse.model_validate_json(response.text).error == NOT_FOUND


def test_a_report_over_the_limits_is_rejected(client: ConformanceClient) -> None:
    # Registered first, so the rejections below are the limits' and not an unknown app's (#1504).
    assert client.put_manifest(APP, manifest_for(APP)).status_code == 200
    space = new_space()
    too_many = {"targets": [{"id": f"t{i}", "title": f"T{i}"} for i in range(501)]}
    bad_id = {"targets": [{"id": "has space/and slash", "title": "Bad"}]}
    for name, body in (("501 targets", too_many), ("bad id", bad_id)):
        response = client.report_write_targets(space, APP, body)
        assert response.status_code == 422, f"{name}: {response.text}"
        assert ErrorResponse.model_validate_json(response.text).error == VALIDATION, name

    at_limit = {"targets": [{"id": f"t{i}", "title": f"T{i}"} for i in range(500)]}
    response = client.report_write_targets(space, APP, at_limit)
    assert response.status_code == 200, response.text
    assert len(_targets(WriteScope.model_validate_json(response.text), APP)) == 500
