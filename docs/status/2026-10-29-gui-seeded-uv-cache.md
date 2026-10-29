- 2026-10-29 — **The GUI lane's uv cache is seeded from the pool's warm one instead of starting
  empty (#1921)**: #1984 was right that the six `ppma-ci-cn-check` runners share one host and one
  user, and wrong that a new private directory would help — `$HOME/.cache/ppma-gui-uv` began empty
  while uv's default `$HOME/.cache/uv` already held the pinned wheels,
  `playwright/1.57.0-py3-none-manylinux1_x86_64` among them, from 2026-10-27. So the lane kept
  re-fetching the whole lock at ~29 KB/s: dispatch `40816388356` spent all 75 minutes of its install
  cap and still had not fetched the 43.8 MiB playwright wheel, and the Nightly's GUI job
  (`40820322542`) needed only that one wheel before a second Nightly dispatch cancelled it
  mid-download. The directory stays lane-private, because uv locks a cache it writes to and a shared
  one would let a lane's download fail this install or a long GUI fetch stall the night's check,
  soak and live jobs; instead the cache step hardlinks the pool's cache into it on every run — `archive-v0`,
  `wheels-v7`, `interpreter-v4`, `simple-v27` and `builds-v0`, not the `sdists-v10` source archives
  the `gui` group never builds from — dropping the copied `*.lock` files so the flocks stay private.
  The seed is a `cp -aln` top-up rather than a copy into an empty directory, because a cancelled
  install leaves a partial cache and an emptiness guard would then never fill the gap. No wheel
  bytes are copied and both caches share one copy of them; the 121k entries cost ~134 MB of
  directory metadata once, measured on the host. The 75-minute sync and 15-minute browser caps stay
  as fail-closed bounds.
