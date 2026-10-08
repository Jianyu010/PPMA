"""02 Epistemic Core — what PPMA believes, on what basis, and which changes are accepted.

Input interpretation, context compiler, ``Deliberation`` (the single reasoning entry point,
ADR-0009), decision & output gate, commit & projection, composer, confidence calibration.
Returns typed Activation Decisions: NOOP, UPDATE_STATE, ISSUE_COMMAND, START_JOB.

Planned modules: ``interpret``, ``context``, ``deliberation``, ``gate``, ``commit``,
``compose``, ``calibration``.
"""
