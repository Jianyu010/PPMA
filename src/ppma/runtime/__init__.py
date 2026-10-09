"""01 Runtime — the persistent, doorbell-triggered daemon.

Doorbell & ingress, System-1 router (``decide`` port), lanes (``interactive``, ``background``,
``dispatches``), delivery of events/commands to apps, dispatch lifecycle and converse streaming.
Executes routing and lifecycle; never decides domain truth or commits state.

Modules: ``router``, ``lanes``, ``doorbell``, ``delivery``, ``activation`` (command-expiry
timers), ``dispatches``, ``service`` (composition).
"""
