"""App availability is an ordinary validated, deduplicated event on north ingress."""

import pytest

from ppma_conformance.builders import make_event, utcnow
from ppma_conformance.client import ConformanceClient


def test_app_status_uses_normal_ingress(client: ConformanceClient, space: str) -> None:
    message = make_event(
        space,
        "app.status",
        payload={
            "state": "degraded",
            "reason": "Fake upstream unavailable",
            "since": utcnow().isoformat(),
        },
    )
    body = {"messages": [message.model_dump(mode="json")]}
    first = client.post_messages(space, body)
    assert first.status_code == 202, first.text
    assert first.json()["accepted"] == [message.id]
    second = client.post_messages(space, body)
    assert second.status_code == 202, second.text
    assert second.json()["duplicates"] == [message.id]


@pytest.mark.parametrize(
    "changes",
    [
        {"state": "broken"},
        {"since": "2026-10-17T00:00:00"},
        {"reason": ""},
    ],
)
def test_invalid_app_status_is_rejected(
    client: ConformanceClient,
    space: str,
    changes: dict[str, str],
) -> None:
    message = make_event(
        space,
        "app.status",
        payload={
            "state": "ok",
            "reason": "Recovered",
            "since": utcnow().isoformat(),
            **changes,
        },
    )
    response = client.post_messages(space, {"messages": [message.model_dump(mode="json")]})
    assert response.status_code == 422, response.text
