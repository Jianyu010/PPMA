"""01 Runtime — the persistent, doorbell-triggered daemon.

Doorbell & ingress, System-1 router (``decide`` port), activation policy & scheduler (timers),
lanes (``interactive``, ``background``, ``jobs``), delivery of events/commands to apps.
Executes routing and lifecycle; never decides domain truth or commits state.

Planned modules: ``doorbell``, ``router``, ``activation``, ``lanes``, ``delivery``.
"""
