- 2026-10-22 — **The What PPMA holds back folds keep their open state, and a hung filter read no
  longer stops the polls (#1188, #1190, #1192)**: each app's fold in Configure app carries its
  own ▸/▾ chevron and a redraw reads the groups' open state from the DOM before rebuilding, and
  every `GET /_local/filters` read is bounded by `FILTER_READ_TIMEOUT_MS` (30 s), so `reload()`
  polls again once a hung read is abandoned. The filters GUI test's stub answers with the filter
  active until the owner's lift, so its final assertions can fail.
