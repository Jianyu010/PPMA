"""Item-grain command provenance: proposed memory sources become ``memory`` basis refs (PPMA#115).

An action proposal may name the memory items it relied on (``sources``). The pipeline keeps only
ids that are live view statements in the space (``live_sources``), so a ref can never name what the
same take's ledger does not carry; the ref is the statement key's final segment, which is the
ledger ``memory`` entry's ``statement_id`` (and the ``about_me`` statement's ``id``). The sources
ride on each ``CommandDraft`` (and on the ``DispatchRequest``); the Core turns them into basis refs
(``with_memory_basis``) only after its final filtering, so a command the Gate rejects or that is
withheld past its deadline is never cited as relying on anything.
"""

from collections.abc import Iterable
from dataclasses import replace

from ppma.epistemic.decisions import ActivationDecision, BasisRef
from ppma.persistence.read import StateReader

_MEMORY_PREFIX = "memory/"
_STATEMENTS = "/statements/"
_MEMORY = "memory"
_CAUSES = frozenset({"event", "timer", "dispatch", "converse", "state"})
"""Basis kinds that lead a decision's basis (its causes and the state it reviewed)."""


async def live_statement_ids(state: StateReader, space: str) -> set[str]:
    """The statement ids currently live in ``space`` (``memory/<view>/statements/<id>``)."""
    live: set[str] = set()
    for record in await state.list(space, prefix=_MEMORY_PREFIX):
        _, sep, statement_id = record.key.partition(_STATEMENTS)
        if sep and statement_id:
            live.add(statement_id)
    return live


def live_sources(sources: Iterable[str], live: set[str]) -> tuple[str, ...]:
    """The distinct sources that are live statements, in first-seen order; others are dropped."""
    return tuple(statement_id for statement_id in dict.fromkeys(sources) if statement_id in live)


def with_memory_basis(decision: ActivationDecision) -> ActivationDecision:
    """Cite the sources of the commands (and dispatch) ``decision`` actually carries.

    One ``memory`` ref per distinct source, in first-seen order, placed right after the leading
    cause and ``state`` refs; any ``memory`` refs already present are replaced.
    """
    sources = [source for command in decision.commands for source in command.sources]
    if decision.dispatch is not None:
        sources.extend(decision.dispatch.sources)
    refs = tuple(BasisRef(_MEMORY, source) for source in dict.fromkeys(sources))
    rest = [ref for ref in decision.basis if ref.kind != _MEMORY]
    if not refs and len(rest) == len(decision.basis):
        return decision
    at = 0
    while at < len(rest) and rest[at].kind in _CAUSES:
        at += 1
    return replace(decision, basis=(*rest[:at], *refs, *rest[at:]))
