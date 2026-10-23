- 2026-10-23 — **Hint lines are no tighter than body text (#1242)**: GUI hints use line-height
  1.55 (body text is 1.5; #1235 had set 1.45), and the spacing test reads selectors and values
  independent of how `styles.css` is formatted.
