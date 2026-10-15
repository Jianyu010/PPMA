"""The Commander: what PPMA does next, as proposals the facade commits (spec §8, plan §8, §8.1).

One ``ask`` per wake (``command.decide``) over the external surface, what woke it, the open
work, the tools and the guide; one short ask when an entry's ``until`` passes
(``command.exit_check``); and plan effect steps that fire with no model call. The package is a
pure proposer: it reads state through ``StateReader``, asks only through ``core.asking.Asks``
and never commits. Per-command validation, never a whole-decision gate: an unknown tool is an
unmet capability and the other commands still issue (rule 9).

- ``answers``: the tolerant answer models (prompts doc §5, §6).
- ``prompts``: the framings verbatim and the context blocks.
- ``tools``: the ``TOOLS`` block from the manifests and usage plug-ins; ``check_command``.
- ``wakes``: ``WokeBy``, folding wake records and rendering ``WOKE_BY``.
- ``work``: the ``surface/work/*`` records and each entry's open work.
- ``plans`` / ``plan_ops``: plans, steps, occurrences, timers; validating and applying ops.
- ``call``: reading a space and rendering the ``command.decide`` context.
- ``assemble`` / ``proposal``: from the answer to a ``CommandProposal`` and its skeleton nodes.
- ``exit_check``: the ``ExitVerdict``.
- ``commander``: ``Commander``.
"""

from ppma.core.commander.answers import CommanderAnswer, ExitAnswer, StepModel
from ppma.core.commander.commander import Commander
from ppma.core.commander.exit_check import ExitVerdict
from ppma.core.commander.plan_ops import PlanResult, apply_ops, validate_op
from ppma.core.commander.plans import (
    Fired,
    Plan,
    PlanOp,
    Step,
    StepCommand,
    amend,
    fire,
    install,
    next_occurrence,
    parse_duration,
    stop,
)
from ppma.core.commander.proposal import CommandProposal
from ppma.core.commander.tools import check_command, load_manifests, render_tools
from ppma.core.commander.wakes import WokeBy, wake_key, woke_by_from
from ppma.core.commander.work import WorkRecord, work_key

__all__ = [
    "CommandProposal",
    "Commander",
    "CommanderAnswer",
    "ExitAnswer",
    "ExitVerdict",
    "Fired",
    "Plan",
    "PlanOp",
    "PlanResult",
    "Step",
    "StepCommand",
    "StepModel",
    "WokeBy",
    "WorkRecord",
    "amend",
    "apply_ops",
    "check_command",
    "fire",
    "install",
    "load_manifests",
    "next_occurrence",
    "parse_duration",
    "render_tools",
    "stop",
    "validate_op",
    "wake_key",
    "woke_by_from",
    "work_key",
]
