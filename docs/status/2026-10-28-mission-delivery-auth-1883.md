- 2026-10-28 — **What is now true (#1883)**: a mission's delivered PR reaches GitHub. Delivery's git
  authenticates with `Basic` over `x-access-token:<token>` (GitHub's git endpoint rejects the bearer
  header the REST API takes), a dispatch bound to several work URIs lets its goal name the one it is
  about (`#7` or the whole URI; two or none still gives no key), and no agent child inherits
  `PPMA_GITHUB_TOKEN` any more. Found by running one mission end to end for #1862.
