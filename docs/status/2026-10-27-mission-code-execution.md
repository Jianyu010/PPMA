- 2026-10-27 — **A mission may run commands in an approved checkout (#1466)**: `PPMA_MISSION_CODE=on`
  makes an approved `PPMA_MISSION_REPOS` checkout a shallow clone with its own `.git`, a mission
  identity and a `mission/<dispatch>` branch, with `origin` removed; the harness's tool scope then
  gains `Bash` when the workspace really holds a `.git`, so a mission can run tests and commit
  locally. It still holds no credentials and cannot push. After the run `CheckoutHarness` collects
  `mission.patch` (work tree against the clone's base, untracked files included) and
  `mission-commits.txt` as artifacts, so the result stays a proposal the Core reviews (ADR-0047).
  Off by default; an unreadable value refuses to start.
