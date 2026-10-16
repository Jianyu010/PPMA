"""Missions — delegated work that can live for days; bounded one-shot dispatches today.

Sandbox orchestration, workers run through the HyperAgent ``Harness`` port, result staging.
Outputs are proposals until the Epistemic Core reviews them. Never imports ``ppma.storage``
or ``ppma.core`` (AGENTS.md invariant 4, enforced by import-linter).

Modules: ``sandbox`` (private per-dispatch workspace), ``worker`` (budgeted harness runner),
``staging`` (sanitize a proposal). Scope and long-lived missions: #169, #170, #171.
"""
