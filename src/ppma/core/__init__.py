"""Epistemic Core — what PPMA believes, on what basis, and which changes are accepted.

Intake and action through ``Deliberation`` (the single reasoning entry point, ADR-0009; two
phases, ADR-0019), the context compiler, the gate, commit with provenance, confidence
calibration and the read-only views. Returns typed Activation Decisions: NOOP, UPDATE_STATE,
ISSUE_COMMAND, DISPATCH.

Modules: ``core`` (the ``EpistemicCore`` facade), ``triggers`` (Trigger variants, Profile),
``decisions`` (ActivationDecision and its parts), ``records`` (state key layout),
``observations``, ``deliberation``, ``gate``, ``calibration``, ``expiry``, ``commit`` (the sole
commit authority), ``views``. Subpackages: ``pipeline`` (the intake → surface → action passes,
context selection, dispatch scope) and ``memory`` (the pure memory kernel, ADR-0016 to ADR-0019).
"""
