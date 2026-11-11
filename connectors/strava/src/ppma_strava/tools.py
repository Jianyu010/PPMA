"""The read-only Strava tools: recent activities with metrics (#2322).

``strava.recent_activities`` returns a bounded list of recent activities with their metrics.
No GPS trace, no heart-rate samples, no photos: only what the manifest's event schema declares.
"""

from __future__ import annotations

from typing import Any

from ppma_bridge.sdk import AppRuntime, Refused, ToolCall
from pydantic import Field, ValidationError

from ppma_contracts.base import ContractModel
from ppma_strava.connector import ACTIVITIES_TABLE, Connector

MAX_LIMIT = 50


class RecentActivitiesArgs(ContractModel):
    """Arguments for listing recent Strava activities."""

    limit: int = Field(default=10, ge=1, le=MAX_LIMIT)


async def recent_activities(connector: Connector, args: RecentActivitiesArgs) -> dict[str, Any]:
    """Return up to ``limit`` recent activities from the local store; never calls Strava.

    The connector's own table is the source of truth: it holds every activity the connector
    has seen, newest first. A limit outside [1, 50] is refused by the schema, not here.
    """
    with connector.runtime.transaction() as conn:
        rows = conn.execute(
            f"SELECT activity_id, type, name, distance_m, duration_s, start_at "
            f"FROM {ACTIVITIES_TABLE} "
            "ORDER BY start_at DESC LIMIT ?",
            (args.limit,),
        ).fetchall()
    activities = [
        {
            "activity_id": int(row[0]),
            "type": str(row[1]),
            "name": str(row[2]),
            "distance_m": float(row[3]),
            "duration_s": float(row[4]),
            "start_at": str(row[5]),
        }
        for row in rows
    ]
    return {"activities": activities}


def register(runtime: AppRuntime, connector: Connector) -> None:
    """Register the read-only tools on the runtime."""

    @runtime.tool("strava.recent_activities")
    async def recent(call: ToolCall) -> dict[str, Any]:
        try:
            args = RecentActivitiesArgs.model_validate(call.args)
        except ValidationError as exc:
            raise Refused("The recent-activities arguments are not valid.") from exc
        try:
            return await recent_activities(connector, args)
        except Exception as exc:
            raise Refused(f"Strava could not list recent activities: {exc}") from exc
