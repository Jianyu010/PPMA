- 2026-10-29 — **A background ask is no longer refused a model whose media nobody declared
  (#1767)**: §20 R13 and this module's own docstring both say an unknown media set is not a
  refusal, and `_lacking_media` contradicted them for a gate, extract, intake or decide ask: when
  the install recorded no classes, a file-carrying background ask was judged to lack the class and
  the local target was dropped, so a local-first install with no API peer turned a background pass
  into `BudgetExhaustedError("no eligible local context/media and no API peer")` instead of asking
  the model it installed. The special case is gone; `declared is None` now means unknown for every
  task, so only a *declared* set can filter anything, and a declared set still does. Two cases pin
  both directions in `tests/hyper_agent/adapters/agents/test_local_router.py`:
  `test_a_background_ask_is_not_refused_for_a_class_nobody_declared` (red before the change) and
  `test_a_background_ask_is_refused_a_class_the_model_declares_not_reading` (green before and
  after, so a widening that stopped filtering is caught too).
