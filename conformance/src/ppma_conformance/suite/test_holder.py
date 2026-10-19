"""Who holds a piece of work is an ordinary validated, deduplicated event (ADR-0039)."""

import pytest

from ppma_conformance.builders import make_event
from ppma_conformance.client import ConformanceClient

WORK = "conformance://work/1"


def test_app_holder_uses_normal_ingress(client: ConformanceClient, space: str) -> None:
    message = make_event(space, "app.holder", payload={"work": WORK, "holder": "none"})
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
        {"holder": "nobody"},
        {"who": "Lin"},
        {"work": ""},
    ],
)
def test_invalid_app_holder_is_rejected(
    client: ConformanceClient,
    space: str,
    changes: dict[str, str],
) -> None:
    message = make_event(space, "app.holder", payload={"work": WORK, "holder": "user", **changes})
    response = client.post_messages(space, {"messages": [message.model_dump(mode="json")]})
    assert response.status_code == 422, response.text
