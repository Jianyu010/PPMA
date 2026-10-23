- 2026-10-23 — **Missions closes the third-round #1281 findings (#1152)**: Terminal snapshots only
  confirm their explicitly bound PAUSED/COMPLETED attempt; FAILED attempts and retained older
  attempts still require stop reconciliation. Oversized same-revision recovery evidence is rejected
  without raising, and stop proposal overflow no longer escapes a confirmed stop.
