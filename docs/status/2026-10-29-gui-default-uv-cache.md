- 2026-10-29 — **The GUI lane uses the pool's existing uv cache again, not a private empty one
  (#1921)**: #1984 moved `UV_CACHE_DIR` to `$HOME/.cache/ppma-gui-uv`, which was correct about
  sharing (the six `ppma-ci-cn-check` runners are one host and one user) but wrong about which
  directory — it started empty while uv's own default `$HOME/.cache/uv` already held the pinned
  wheels, `playwright/1.57.0-py3-none-manylinux1_x86_64` among them, from 2026-10-27. So the lane
  kept re-fetching the whole lock over a link measured at ~29 KB/s: dispatch `40816388356` spent all
  75 minutes of its install cap and still had not fetched the 43.8 MiB playwright wheel, and the
  Nightly's GUI job (`40820322542`) needed only that one wheel before a second dispatch cancelled it
  mid-download. `UV_CACHE_DIR` is now `${XDG_CACHE_HOME:-$HOME/.cache}/uv` — one warm directory for
  the pool, shared with every other lane — with the same `$GITHUB_ENV` write and writability check.
  The 75-minute sync and 15-minute browser caps stay as fail-closed bounds.
