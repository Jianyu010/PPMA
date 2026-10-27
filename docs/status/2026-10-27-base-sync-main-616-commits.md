- 2026-10-27 — **#773 base sync: main's 616 commits** (r123): The base took main
  (`3e8f20f9`) as a merge and is now behind it by nothing: `rev-list --left-right` reads `0 205`
  on the pushed tree (`0 204` on the merge commit alone, before this entry's own commit) and
  `main` is an ancestor of the base. Six files conflicted. Five were the same
  both-sides-appended-here shape and keep both sides: 111 model-preference zh keys beside the 36
  gateway ones, two `model.js` constants, the local-runtime metrics route beside main's artifact
  and mission routes, `_persist`'s `routing`/`local` beside `dispatch_pins`/`dispatch_models`, and
  `timedelta` beside `StrEnum`. One was a decision rather than a union: `_wire` keeps the branch's
  `_engine_ready()` readiness (#773 §9) beside main's `missions_inbox`, because they answer
  different questions. Main's new tests then found two gaps the branch had shipped unseen:
  `scripts/i18n_report` read only the first literal of `t("a" + "b")`, so it reported two keys no
  call passes while missing the joined one `SWITCH_NOTE` asks for, and the dispatch-permission
  stub had no CSSOM `style` for the local dial that `local.js` sets because the page's CSP refuses
  inline style. One zh entry was genuinely missing. `make check` on the pushed tree: 9880 passed,
  25 skipped, 16 deselected.
