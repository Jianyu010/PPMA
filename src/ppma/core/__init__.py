"""Epistemic Core — what PPMA believes, on what basis, and which changes are accepted.

One idea (spec ``docs/specs/epistemic-core-v0.md``): the surface is everything a model ever sees,
and every model call goes through one boundary, ``ask``. ``core.facade.EpistemicCore`` is the
Core the Runtime holds: ``handle`` is the single entry point for every trigger, every change
commits through ``commit`` (the sole commit authority), and every decision is recorded with its
basis. Returns typed Activation Decisions: NOOP, UPDATE_STATE, ISSUE_COMMAND, DISPATCH.

Modules: ``core`` (the ``Core`` seam the Runtime and the API hold), ``triggers`` (Trigger
variants, Profile), ``decisions`` (ActivationDecision and its parts), ``records`` (state key
layout), ``observations``, ``calibration``, ``expiry``, ``commit``, ``asking`` (the Core's side
of ``ask``), ``views``, ``dispatch_diagnostics``. Subpackages: ``surface`` (entries, primitives,
verbs, categories, rendering; pure), ``plugins`` (categories, verbs, usage and the guide as state
records), ``skeleton`` (the permanent record and ``explain``), ``ingestor`` (gate → extract →
jurisdiction, batch intake, trimming), ``commander`` (wakes, plans, tools, the exit check),
``v0`` (the facade) and ``memory`` (the legacy memory kernel, removed with #278 S2).
"""
