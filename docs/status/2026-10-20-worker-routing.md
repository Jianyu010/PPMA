- 2026-10-20 — **Dispatches run on Workers (#915)**: with `PPMA_WORKERS=on`, the DISPATCH
  commit routes the mission by its exact work key, then by a unique link from its bound
  entries, otherwise fresh. A work key with no Worker creates one with a base of the linked
  external entries plus one hop. A busy Worker takes the dispatch as a pending input instead of
  a second mission, and an idle one appends the track deltas its labels cover. The runner
  replays the transcript as `DispatchEnvelope.transcript`. Keep the switch off: until the review
  step (#916) a Worker stays running after its first mission, so later dispatches on it wait.
