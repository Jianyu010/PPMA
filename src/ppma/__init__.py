"""PPMA — Persistent Proactive Management Agent.

Start with AGENTS.md and ARCHITECTURE.md (§2.2 names the components). Today's packages:
API ``api``; Runtime ``runtime``; Epistemic Core ("core") ``epistemic`` with its memory kernel
``memory``; Missions ``agents``; Storage ``persistence`` + ``adapters.storage``; HyperAgent
``gateway`` + ``adapters.models`` + ``adapters.harnesses``; ``bootstrap`` is the composition
root. #186 renames the packages to match.
"""
