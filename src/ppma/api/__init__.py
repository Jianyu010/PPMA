"""00 API — FastAPI binding of the north contract (docs/contract.md §8).

Thin layer: validates with ``ppma_contracts`` models, hands events to the Runtime doorbell,
serves snapshot reads, streams SSE. No domain logic here.

Planned modules: ``app`` (FastAPI factory mounting ``ppma_contracts.http`` routes), ``sse``.
"""
