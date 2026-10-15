"""Runtime — the persistent, doorbell-triggered daemon.

Doorbell & ingress, System-1 router (``decide`` port), lanes (``interactive``, ``background``,
``dispatches``), delivery of events/commands to apps, dispatch lifecycle and converse streaming.
Executes routing and lifecycle; never decides domain truth or commits state.

Modules: ``service`` (orchestrator), ``lanes``, ``delivery``, ``dispatches``. Subpackages:
``ingress`` (``doorbell``, ``router``, ``sequencer``), ``timers`` (``activation``: command
expiry; ``scheduler``: committed timer intents) and ``demo`` (the director's controls).
"""
