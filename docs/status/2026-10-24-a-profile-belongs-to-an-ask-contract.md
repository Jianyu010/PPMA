- 2026-10-24 — **A profile belongs to an ask contract, not only to a model (#773 §20 E04)**: a
  shadow pair now records the digest of *how* it was asked — the framing version, task,
  instructions and answer shape, never the owner's words — and §18.3's profile rows are keyed by
  space, contract and engine. Two templates over the same installed bytes, or a reworded shape
  instruction, are two rows instead of one, so a template or schema change retires the evidence
  that predates it instead of inheriting it; a pair whose build recorded no contract keeps its own
  `#unrecorded` row. `_render.FRAMING_VERSION` is the part no request can express, and
  `contract.contract_key` derives the rest. What is still missing is the serving runtime's own
  version, which no install record or view carries yet.
