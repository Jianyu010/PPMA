# Changelog — ppma-contracts

Semver. While on 0.x, a breaking change bumps the minor version. Consumers must ignore unknown
fields and message types (tolerant reader), so additive changes are non-breaking.

## Unreleased

## 0.1.0 — unreleased
- Package skeleton: module layout, HTTP route table type, export pipeline. No models yet.
- `ids.py` — ULID identifier type and a dependency-free generator.
- `envelope.py` — `Message`, `Kind`, `Source`, `ResourceRef` with command/event validation.
- `jobs.py` — `JobStatus`, `JobView`, `JobList`.
- `standard.py` — payload/args/result models and the registry for the §4 reserved types.
- `converse.py` — `ConverseRequest` and streamed `converse.*` frames.
- `manifest.py`: `AppManifest`, `EventTypeDecl`, `ToolDecl`, `ResourceDecl`, `ManifestReceipt`;
  execution policy (`PolicyOrigin`, `PolicyEntry`) and the app-side auto-execute rule
  (`should_auto_execute`, `apply_learned_threshold`).
- `memory.py`: `Statement`, `MemoryView`, `MemoryViewSummary`, `MemoryViewList`; view-name helpers.
- `explain.py`: `BasisItem`, `Explanation`.