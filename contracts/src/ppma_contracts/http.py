"""HTTP binding of the contract: a declarative route table (docs/contract.md §8).

The export script builds ``openapi.json`` from ``ROUTES``; the core API mounts its handlers onto
the same table, so the published spec cannot drift from the server (ADR-0003).
"""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel

Method = Literal["GET", "POST", "PUT"]


@dataclass(frozen=True)
class Route:
    """One endpoint of the north contract."""

    method: Method
    path: str
    operation_id: str
    summary: str
    request_model: type[BaseModel] | None = None
    response_model: type[BaseModel] | None = None
    status_code: int = 200


ROUTES: tuple[Route, ...] = ()
