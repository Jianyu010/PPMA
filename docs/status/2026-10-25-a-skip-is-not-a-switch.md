- 2026-10-25 — **A skipped local model is not a switch after a failure (#773)**: the *What
  PPMA did* line said `N switched to the other engine`, and the 简体中文 said
  `有 N 条在失败后改用了另一个模型` — after a failure — although four of the nine reasons are
  step-2 filters: the local leg is dropped from the order before anything is sent, so nothing was
  tried and nothing failed. The counters asserted the same falsehood in three docstrings
  (`switched` was "answered by the second target after the first one failed", `SwitchReason` "why
  the engine that was tried first did not answer", and the module header "why the first failed").
  Worse, the record could not say how often it happened: when a filter drops the local leg and the
  API then fails, the failure is what `reasons` records, so no sum over that counter can recover
  the filter before it. `RoutingCounts.not_asked` is now counted where the filter is known —
  `dropped is not None` at the record site — and on either outcome, because "the local model was
  not asked" is true whether the API answered or nobody did. The card gives it a sentence of its
  own (`The local model was not asked for N of them`, `其中 N 条没有交给本地模型`), the Chinese no
  longer claims a failure, and the three docstrings now describe `switched` as "the reply came
  from the other engine" rather than as a count of breakage. Tests pin a filter the API answered
  (1 skipped, 1 switched), a filter followed by a failed API (1 skipped, 1 failed, only `timeout`
  in `reasons`), and an ordinary local failure (0 skipped); the privacy list keeps the new field a
  count; §16's card paragraph says why the skip needs a counter of its own.
