"""Runtime — the persistent, doorbell-triggered daemon.

Doorbell & ingress, System-1 router (``decide`` port), lanes (``interactive``, ``background``,
``dispatches``), delivery of events/commands to apps, dispatch lifecycle and converse streaming.
Executes routing and lifecycle; never decides domain truth or commits state.

Modules: ``service`` (orchestrator), ``lanes``, ``delivery``, ``dispatches``. Subpackages:
``ingress`` (``doorbell``, ``router``), ``timers`` (``activation``: the sleep seam;
``scheduler``: committed timer intents) and ``observe`` (the read-only diagnostics behind the
``/_local`` routes).
"""
