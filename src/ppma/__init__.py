"""PPMA — Persistent Proactive Management Agent.

Start with AGENTS.md and ARCHITECTURE.md (§2.2 names the components). One package per component
(ADR-0023): API ``api``; Runtime ``runtime``; Epistemic Core ``core`` with its memory kernel
``core.memory``; Missions ``missions``; Storage ``storage`` (``ports`` + ``adapters``); HyperAgent
``hyper_agent`` (``ports`` + ``adapters``); ``common`` for what crosses a boundary (#152).
``bootstrap`` is the composition root; ``cli`` is the ``ppma`` command.
"""
