- 2026-10-25 — **A count of asks is not a count of answers (#773)**: the first line of the *What
  PPMA did* card said `Since PPMA started: N replies answered.`, and the 简体中文 said
  `自本次启动以来，已回答 N 条。`, but `N` is `RoutingCounts.asks` — the count
  `switch_stats.record` makes for every ask the router handled, including the ones it files as a
  failure in the same call. With one answer and one ask that got no answer, the card said "2
  replies answered" and, one line below, "1 got no answer from either engine": two sentences about
  the same two asks that cannot both be true, and the fixture for a single failed ask already
  rendered both. The sentence was ungrammatical at one as well (`1 replies answered`), which the
  suite pinned verbatim. The line now says `N went through routing` (`路由处理了 N 条`): `N` is
  `answered_local + answered_api + failed`, the set every "of them" below refers to, and count
  before verb is true and grammatical at every `n`. §16's paragraph now says the same and spells
  out that sum, instead of glossing the skip counter as "answered without asking it at all", and
  it speaks of a routed ask rather than a routed reply where the card is shown. Tests pin two asks
  with one answer, a single answered ask, and a single unanswered one, and assert that no line of
  an unanswered ask says "answered".
