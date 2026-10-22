- 2026-10-22 — **Existing app episodes get one `until`, once (#1148)**: by the owner's decision,
  a startup migration (`core/facade/episode_until.py`, marker `migrations/episode-until-v1`)
  gives each active app `episode` with no `until` and no holder one end, as a situation, at
  first seen + 7 days (never sooner than an hour after the start) and arms its timer. It is
  recorded as one decision whose basis names the migration. It is the only exemption from rule 10
  (`primitives.owner_backfill_until`); the rule is unchanged otherwise. On the owner's install
  that covers about 650 episodes (~147k tokens) that could never leave the surface.
