"""02 Epistemic Core — what PPMA believes, on what basis, and which changes are accepted.

Input interpretation, context compiler, ``Deliberation`` (the single reasoning entry point,
ADR-0009), decision & output gate, commit & projection, composer, confidence calibration.
Returns typed Activation Decisions: NOOP, UPDATE_STATE, ISSUE_COMMAND, START_JOB.

Modules: ``triggers`` (Trigger variants, Profile), ``decisions`` (ActivationDecision and its
parts), ``records`` (state key layout), ``calibration``, ``gate``, ``deliberation``, ``commit``
(the sole commit authority), ``core`` (the ``EpistemicCore`` facade), ``views`` (read-only
renderers for the API's snapshot reads).
Planned: ``interpret``, ``context``, ``compose``.
"""
