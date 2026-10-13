"""Categories: the socket that says what a memory is and when two observations are the same.

The ten generic nouns of ADR-0017 §3a, their identity keys, authority, promotion and lifecycle
policies. Nothing here names an app, suite or domain: identity fields are supplied by integration as
claim data. Adding a category is a maintainer action (ADR-0017 §4), registered in ``bootstrap``.
"""

import json
from collections.abc import Mapping
from datetime import timedelta
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from ppma.core.memory.item import Claim
from ppma.core.memory.types import JsonValue, Origin


def _norm(value: JsonValue) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


class Authority(BaseModel):
    """How a category decides which source may replace a claim (ADR-0016 §3).

    ``identity_source_field`` names the claim field carrying the authoritative app (e.g. ``source``
    for an app-held goal). When absent, the source that created the item is authoritative for it.
    Authority is never read from a model-supplied flag.
    """

    model_config = ConfigDict(frozen=True)

    identity_source_field: str | None = None
    user_assertion_verifies: bool = True


class PromotionPolicy(BaseModel):
    """Evidence a category requires before an STM item may be consolidated (ADR-0016 §5)."""

    model_config = ConfigDict(frozen=True)

    min_replicas: int = 2
    min_distinct_days: int = 0
    min_confidence: float = 0.0
    authority_promotes: bool = False
    """An identity-bound authoritative observation (or a user assertion) promotes immediately."""

    def qualifies(self, *, replicas: int, distinct_days: int, confidence: float) -> bool:
        """True when the recorded evidence meets every threshold."""
        return (
            replicas >= self.min_replicas
            and distinct_days >= self.min_distinct_days
            and confidence >= self.min_confidence
        )


class Category(Protocol):
    """The category socket: identity, authority and lifecycle rules the reducer relies on."""

    @property
    def name(self) -> str: ...
    @property
    def identity_fields(self) -> tuple[str, ...]: ...
    @property
    def single_valued(self) -> bool: ...
    @property
    def pinnable(self) -> bool: ...
    @property
    def authority(self) -> Authority: ...
    @property
    def promotion(self) -> PromotionPolicy: ...
    @property
    def ttl(self) -> timedelta | None: ...
    @property
    def salience(self) -> float: ...

    def identity_parts(self, claim: Claim) -> dict[str, str]: ...
    def identity_key(self, claim: Claim) -> str: ...
    def is_statistical(self, origin: Origin) -> bool: ...


class CategorySpec(BaseModel):
    """The built-in ``Category`` implementation; all policies are data."""

    model_config = ConfigDict(frozen=True)

    name: str
    identity_fields: tuple[str, ...]
    single_valued: bool = True
    statistical: bool = False
    statistical_origins: frozenset[Origin] = frozenset()
    pinnable: bool = True
    authority: Authority = Authority()
    promotion: PromotionPolicy = PromotionPolicy()
    ttl: timedelta | None = None
    salience: float = 1.0

    def identity_parts(self, claim: Claim) -> dict[str, str]:
        """The identity parts, read from claim data by this category's fields."""
        return {field: _norm(claim.data[field]) for field in self.identity_fields}

    def identity_key(self, claim: Claim) -> str:
        """The stable merge criterion, scoped to the space and category."""
        return self.identity_key_from_parts(self.identity_parts(claim))

    @staticmethod
    def identity_key_from_parts(parts: Mapping[str, str]) -> str:
        """Canonicalise identity parts so wording changes never create a duplicate identity.

        Canonical JSON (sorted keys, no whitespace) escapes every component, so values containing
        separators such as ``|`` or ``=`` can never make two different identities collide.
        """
        return json.dumps(dict(parts), sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    def is_statistical(self, origin: Origin) -> bool:
        """True when a contrary observation is a data point, not a contradiction (ADR-0016 §3)."""
        return self.statistical or origin in self.statistical_origins


class CategoryRegistry(BaseModel):
    """The registered categories, looked up by name."""

    model_config = ConfigDict(frozen=True)

    specs: Mapping[str, CategorySpec]

    def get(self, name: str) -> CategorySpec:
        """The spec for ``name``; raises ``UnknownCategoryError`` when absent."""
        from ppma.core.memory.operations import UnknownCategoryError

        spec = self.specs.get(name)
        if spec is None:
            raise UnknownCategoryError(f"unknown category: {name!r}")
        return spec

    def __contains__(self, name: object) -> bool:
        return name in self.specs


DEFAULT_REGISTRY = CategoryRegistry(
    specs={
        "fact": CategorySpec(
            name="fact",
            identity_fields=("subject", "predicate", "scope"),
            authority=Authority(identity_source_field="source"),
            promotion=PromotionPolicy(min_replicas=2),
            ttl=timedelta(days=2),
            salience=0.6,
        ),
        "goal": CategorySpec(
            name="goal",
            identity_fields=("owner", "source", "goal_id"),
            authority=Authority(identity_source_field="source"),
            promotion=PromotionPolicy(min_replicas=1, authority_promotes=True),
            salience=0.9,
        ),
        "preference": CategorySpec(
            name="preference",
            identity_fields=("person", "dimension", "context"),
            statistical_origins=frozenset({Origin.INFERRED, Origin.APP_FACT, Origin.GUIDE}),
            promotion=PromotionPolicy(min_replicas=2),
            salience=0.7,
        ),
        "pattern": CategorySpec(
            name="pattern",
            identity_fields=("subject", "behaviour", "context"),
            statistical=True,
            pinnable=False,
            promotion=PromotionPolicy(min_replicas=3, min_distinct_days=3),
            ttl=timedelta(days=30),
            salience=0.8,
        ),
        "relation": CategorySpec(
            name="relation",
            identity_fields=("subject", "relation", "object"),
            promotion=PromotionPolicy(min_replicas=2),
            salience=0.5,
        ),
        "commitment": CategorySpec(
            name="commitment",
            identity_fields=("owner", "obligation_id"),
            promotion=PromotionPolicy(min_replicas=1),
            ttl=timedelta(days=2),
            salience=0.8,
        ),
        "episode": CategorySpec(
            name="episode",
            identity_fields=("source", "occurrence_id"),
            pinnable=False,
            promotion=PromotionPolicy(min_replicas=2),
            ttl=timedelta(days=1),
            salience=0.5,
        ),
        "decision": CategorySpec(
            name="decision",
            identity_fields=("owner", "decision_id"),
            promotion=PromotionPolicy(min_replicas=1),
            salience=0.6,
        ),
        "procedure": CategorySpec(
            name="procedure",
            identity_fields=("trigger", "action", "scope"),
            pinnable=False,
            promotion=PromotionPolicy(min_replicas=3, min_distinct_days=2),
            salience=0.4,
        ),
        "concept": CategorySpec(
            name="concept",
            identity_fields=("concept_id",),
            promotion=PromotionPolicy(min_replicas=2),
            salience=0.4,
        ),
    }
)
"""The initial ADR-0017 categories, domain-free and policy-data only."""
