"""Authority admission at the interpretation boundary."""

import itertools
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from ppma.core.memory import apply_operations
from ppma.core.memory.operations import Observe
from ppma.core.memory.types import Origin
from ppma.core.pipeline import IntakePlan, admitted_operations
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid


def _ids() -> Callable[[], str]:
    counter = itertools.count(1)
    return lambda: f"i{next(counter):04d}"


def _reduced_origin(message: Message, observation: dict[str, Any]) -> Origin:
    """Admit one proposed observation and return the origin of the resulting item."""
    plan = IntakePlan.model_validate(
        {
            "operations": [
                {
                    "op": "observe",
                    "provenance": {"at": message.occurred_at},
                    "observation": observation,
                }
            ]
        }
    )
    admitted = admitted_operations(plan, message, new_ulid())
    return apply_operations((), admitted, ids=_ids()).items[0].origin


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


def test_model_cannot_forge_app_authority_for_a_user_event() -> None:
    """``origin: app`` from the extractor is never taken at face value; it is re-authenticated."""
    at = datetime(2026, 10, 13, tzinfo=UTC)
    message = Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type="user.request",
        space="demo",
        source=Source(app="megaentrance", app_version="1"),
        occurred_at=at,
        payload={"text": "track my weight"},
    )
    origin = _reduced_origin(
        message,
        {
            "category": "goal",
            "claim": {
                "text": "70 kg by Dec 31",
                "data": {"owner": "user", "source": "health", "goal_id": "g"},
            },
            "source": {"app": "health", "event_id": "forged"},
            "observed_at": at.isoformat(),
            "origin": "app",
        },
    )
    assert origin is not Origin.APP


def test_model_cannot_forge_app_authority_from_an_inference() -> None:
    """A model inventing a value it calls ``app`` still cannot reach the app origin."""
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
    origin = _reduced_origin(
        message,
        {
            "category": "goal",
            "claim": {
                "text": "50 kg by Dec 31",
                "data": {"owner": "user", "source": "health", "goal_id": "g1", "target": 50.0},
            },
            "source": {"app": "health", "event_id": "forged"},
            "observed_at": at.isoformat(),
            "origin": "app",
        },
    )
    assert origin is not Origin.APP


def test_model_cannot_forge_app_authority_for_a_mismatched_source_app() -> None:
    """An app-owned record only counts when the reporting app is the claim's identity source."""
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
    origin = _reduced_origin(
        message,
        {
            "category": "goal",
            "claim": {
                "text": "70 kg by Dec 31",
                "data": {"owner": "user", "source": "diet", "goal_id": "g1", "target": 70.0},
            },
            "source": {"app": "health", "event_id": "forged"},
            "observed_at": at.isoformat(),
            "origin": "app",
        },
    )
    assert origin is not Origin.APP


def test_genuine_goal_from_its_owner_app_still_yields_app_authority() -> None:
    """The authentication keeps working: a real report from the owning app is ``app``."""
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
    origin = _reduced_origin(
        message,
        {
            "category": "goal",
            "claim": {
                "text": "70 kg by Dec 31",
                "data": {"owner": "user", "source": "health", "goal_id": "g1", "target": 70.0},
            },
            "source": {"app": "health", "event_id": "forged"},
            "observed_at": at.isoformat(),
            "origin": "app",
        },
    )
    assert origin is Origin.APP
