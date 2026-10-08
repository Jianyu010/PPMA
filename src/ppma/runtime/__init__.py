"""01 Runtime — the persistent, doorbell-triggered daemon.

Doorbell & ingress, System-1 router (``decide`` port), lanes (``interactive``, ``background``,
``jobs``), delivery of events/commands to apps, job lifecycle and converse streaming.
Executes routing and lifecycle; never decides domain truth or commits state.

Modules: ``router``, ``lanes``, ``doorbell``, ``delivery``, ``jobs``, ``service`` (composition).
Planned: ``activation`` (timers / expiry).
"""
