"""Generic contract client for a PPMA suite (ARCHITECTURE.md §4).

This package is the only shared plumbing apps may reuse. It implements the north contract's
app-side HTTP surface (docs/contract.md §8) over ``httpx``: register a manifest, post events,
stream commands as Server-Sent Events, and report command outcomes. It names no app: any
app-specific branch here would couple the independent apps through shared code (ADR-0012).
"""

from ppma_bridge.client.client import ContractClient, StreamFrame
from ppma_bridge.client.sse import SseEvent, parse_sse

__all__ = ["ContractClient", "SseEvent", "StreamFrame", "parse_sse"]
