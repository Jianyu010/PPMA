- 2026-10-29 — **The menu representation no longer inherits the full surface's session, and a
  compatible one still resumes (#1979)**: handoff §8.2 warned that a Codex history does not empty
  itself because this prompt got shorter, and required the adapter to open a compatible new
  session rather than rename the blocks and carry the old one. `SessionKey` had no representation
  component, so the first menu ask after a full-surface ask resumed that session and was charged
  the whole old surface: on the 400-entry base, 3 929 input tokens of which 3 697 were cache-read,
  against the full ask's 3 694 — the compact ask cost more than the one it replaced, and grew with
  every further menu ask. The one invalidation that could have fired, `delta`, is self-relative
  (`new_chars >= delta_ratio * len(prompt)`): both sides are functions of the *current* ask, and a
  menu prompt is a fraction of the full one while the material that changed is a fraction of the
  menu prompt, so the shrinking direction could never reach the ratio while the growing one
  (`menu → full`) always did. The key now carries `representation` — the sorted *names* of the
  sections the ask renders (`INSTRUCTIONS`, each block's label, `TOOLS`), never their content —
  and `CliAgent._partition` hashes it into the cwd-slot base beside space, task, effort and
  labels, so the two representations are two partitions with a warm slot each. A menu ask
  therefore starts with no history at all: its prompt holds no line of the surface it replaced
  and no token of it is cache-read. `menu → menu` of one compatible version resumes as before, and
  now so does the rollback — full, menu, full, menu resumes the full session and then the menu's,
  because a session is kept per representation instead of only the latest. No business judgement
  enters it: no task is added, the adapter decides no candidate, and the signature is the block
  names the Core hands in, so it also changes when a section enters or leaves an ask. That cost is
  bounded and rare rather than per ask — `ASKED` and `RECENT_FAILURES` both live 14 days
  (`src/ppma/core/commander/asked.py:27`, `failures.py:25`), so a transition is one cold start
  when a window opens or closes, not a cold start every time. Four tests, each red before the
  change: `test_a_session_key_names_the_sections_the_ask_renders`,
  `test_a_menu_ask_after_a_full_surface_ask_starts_its_own_session` (which also pins that the two
  do not share a cwd), `test_a_representation_that_stays_the_same_keeps_its_session` and
  `test_each_representation_keeps_its_own_session_rather_than_the_latest`. Three mutants, and the
  finding is which assertion kills which: a constant signature dies only at the key test, because
  the partition's own cwd already separates the two (the key field is the second guard, as #1402's
  fields are), a partition digest without the representation dies at the cwd assertion, and a
  signature hashed from *content* dies at eight tests, the compatible-version one among them.
  `docs/specs/prompt-cache.md` and `ARCHITECTURE.md` now say what a partition is, and the r211
  case that filed this as a defect rather than asserting it now says what it pins instead.
