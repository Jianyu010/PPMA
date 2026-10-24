- 2026-10-24 — **A shadow sample now reports what it supports, and mostly that is nothing (#773
  §18.3, §10.3)**: the diagnostics block could say how many pairs agreed, but not whether that
  number was a profile a dial position could be started on, so §10.3's middle stayed closed for
  reasons a reader could not see. `GET /_local/routing/diagnostics`'s `shadow` block gains
  `profiles`, one §18.3 reading per local engine keyed the way `by_local_model` already is. A
  profile counts the references (requests whose API side was a usable answer in the shape asked
  for; a request the API never answered is not in the denominator at all), how many of those anyone
  could judge, how many agreed, how many disagreed, how many failed, and how many nobody could
  judge yet, and it reports agreement beside its Wilson lower bound (two-sided 95%) so a small
  sample cannot read as a trend. A technical failure is a known substitution failure and counts as
  judged; a pair nobody could judge lowers coverage and never the numerator; a retried request is
  one case, not two. §10.3 point 4's four preconditions are each named in `blockers` — fifty
  references, eighty percent judged coverage, thirty frozen independent anchors, no critical
  failure — plus whether the whole foreground path can be priced, so `sufficient` is false for
  every engine on this build: there is no anchor set, no rubric that could call an answer
  critically bad (§18.2, §18.4), and no price version (§20 B14). The numbers are recomputed from
  the traceable pairs on every read, never stored, and nothing here changes how a reply is routed:
  the middle position still starts with the API. An unstated engine keeps its own row, and a
  swapped or re-quantized model starts a new profile rather than inheriting one (§20 E04, H10).
  Part of #773.
