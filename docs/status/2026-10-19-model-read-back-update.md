- 2026-10-19 — **Configure your model reads back saved settings (#780)**: a saved slot shows a
  read-only summary of its backend, URL, model and key state, and Save becomes Update until the
  fields are reopened and saved again (Cancel leaves them unsaved); unsaved slots stay editable. The
  provider selector is renamed Backend with an API choice, and the usage warning threshold is a
  free-form number field (any non-negative integer, decimals round, 0 = Off) with quick
  10k/20k/50k/100k buttons that fill it, persisting arbitrary values under the same browser key.
