- 2026-10-29 — **A delete that removes nothing leaves the model bound and routing on (#1767)**:
  `delete_local_model` released the binding first — persisting `enabled: false` and
  `local: none` — because no send may reach a model whose files are going away. Both ways it can
  then fail (a local reply still writing, the runtime refusing the removal) answered "nothing was
  removed" while the owner had in fact been moved to the API, with no way to tell that from a
  success. The state the release overwrites is captured first, and any failure after it —
  including a cancellation — puts it back through `_restore_local`, which persists the same shape
  `attach_local` writes and rebinds the engine; the migration flags the release resolved stay
  resolved, since the saved switch is still today's semantics (A09). Two cases pin it in
  `tests/hyper_agent/test_engine_routing_settings.py`
  (`test_a_delete_that_times_out_puts_the_engine_back`,
  `test_a_delete_the_runtime_refuses_puts_the_engine_back`): both read `enabled` and the bound
  model from the API and the file, and both are red before the change.
