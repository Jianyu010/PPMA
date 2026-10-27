"""A mission the Commander decided but holds for its own decision's answers (#252, #839).

The decision record already explains the hold (an unmet ``dispatch`` basis ref), but it carries
neither the mission's goal nor the work it waits on. ``surface/held/<decision_id>`` does: the
mission as the owner reads it, the entries it serves, and the ids of the open commands whose
answers release it. The facade writes the record with the decision that held the mission and
deletes it in the wake that settles that work; :class:`ppma.core.views.Views` shows a record only
while one of its waiting commands is still open, so a mission the answers never reach never turns
into phantom work.
"""

from collections.abc import Iterable
from datetime import datetime

from pydantic import BaseModel, ConfigDict, ValidationError

from ppma.core.decisions import Delta
from ppma.core.surface.entry import AwareUtc
from ppma.storage.ports.read import StateReader, StateRecord

HELD_PREFIX = "surface/held/"
"""Prefix of every held mission in a space."""


def key(decision_id: str) -> str:
    """``surface/held/<decision_id>``: the mission the decision decided and held."""
    return f"{HELD_PREFIX}{decision_id}"


class HeldMission(BaseModel):
    """The stored shape of one held mission."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    decision_id: str
    goal: str = ""
    title: str = ""
    about: tuple[str, ...] = ()
    waiting_on: tuple[str, ...] = ()
    created_at: AwareUtc


def delta(
    decision_id: str,
    *,
    goal: str,
    title: str,
    about: tuple[str, ...],
    waiting_on: tuple[str, ...],
    at: datetime,
) -> Delta:
    """The record of the mission ``decision_id`` held, waiting on ``waiting_on``."""
    mission = HeldMission(
        decision_id=decision_id,
        goal=goal,
        title=title,
        about=about,
        waiting_on=waiting_on,
        created_at=at,
    )
    return Delta(key(decision_id), mission.model_dump(mode="json"))


def parse(records: Iterable[StateRecord]) -> dict[str, HeldMission]:
    """Every held mission among ``records``, by decision id; a broken one is skipped."""
    found: dict[str, HeldMission] = {}
    for record in records:
        try:
            mission = HeldMission.model_validate(record.value)
        except ValidationError:
            continue
        found[mission.decision_id] = mission
    return found


async def load(state: StateReader, space: str) -> dict[str, HeldMission]:
    """Every held mission of ``space``, by the holding decision's id."""
    return parse(await state.list(space, prefix=HELD_PREFIX))
