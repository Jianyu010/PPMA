"""Every public contract model exported to ``contracts/generated/schemas/``.

Add a model here when it becomes part of the contract; ``make contracts`` exports it.
"""

from pydantic import BaseModel

SCHEMA_MODELS: tuple[type[BaseModel], ...] = ()
