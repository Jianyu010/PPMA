- 2026-10-26 — **Unknown-key reporting survives YAML keys of mixed types (#1543 F1)**: `_mapping`
  and the `order` wrapper reported unknown keys with `sorted(...)`, which raises `TypeError` when
  the set mixes a string key with an integer or null key — YAML allows all three — and that
  `TypeError` escaped `load_reservoir` instead of becoming a `ValidationProblem`. `shapes._names`
  renders keys as sorted strings, so `order: {before: …, after: …, 1: x, window: y}` now fails
  the offline check with a shape error. Three predicates in
  `tests/scenarios/test_schema.py::test_unknown_keys_of_mixed_types_are_shape_errors` cover it and
  fail with the old code.
