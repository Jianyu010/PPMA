"""Core-owned continuing work, distinct from a bounded physical execution (#170)."""

from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ppma.common.mission_protocol import AwareUtc, MissionMatcher


class WatchSpec(BaseModel):
    """A model-proposed, Core-checked owner, lifetime and next review; never a vendor session."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    owner_entry: str = Field(min_length=1)
    until: AwareUtc
    review_at: AwareUtc
    matcher: MissionMatcher

    @model_validator(mode="after")
    def bounded(self) -> Self:
        """No implicit duration or wildcard authorization, including exclusion clauses."""
        if self.review_at > self.until:
            raise ValueError("watch review must be no later than its lifetime")
        # Exclusions are patterns too: counting only ``clauses`` let a model submit an unbounded
        # exception list against the same authorization (#170 review F14).
        if len(self.matcher.clauses) + len(self.matcher.except_) > 16:
            raise ValueError("watch supports at most sixteen event patterns")
        for clause in (*self.matcher.clauses, *self.matcher.except_):
            if not clause.app or not clause.event_type or "*" in clause.app + clause.event_type:
                raise ValueError("watch patterns require an exact app and event type")
        return self
