- 2026-10-31 — **Authenticated metric report staging cleanup is observable (#1287)**: a
  transient unlink failure is retried; a persistent failure emits one path-free warning
  without masking a complete published report or an original destination collision.
  Offline tests verify redaction, retry and unchanged output. Performance remains advisory.
