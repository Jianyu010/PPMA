- 2026-10-29 — **A menu line names every app it came from, and `[]` when it came from none
  (#1767)**: Handoff §4.2 requirement 5 asks a menu line for the entry's apps as one array —
  sorted, deduplicated, with no arbitrary "primary" — and ID17 asks for `[]` rather than a missing
  key, `null` or `""` on an entry no app reported. `menu_item` gave neither: it wrote
  `entry.source_app` as a bare string and left the key out entirely when that was `None`, so a line
  could only ever name the one app whose report happened to create the entry, and an entry two apps
  hold (ADR-0046) named whichever of them reported first. The field is now
  `list(menu_apps(entry))`, a new function in `src/ppma/core/surface/menu.py` that unions the
  non-empty `source_app` with every handle's `app` and sorts the set, so ID16's calendar-plus-mail
  entry reads `["calendar", "mail"]` in that order because it is the sort rather than a choice, and
  an entry with neither reads `[]`. The array stays a projection: a handle's item id, container and
  changeability are not copied into it and remain where a reader may act on them, in the details
  `render_entry` already emits per handle. `MENU_FORMAT` moved from `menu-v1` to `menu-v2` because
  the item's shape changed incompatibly — a `menu-v1` reading says the line's app was a string,
  and handoff §5 requires an incompatible layout to be told apart instead of reinterpreted. That
  is what `docs/specs/epistemic-core-v0-prompts.md`'s `SURFACE_MENU_EXTERNAL` row documents now.
  Both cases are pinned by literal assertions in `tests/core/surface/test_menu.py`:
  `test_an_entry_two_apps_hold_names_both_sorted_and_never_a_primary` checks the array and the
  unchanged per-handle details, and `test_an_entry_no_app_reported_has_an_empty_app_array` checks
  that the key is present and empty; neither passed before the change (the old code returned
  `"mail"` and no key respectively).
