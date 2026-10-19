"""The Ingestor: how an event becomes memory (spec §6, plan §7).

A pure proposer inside the Epistemic Core v0. One event at a time per space it runs the three
stages over ``core.asking.Asks`` (gate → extract → jurisdiction), applies the answered verbs on a
working copy of the space's entries with the surface primitives, and returns a
:class:`SurfaceProposal`: the deltas (entries, skeleton nodes, ``until`` timers, a wake record),
the rationale, the basis refs and the cost. It never commits: the facade (``core/facade/``) does,
and on a stale commit asks the Ingestor to :meth:`Ingestor.reapply` the same verb applications
on fresh entries without a new model call.

Modules: ``answers`` (the Pydantic answer models), ``prompts`` (the framings and context block
builders of the prompts doc), ``surfaces`` (the space's entries and open work as the model sees
them), ``gate`` / ``extract`` / ``jurisdiction`` (one stage each), ``applying`` (verb application
on a working copy, the actor rules, the ``user.request`` fallback), ``proposal`` (the proposal
and its deltas), ``runner`` (what every run shares: registry snapshot, surfaces, the finish
step), ``batch`` (chunk intake, spec §6.5), ``trim`` (the trimming pass, spec §10),
``progress`` (the durable per-event record of what handling still owes, #405) and ``ingestor``
(the class the facade holds).
"""

from ppma.core.ingestor.ingestor import DEFAULT_THRESHOLD, Ingestor
from ppma.core.ingestor.progress import GateCheckpoint, IngestProgress
from ppma.core.ingestor.proposal import SurfaceProposal, WakeNote

__all__ = [
    "DEFAULT_THRESHOLD",
    "GateCheckpoint",
    "IngestProgress",
    "Ingestor",
    "SurfaceProposal",
    "WakeNote",
]
