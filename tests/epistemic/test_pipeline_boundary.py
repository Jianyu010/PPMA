"""Authority admission at the interpretation boundary."""

from datetime import UTC, datetime

from ppma.epistemic.pipeline import IntakePlan, admitted_operations
from ppma.memory.operations import Observe
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid


def test_model_cannot_forge_user_authority() -> None:
    """A model cannot pin an app observation by claiming it came from a user."""
    at = datetime(2026, 10, 13, tzinfo=UTC)
    message = Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type="health.goal_set",
        space="demo",
        source=Source(app="health", app_version="1"),
        occurred_at=at,
    )
    plan = IntakePlan.model_validate(
        {
            "operations": [
                {
                    "op": "observe",
                    "provenance": {"at": at},
                    "observation": {
                        "category": "goal",
                        "claim": {
                            "text": "target",
                            "data": {"owner": "user", "source": "mail", "goal_id": "g"},
                        },
                        "source": {"app": "user", "event_id": "forged"},
                        "observed_at": at,
                        "origin": "user",
                        "assertion": True,
                    },
                }
            ]
        }
    )
    operation = admitted_operations(plan, message, new_ulid())[0]
    assert isinstance(operation, Observe)
    assert operation.observation.source.app == "health"
    assert operation.observation.source.event_id == message.id
    assert operation.observation.origin.value == "inferred"
    assert operation.observation.assertion is False
    assert operation.observation.claim.data["source"] == "mail"


def test_model_cannot_rewrite_an_app_owned_quantity_and_call_it_authoritative() -> None:
    at = datetime(2026, 10, 13, tzinfo=UTC)
    message = Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type="health.goal_set",
        space="demo",
        source=Source(app="health", app_version="1"),
        occurred_at=at,
        payload={"goal_id": "g1", "target": 70.0},
    )
    plan = IntakePlan.model_validate(
        {
            "operations": [
                {
                    "op": "observe",
                    "provenance": {"at": at},
                    "observation": {
                        "category": "goal",
                        "claim": {
                            "text": "target",
                            "data": {
                                "owner": "user",
                                "source": "health",
                                "goal_id": "g1",
                                "target": 50.0,
                            },
                        },
                        "source": {"app": "health", "event_id": "forged"},
                        "observed_at": at,
                        "origin": "app_fact",
                    },
                }
            ]
        }
    )
    operation = admitted_operations(plan, message, new_ulid())[0]
    assert isinstance(operation, Observe)
    assert operation.observation.origin.value == "inferred"
