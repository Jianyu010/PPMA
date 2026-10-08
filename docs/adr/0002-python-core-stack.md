# ADR-0002: Python core stack

- Status: Accepted
- Date: 2026-10-08

## Context
Route B involves System-1 (JEV-class), vision and memory-native models and training-data
pipelines. Agent SDKs (Claude, OpenAI) are first-class in Python.

## Decision
Python 3.12 · uv (workspace, lockfile) · Pydantic v2 · FastAPI · pytest · ruff · mypy --strict ·
import-linter. Apps are free to choose their own stacks; they consume generated SDKs.

## Consequences
- Long-running async daemon in Python: acceptable at this scale; revisit if Runtime throughput
  becomes a bottleneck (Runtime is behind ports and could be re-implemented).
- One language for core + contracts keeps agent-written code consistent.
