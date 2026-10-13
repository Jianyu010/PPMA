"""HyperAgent — PPMA's one formatted interface to every AI entity (ARCHITECTURE.md §3).

``ports`` holds the capability Protocols (``decide``, ``extract``, ``perceive``,
``generate``, ``embed``, ``Harness``); ``adapters`` holds the implementations for model
vendors and agent harnesses, plus record/replay. The only package besides
``ppma.storage.adapters`` that may import a vendor SDK (AGENTS.md invariant 5).
"""
