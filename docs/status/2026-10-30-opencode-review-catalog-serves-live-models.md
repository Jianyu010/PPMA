- 2026-10-30 — **The opencode-review catalog lists only models the gateway key can serve (#2134)**:
  on 2026-10-29 the csi-relay upstream key lost its `DeepSeek-V4.1-Flash` grant (the 403 body:
  `key not allowed to access model … can only access models=['pool_0030']`), which broke the
  nightly soak/live lanes until `SOAK_MODEL` pointed at `DeepSeek-V4.1-Flash-1017`. The dead bare
  name stayed selectable in `tools/opencode-review/config/opencode.json`'s `provider.csi.models`
  catalog, so `tools/opencode-review` now lists only models the key actually serves.
