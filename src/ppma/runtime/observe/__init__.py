"""Runtime observation: read-only diagnostics served on the loopback ``/_local`` routes (#113).

``tap`` (renders committed records into a ledger feed), ``activity`` (idle / working / waiting
from lane hand-offs), ``owed`` (commands a listening app has not answered yet). None of them
holds a write port; a failure in one is logged and never stops the work it watches.
"""
