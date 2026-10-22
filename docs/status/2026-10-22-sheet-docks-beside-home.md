- 2026-10-22 — **Settings sheets dock beside the home on a wide window (#885)**: From 820px wide,
  opening *Configure app* (or any settings sheet) puts the sheet in a left column
  (`clamp(380px, 42vw, 540px)`) and moves the home into the rest of the window, so the feed and
  "PPMA is listening." stay visible and usable beside it: no dimmed backdrop, and the sheet is not
  modal. Up to 1440px the right pane stacks the feed over the linked-app orbit. Closing restores
  the full-width home. Below 820px the sheet still slides over a dimmed home.
