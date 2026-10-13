"""Item-grain command provenance: resolve proposed memory sources to live statement ids (PPMA#115).

An action proposal may name the memory items it relied on (``sources``). Before those become
``memory`` basis refs, they are resolved against the space's current memory state: only an id that
is a live view statement in this space survives, so a proposal can never record a ref that the same
take's ledger does not carry. The ref is exactly the statement key's final segment, which is the
ledger ``memory`` entry's ``statement_id`` (and the ``about_me`` statement's ``id``).
"""

from collections.abc import Iterable

from ppma.epistemic.decisions import BasisRef
from ppma.persistence.read import StateReader

_MEMORY_PREFIX = "memory/"
_STATEMENTS = "/statements/"


async def live_statement_ids(state: StateReader, space: str) -> set[str]:
    """The statement ids currently live in ``space`` (``memory/<view>/statements/<id>``)."""
    live: set[str] = set()
    for record in await state.list(space, prefix=_MEMORY_PREFIX):
        _, sep, statement_id = record.key.partition(_STATEMENTS)
        if sep and statement_id:
            live.add(statement_id)
    return live


def memory_basis(sources: Iterable[str], live: set[str]) -> tuple[BasisRef, ...]:
    """One ``memory`` ref per distinct live source, in first-seen order; unknown ids are dropped."""
    return tuple(
        BasisRef("memory", statement_id)
        for statement_id in dict.fromkeys(sources)
        if statement_id in live
    )
