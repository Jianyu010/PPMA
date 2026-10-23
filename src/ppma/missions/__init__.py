"""Missions — delegated work that can live for days; bounded dispatch execution today.

Sandboxed Harness execution, process-local attempt supervision, task snapshot caching, committed
control coordination and live-input delivery/defer decisions. Outputs remain proposals until the
Epistemic Core reviews them. The Core owns task state; Missions keeps execution handles and
run-local progress only. Never imports ``ppma.storage`` or ``ppma.core`` (AGENTS.md invariant 4).

Modules: ``sandbox`` (private per-dispatch workspace), ``worker`` (budgeted harness runner),
``staging`` (sanitize a proposal), ``executor`` (bounded attempt handles), ``task_manager``
(snapshot cache, controls and input delivery), ``execution`` (stop confirmation), and ``proxy``
(Host-authorized inbox facade). The Host adapter owns mapping to the shared message protocol.
Long-lived mission integration: #170, #171, #279.
"""
