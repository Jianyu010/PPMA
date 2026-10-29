- 2026-10-24 — **A shadow pair now names the model it is evidence about (#773 H10, §20 E04)**: a
  pair kept the frozen request, both answers and the policy version, but nothing said *which* local
  model produced the local answer, so a count built from pairs was a statement about "the local
  model" in general rather than about the engine that answered. After the owner swaps
  `llama3.2:3b` for `qwen3:4b`, that ambiguity is the inheritance §20 E04 forbids — the old profile
  lapses, the new model does not inherit its score — and no store could tell the two apart. A pair
  is now stamped when it is drawn: `local_engine` from the binding that is about to be asked
  (provider, model, and the manifest digest only where a managed install resolved one) and
  `api_engine` from the answer's own provenance, neither read back from the settings later.
  `GET /_local/routing/diagnostics`'s `shadow` block gains `by_local_model`, one row per engine
  keyed by a short spelling (`ollama/qwen3:4b`, `…@<twelve hex>` when a digest is known), because a
  blended number would credit the new model with the old one's samples. A pair that names no engine
  is its own `unstated` row rather than being spread across the models that happen to be known, and
  a failed run stays in the row of the engine that broke: counting only answered runs would make an
  engine that fails half the time look sampled as often as one that never does. The key is a model
  name, never content — no row names a request, a label, a prompt or an answer. Part of #773.
