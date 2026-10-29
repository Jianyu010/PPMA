- 2026-10-24 — **A shadow pair is now compared, and a JSON answer stops counting as a failure
  (#773 §18.2, §18.3, §18.4)**: the store kept the API's answer and the local engine's answer but
  nothing read them, and a model that answered correctly in JSON was recorded as
  `answered in a non-text shape` — a *failed* run, so the one number a reader uses to decide the
  local target is unusable counted correct structured answers as breakage. A pair now carries the
  API's answer in the field its shape names (`api_text`/`api_json`/`api_options`), and settles with
  one verdict: `equivalent` (the same object under the Core's tolerance, or the same option on top
  of both probability maps), `differs` (the two targets disagreed), or `uncomparable` with a reason
  (`needs_rubric`, `different_shape`, `no_reference`, `ambiguous_choice`, `too_deep`). The order is
  §18.2's: JSON and options are compared mechanically first — keys, numbers as numbers, list order
  as part of the answer, `bool` never equal to `1` — while free text stays `uncomparable` until a
  registered evaluation task exists, because §18.4 forbids passing "both are non-empty" off as
  validation. A mismatch is never recorded as the API winning (§18.2 "不能默认 API 赢"); it is a
  disagreement. `GET /_local/routing/diagnostics`'s `shadow` block gains `equivalent`, `differs`,
  `uncomparable` and `verdict_reasons`, and `failed` no longer includes an answer this build cannot
  compare. Counts and short reasons only: still no request id, label, prompt or answer.
  Part of #773.
