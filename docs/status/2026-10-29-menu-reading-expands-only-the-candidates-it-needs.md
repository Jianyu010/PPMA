- 2026-10-29 — **A menu reading expands the candidates a decision needs, not the whole search page
  (#1919)**: `reading._candidates` used to return every hit left over after the prefetch floor, and
  `_expand` packed that order until `DETAILS_TOKENS`, so `OPTIONAL_PREFETCH_TOP_K = 3` behaved as a
  floor and the details budget as a target: a page of twenty short entries that all matched one
  word, none of them carrying an `until`, was expanded twenty times over - 7032 characters of
  details, and the `entry-menu-v1` header reported `details_shown: 20`, "the whole page was read",
  where handoff §5.2 asks for 只对少量高相关候选展开全文 / 其余留在 menu. The tail is now only the
  hits a decision can still act on (`decide_slice.due`, past the top-K and the profile tier), so
  the same wake expands 3 entries and 1055 characters and every hit keeps its menu line. That is
  not a count: an entry within a day of its `until` is still expanded wherever it ranks, because
  `due` is what the slice already scores like a named entry, so a page whose entries all expire
  today is still expanded whole - the rule removes the candidates a decision cannot act on, which
  is what the quota used to fill the details with. Two tests pin it (`tests/core/commander/test_reading.py`): the page
  rule, and the due entry a plain run does not reach; restoring the old tail turns both red and
  dropping the tail entirely turns the second one red. Stage A row ID12 is covered, so the row map
  reads 52 covered, 2 partial, 0 missing and 1 vacuous over its 55 rows (#1767).
