# ADR-0005: Two-sided MCP: MCP-shaped manifests, own event channel

- Status: Accepted
- Date: 2026-10-08

## Context
"App as a third-party service connected via MCP" fits PPMA→App (tools, resources) but not
App→PPMA: MCP has no durable, replayable push from server to client, and no notion of
confidence, expiry or outcome.

## Decision
- App Manifest tools/resources use MCP's Tool / Resource-template shapes
  (`name`, `description`, `input_schema`, `uri_template`, …) plus PPMA extensions
  (`effect`, `reversible`, `requires_confirmation`, `default_threshold`).
- Events and outcomes use PPMA's own durable channel (ADR-0004).
- Resource reads travel as a standard command (`resources.read`), so apps need no inbound server.

## Consequences
- A generic bridge can expose any app as an MCP server, so Route-A agent backends
  (Claude Code, opencode, …) can drive apps with no per-app glue.
- We track MCP spec changes only for the shapes we mirror; we are not bound to its transport.
