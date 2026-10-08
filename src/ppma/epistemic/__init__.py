"""02 Epistemic Core — what PPMA believes, on what basis, and which changes are accepted.

Input interpretation, context compiler, ``Deliberation`` (the single reasoning entry point,
ADR-0009), decision & output gate, commit & projection, composer, confidence calibration.
Returns typed Activation Decisions: NOOP, UPDATE_STATE, ISSUE_COMMAND, START_JOB.

Modules: ``triggers`` (Trigger variants, Profile), ``decisions`` (ActivationDecision and its
parts), ``records`` (state key layout), ``commit``.
Planned: ``interpret``, ``context``, ``deliberation``, ``gate``, ``compose``, ``calibration``.
"""
