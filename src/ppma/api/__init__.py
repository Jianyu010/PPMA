"""API — FastAPI binding of the north contract (docs/contract.md §8).

Thin layer: validates with ``ppma_contracts`` models, hands events to the Runtime doorbell,
serves snapshot reads, streams SSE. No domain logic here.

Modules: ``app`` (FastAPI factory mounting ``ppma_contracts.http`` routes by operation_id),
``auth`` (the ``Authenticator`` port and dev auth), ``sse`` (framing and heartbeat helpers),
``owner_client`` (the client the ``ppma`` commands use for the loopback owner routes).
"""
