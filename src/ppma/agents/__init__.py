"""03 Agent Module — bounded, goal-oriented execution launched on START_JOB.

Job envelope, sandbox orchestration, workers run through the ``Harness`` port, result staging.
Outputs are proposals until the Epistemic Core reviews them. Never imports ``ppma.persistence``
or ``ppma.epistemic`` (AGENTS.md invariant 4, enforced by import-linter).

Modules: ``sandbox`` (private per-job workspace), ``worker`` (budgeted harness runner),
``staging`` (sanitize a proposal). Planned: ``envelope``.
"""
