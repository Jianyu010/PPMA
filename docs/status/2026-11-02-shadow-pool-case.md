- 2026-11-02 — **The night can shadow a case again (#2095)**: the checked-in reservoir left the
  shadow pool empty — every live nightly case was an anchor or inside a nightly floor — so no run
  could ever report `selection missed <case>`. `backends-same-answer/url-key-request` is promoted
  to `tier: nightly` on the pinned openai-compat row (the catalogue plan,
  `docs/plans/2026-10-26-scenario-catalogue.md` §3.7), keeping the `anchor` it already carried, so
  the scenario keeps its place in the night. The new
  `backends-same-answer/url-key-second-question` is the scenario's sampleable member: two requests
  on one row, two decisions, no `anchor`. On `844367e5` the selector now reports
  `4 selected, 1 shadow`, with the second question in the shadow set. The nightly live reserve is
  `120/300` calls and `44/45` minutes, so the next nightly live case has to come with a budget
  change rather than only a case.
